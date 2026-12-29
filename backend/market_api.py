"""SX Bet market discovery, live orderbook, wallet diagnostics, and WS token endpoints."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from fastapi import APIRouter, Request
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from . import auth
from .config import Settings
from .exchange_adapter import SxBetAdapter, TradingError
from .live_markets import fetch_live_markets
from .markets import begin_refresh, refresh_game, trading_blockers
from .models import (
    FootballDisplaySettings,
    Game,
    MarketLink,
    MarketRefresh,
    ParlayLeg,
    ParlayRequest,
    SxEvent,
    SxMarket,
    SxOutcome,
    Team,
    TradeFill,
    TradeIntent,
)
from .risk_limits import configured_limits, limit_snapshot
from .sports_api import FOOTBALL_COMPETITIONS, game_data, game_prefetch, selected_competitions, sx_league_filter
from .sxbet_client import SxBetApiError, SxBetClient
from .sxbet_markets import discover_event_for_game
from .sxbet_signing import canonical_decimal, percentage_odds_to_prob, prob_to_decimal_odds
from .trading import wallet_for, wallet_id

router = APIRouter(prefix="/api/v1")


def ok(request: Request, data):
    return {"data": data, "request_id": request.state.request_id}


def _wallet_item(wallet) -> dict:
    return {
        "id": str(wallet_id(wallet.wallet_address)),
        "label": wallet.label,
        "wallet_address": wallet.wallet_address,
        "signer_address": wallet.signer_address,
        "wallet_type": wallet.wallet_type,
    }


@router.get("/wallets")
def list_wallets(request: Request):
    settings: Settings = request.app.state.settings
    return ok(request, [_wallet_item(w) for w in settings.wallets])


@router.get("/wallets/{ident}/status")
def wallet_status(request: Request, ident: uuid.UUID):
    settings: Settings = request.app.state.settings
    try:
        wallet = wallet_for(settings, ident)
    except TradingError as exc:
        return auth.error(request, 404, exc.code, exc.message)
    adapter = SxBetAdapter(settings, wallet)
    health = adapter.check_wallet_health()
    return ok(request, {**_wallet_item(wallet), **health})


@router.get("/wallets/{ident}/trade-limits")
def wallet_trade_limits(request: Request, ident: uuid.UUID):
    settings: Settings = request.app.state.settings
    try:
        wallet_for(settings, ident)
    except TradingError as exc:
        return auth.error(request, 404, exc.code, exc.message)
    with Session(request.app.state.engine) as db:
        limits = configured_limits(db, settings)
        snap = limit_snapshot(db, limits, ident)
    return ok(
        request,
        {
            "wallet_id": str(ident),
            "currency": "USDC",
            "period": snap["period"],
            "period_label": snap["period_label"],
            "order_limit_percent": canonical_decimal(snap["order_limit_percent"])
            if snap["order_limit_percent"] is not None
            else None,
            "order_limit_floor_usd": canonical_decimal(snap["order_limit_floor_usd"]),
            "max_morning_usd": canonical_decimal(snap["max_morning_usd"])
            if snap["max_morning_usd"] is not None
            else None,
            "max_afternoon_usd": canonical_decimal(snap["max_afternoon_usd"])
            if snap["max_afternoon_usd"] is not None
            else None,
            "max_daily_usd": canonical_decimal(snap["max_daily_usd"]) if snap["max_daily_usd"] is not None else None,
            "remaining_daily_usd": canonical_decimal(snap["remaining_daily_usd"])
            if snap["remaining_daily_usd"] is not None
            else None,
            "resets_at": snap["resets_at"].isoformat(),
        },
    )


@router.get("/ws-token")
def get_ws_token(request: Request, wallet_id_param: uuid.UUID | None = None):
    settings: Settings = request.app.state.settings
    if not settings.wallets:
        return auth.error(request, 400, "no_wallet_configured", "尚未配置 SX Bet 钱包")
    try:
        wallet = wallet_for(settings, wallet_id_param) if wallet_id_param else settings.wallets[0]
        adapter = SxBetAdapter(settings, wallet)
        token = adapter.get_realtime_token()
    except TradingError as exc:
        return auth.error(request, 502, exc.code, exc.message)
    return ok(request, {"token": token, "ws_url": settings.sx_ws_url})


@router.get("/orderbook/{market_hash}")
def get_orderbook(request: Request, market_hash: str, wallet_id_param: uuid.UUID | None = None):
    settings: Settings = request.app.state.settings
    if not settings.wallets:
        return auth.error(request, 400, "no_wallet_configured", "尚未配置 SX Bet 钱包")
    try:
        wallet = wallet_for(settings, wallet_id_param) if wallet_id_param else settings.wallets[0]
        adapter = SxBetAdapter(settings, wallet)
        snap = adapter.get_orderbook(market_hash)
    except TradingError as exc:
        return auth.error(request, 502, exc.code, exc.message)

    def _fmt(rows):
        out = []
        for r in rows or []:
            if not isinstance(r, dict) or not r.get("percentageOdds"):
                continue
            try:
                prob = percentage_odds_to_prob(r["percentageOdds"])
                dec = prob_to_decimal_odds(prob)
                out.append(
                    {
                        "percentage_odds": str(r["percentageOdds"]),
                        "implied_prob": canonical_decimal(prob.quantize(Decimal("0.000001"))),
                        "decimal_odds": canonical_decimal(dec.quantize(Decimal("0.0001"))),
                        "size": str(r.get("size") or r.get("totalBetSize") or "0"),
                    }
                )
            except Exception:
                continue
        return out

    return ok(
        request,
        {
            "market_hash": market_hash.lower(),
            "version": str(snap.get("version") or ""),
            "outcome_one": _fmt(snap.get("outcomeOne")),
            "outcome_two": _fmt(snap.get("outcomeTwo")),
        },
    )


@router.get("/games/{game_id}/markets")
def game_markets(request: Request, game_id: uuid.UUID):
    with Session(request.app.state.engine) as db:
        game = db.get(Game, game_id)
        if not game:
            return auth.error(request, 404, "not_found", "赛事不存在")
        refresh = db.get(MarketRefresh, game_id)
        links = list(db.scalars(select(MarketLink).where(MarketLink.game_id == game_id)))
        items = []
        for link in links:
            market = db.get(SxMarket, link.market_id)
            if not market:
                continue
            event = db.get(SxEvent, market.sx_event_id)
            outcomes = list(
                db.scalars(
                    select(SxOutcome).where(SxOutcome.market_id == market.id).order_by(SxOutcome.outcome_index)
                )
            )
            items.append(
                {
                    "market_link_id": str(link.id),
                    "market_id": str(market.id),
                    "market_hash": market.market_hash,
                    "market_type": market.market_type,
                    "category": market.market_category,
                    "line": canonical_decimal(market.line) if market.line is not None else None,
                    "question": market.question,
                    "status": market.status,
                    "live_enabled": market.live_enabled,
                    "base_token": market.base_token,
                    "state": link.state,
                    "blockers": trading_blockers(db, link),
                    "sport_x_event_id": event.sport_x_event_id if event else None,
                    "outcomes": [
                        {
                            "id": str(o.id),
                            "index": o.outcome_index,
                            "is_outcome_one": o.is_outcome_one,
                            "label": o.label,
                        }
                        for o in outcomes
                    ],
                }
            )
        return ok(
            request,
            {
                "game_id": str(game_id),
                "refresh_status": refresh.status if refresh else None,
                "refresh_finished_at": refresh.finished_at.isoformat() if refresh and refresh.finished_at else None,
                "markets": items,
            },
        )


@router.get("/games/{game_id}/live-markets")
def live_game_markets(request: Request, game_id: uuid.UUID):
    settings: Settings = request.app.state.settings
    with Session(request.app.state.engine) as db:
        game = db.get(Game, game_id)
        if not game:
            return auth.error(request, 404, "not_found", "赛事不存在")
        home = db.get(Team, game.home_team_id)
        away = db.get(Team, game.away_team_id)
        source_id = game.external_id if game.provider == "sxbet" else None
        sport = game.sport
        starts_at = game.starts_at
        home_name = home.source_name if home else ""
        away_name = away.source_name if away else ""

    api_key = None
    if settings.wallets:
        ref = settings.wallets[0].credential_ref
        cred = settings.wallet_credentials.get(ref) if ref else None
        if cred:
            api_key = cred.sx_api_key.get_secret_value()
    client = SxBetClient(settings.sx_api_base_url)
    try:
        data = fetch_live_markets(
            client,
            source_id=source_id,
            sport=sport,
            starts_at=starts_at,
            home=home_name,
            away=away_name,
            default_base_token=settings.sx_default_base_token,
            api_key=api_key,
        )
    except Exception as exc:
        return auth.error(request, 502, "sx_live_markets_failed", f"拉取实时盘口失败：{type(exc).__name__}")
    return ok(request, data)


@router.post("/games/{game_id}/markets/refresh")
def trigger_refresh_markets(request: Request, game_id: uuid.UUID):
    settings: Settings = request.app.state.settings
    status = begin_refresh(request.app.state.engine, game_id)
    if status == "not_found":
        return auth.error(request, 404, "not_found", "赛事不存在")
    if status == "started":
        client = SxBetClient(settings.sx_api_base_url)
        refresh_game(
            request.app.state.engine,
            game_id,
            client,
            default_base_token=settings.sx_default_base_token,
        )
    return ok(request, {"game_id": str(game_id), "status": "refreshed" if status == "started" else status})


class SelectionBody(BaseModel):
    event_id: str
    market_id: str = Field(pattern=r"^0x[0-9a-fA-F]{64}$")
    outcome_index: int = Field(ge=0, le=1)
    outcome_label: str


@router.post("/games/{game_id}/prepare-selection")
def prepare_selection(request: Request, game_id: uuid.UUID, body: SelectionBody):
    engine = request.app.state.engine
    with Session(engine) as db:
        game = db.get(Game, game_id)
        if not game or game.provider != "sxbet" or game.external_id != body.event_id:
            return auth.error(request, 409, "event_mismatch", "赛事已变化，请刷新详情")
    refreshed = trigger_refresh_markets(request, game_id)
    if not isinstance(refreshed, dict):
        return refreshed
    with Session(engine) as db:
        row = db.execute(
            select(Game, MarketLink, SxMarket, SxOutcome)
            .join(MarketLink, MarketLink.game_id == Game.id)
            .join(SxMarket, SxMarket.id == MarketLink.market_id)
            .join(SxEvent, SxEvent.id == SxMarket.sx_event_id)
            .join(SxOutcome, SxOutcome.market_id == SxMarket.id)
            .where(
                Game.id == game_id, Game.external_id == body.event_id,
                SxEvent.sport_x_event_id == body.event_id, SxMarket.market_hash == body.market_id.lower(),
                SxOutcome.outcome_index == body.outcome_index, SxOutcome.label == body.outcome_label,
            )
        ).one_or_none()
        if not row or trading_blockers(db, row[1]):
            return auth.error(request, 409, "market_unavailable", "盘口或选项已变化，请刷新详情")
        game, link, market, outcome = row
        return ok(request, {
            "game_id": str(game.id), "market_link_id": str(link.id), "outcome_id": str(outcome.id),
            "market_hash": market.market_hash, "market_question": market.question,
            "is_outcome_one": outcome.is_outcome_one, "outcome_label": outcome.label,
            "home": db.get(Team, game.home_team_id).source_name,
            "away": db.get(Team, game.away_team_id).source_name,
            "starts_at": game.starts_at.isoformat(),
        })


@router.get("/combo-legs/{link_id}/{outcome_id}")
def combo_leg_status(request: Request, link_id: uuid.UUID, outcome_id: uuid.UUID):
    with Session(request.app.state.engine) as db:
        link = db.get(MarketLink, link_id)
        outcome = db.get(SxOutcome, outcome_id)
        if not link or not outcome or link.market_id != outcome.market_id or trading_blockers(db, link):
            return auth.error(request, 409, "market_unavailable", "组合选项已过期或不可用")
        return ok(request, {"accepting_orders": True})


@router.get("/quick-parlay/games")
def quick_parlay_games(
    request: Request,
    sport: str = "football",
    start_at: str | None = None,
    end_at: str | None = None,
):
    if sport not in ("football", "nba"):
        return auth.error(request, 422, "VALIDATION_ERROR", "sport 仅支持 football 或 nba")
    now = datetime.now(UTC)
    if start_at:
        try:
            start_dt = datetime.fromisoformat(start_at.replace("Z", "+00:00"))
        except ValueError:
            return auth.error(request, 422, "VALIDATION_ERROR", "start_at 时间格式无效")
    else:
        next_hour = now.replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)
        start_dt = next_hour
    if end_at:
        try:
            end_dt = datetime.fromisoformat(end_at.replace("Z", "+00:00"))
        except ValueError:
            return auth.error(request, 422, "VALIDATION_ERROR", "end_at 时间格式无效")
    else:
        end_dt = start_dt + timedelta(minutes=80)

    if not start_dt.tzinfo or not end_dt.tzinfo or end_dt <= start_dt:
        return auth.error(request, 422, "invalid_window", "请检查起止时间")
    with Session(request.app.state.engine) as db:
        query = select(Game).where(
            Game.sport == sport, Game.provider == "sxbet", Game.market_available.is_(True),
            Game.starts_at >= start_dt, Game.starts_at < end_dt, Game.status.in_(("scheduled", "live")),
        )
        if sport == "football":
            selected = selected_competitions(db.get(FootballDisplaySettings, 1))
            if selected is not None:
                query = query.where(Game.league_id.in_(sx_league_filter(selected)))
        games = list(db.scalars(query.order_by(Game.starts_at, Game.id).limit(51)))
        related = game_prefetch(db, games)
        labels = {ident: name for name, ids in FOOTBALL_COMPETITIONS.values() for ident in ids}
        items = []
        for game in games[:50]:
            item = game_data(db, game, related)
            league = related[1].get(game.league_id)
            item["league_name"] = labels.get(league.external_id, league.name_zh or league.name) if league else sport
            items.append(item)
    return ok(request, {"sport": sport, "games": items, "truncated": len(games) > 50,
                        "start_at": start_dt.isoformat(), "end_at": end_dt.isoformat()})


@router.get("/quick-parlay/games/{game_id}/prices")
def quick_prices(request: Request, game_id: uuid.UUID):
    settings = request.app.state.settings
    with Session(request.app.state.engine) as db:
        game = db.get(Game, game_id)
        if not game or game.provider != "sxbet" or not game.market_available:
            return auth.error(request, 404, "not_found", "赛事已下架")
        sport, starts, event_id = game.sport, game.starts_at, game.external_id
        filled = set(db.execute(
            select(TradeIntent.market_hash, TradeIntent.is_outcome_one)
            .join(TradeFill, TradeFill.intent_id == TradeIntent.id)
            .where(TradeIntent.game_id == game_id, TradeFill.status.in_(("LOCKED", "SETTLED", "CONFIRMED", "FILLED")))
        ).tuples())
        filled.update(db.execute(
            select(ParlayLeg.market_hash, ParlayLeg.is_outcome_one)
            .join(ParlayRequest, ParlayRequest.id == ParlayLeg.parlay_id)
            .where(ParlayLeg.game_id == game_id, ParlayRequest.state == "confirmed")
        ).tuples())
    client = SxBetClient(settings.sx_api_base_url)
    credential = next((settings.wallet_credentials[w.credential_ref] for w in settings.wallets
                       if w.credential_ref in settings.wallet_credentials), None)
    try:
        matches = discover_event_for_game(client, sport, starts, [], [], source_event_id=event_id,
                                          only_main_line=False, default_base_token=settings.sx_default_base_token)
        markets = [m for event, _ in matches for m in event.markets
                   if m.status == "ACTIVE" and m.category in ("1x2", "moneyline", "totals", "spreads", "dnb")]
        odds = client.best_taker_odds([m.market_hash for m in markets], credential.sx_api_key.get_secret_value()) if credential else {}
    except SxBetApiError as exc:
        return auth.error(request, 502, exc.code, exc.message)
    items = []
    for m in markets:
        book = odds.get(m.market_hash, {})
        outcomes = []
        for o in m.outcomes:
            level = book.get("outcomeOne" if o.is_outcome_one else "outcomeTwo")
            prob = percentage_odds_to_prob(level["percentageOdds"]) if level and int(level.get("size") or 0) > 0 else None
            outcomes.append({"label": o.label, "index": o.index, "filled": (m.market_hash, o.is_outcome_one) in filled,
                             "price": canonical_decimal(prob) if prob else None,
                             "decimal_odds": canonical_decimal(prob_to_decimal_odds(prob).quantize(Decimal("0.00000001"))) if prob else None})
        items.append({"market_hash": m.market_hash, "category": m.category, "question": m.question,
                      "line": canonical_decimal(m.line) if m.line is not None else None, "outcomes": outcomes})
    return ok(request, {"markets": items, "configured": bool(credential), "observed_at": datetime.now(UTC).isoformat()})
