"""SX Bet Parlay RFQ service: leg validation, draft storage, OBv3 quote binding, and execution."""

from __future__ import annotations

import hashlib
import json
import math
import time
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal, localcontext
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from .config import Settings
from .exchange_adapter import SxBetAdapter, TradingError
from .markets import valid_link
from .models import (
    Game,
    Job,
    MarketLink,
    ParlayEvent,
    ParlayFill,
    ParlayLeg,
    ParlayRequest,
    ResultBindingRequest,
    SxMarket,
    SxOutcome,
    Team,
)
from .order_resolution import judge_sx_outcome
from .pnl import parlay_pnl
from .prefetch import objects_by_id
from .risk_limits import release_buy_budget, reserve_buy_budget
from .scheduler import db_now
from .sxbet_signing import (
    DEFAULT_LADDER_STEP_SIZE,
    base_units_to_decimal,
    canonical_decimal,
    expected_payout,
    parse_decimal,
    percentage_odds_to_prob,
    prob_to_decimal_odds,
    round_percentage_odds_to_ladder_up,
)
from .trading import wallet_for

PARLAY_TTL_SECONDS = 60  # Local quote ceiling, never a new market lifetime.


def _fingerprint(wallet_uuid: uuid.UUID, legs: list[dict], stake: Decimal) -> str:
    payload = {
        "wallet_id": str(wallet_uuid),
        "stake": canonical_decimal(stake),
        "legs": sorted(
            [{"market_link_id": str(x["market_link_id"]), "outcome_id": str(x["outcome_id"])} for x in legs],
            key=lambda item: (item["market_link_id"], item["outcome_id"]),
        ),
    }
    return hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _validate_legs(db: Session, leg_inputs: list) -> list[tuple[Game, MarketLink, SxMarket, SxOutcome]]:
    if len(leg_inputs) < 2 or len(leg_inputs) > 10:
        raise TradingError("invalid_legs", "串关需要选择 2 到 10 个不同盘口")
    seen_markets: set[str] = set()
    resolved = []
    for item in leg_inputs:
        link = db.get(MarketLink, item.market_link_id)
        outcome = db.get(SxOutcome, item.outcome_id)
        if not link or not outcome or link.market_id != outcome.market_id:
            raise TradingError("mapping_invalid", "串关某一条腿的市场或选项不存在")
        market = db.get(SxMarket, link.market_id)
        game = db.get(Game, link.game_id)
        if not market or not game or market.status != "ACTIVE" or market.market_type == 88:
            raise TradingError("market_unavailable", "串关某一条腿的市场不可接单")
        if not valid_link(db, link):
            raise TradingError("mapping_invalid", "串关某一条腿的赛事映射已过期，请刷新市场")
        if market.market_hash in seen_markets:
            raise TradingError("duplicate_leg", "同一盘口不能重复加入串关")
        seen_markets.add(market.market_hash)
        resolved.append((game, link, market, outcome))
    return resolved


def create_parlay_draft(engine, settings: Settings, body, request_id: uuid.UUID) -> tuple[uuid.UUID, bool]:
    wallet = wallet_for(settings, body.wallet_id)
    stake = parse_decimal(body.stake_amount, "串关本金")
    if stake <= 0:
        raise TradingError("invalid_amount", "串关本金必须大于 0")
    fp = _fingerprint(
        body.wallet_id,
        [{"market_link_id": x.market_link_id, "outcome_id": x.outcome_id} for x in body.legs],
        stake,
    )
    with Session(engine) as db, db.begin():
        existing = db.scalar(
            select(ParlayRequest).where(
                ParlayRequest.wallet_id == body.wallet_id, ParlayRequest.client_request_id == request_id
            )
        )
        if existing:
            return existing.id, False
        legs = _validate_legs(db, body.legs)
        now = db_now(db)
        parlay_id = uuid.uuid4()
        parlay_hash = getattr(body, "parlay_market_hash", None)
        if parlay_hash:
            parlay_hash = parlay_hash.lower()
        base_token = legs[0][2].base_token
        parlay = ParlayRequest(
            id=parlay_id,
            wallet_id=body.wallet_id,
            wallet_address=wallet.wallet_address,
            client_request_id=request_id,
            fingerprint=fp,
            base_token=base_token,
            base_token_symbol="USDC",
            base_token_decimals=6,
            stake_amount=stake,
            state="quoted" if parlay_hash else "requesting",
            parlay_market_hash=parlay_hash,
            quote_expires_at=now + timedelta(seconds=PARLAY_TTL_SECONDS) if parlay_hash else None,
        )
        db.add(parlay)
        db.flush()
        for idx, (game, link, market, outcome) in enumerate(legs):
            ref_odds = getattr(body.legs[idx], "reference_decimal_odds", None)
            db.add(
                ParlayLeg(
                    id=uuid.uuid4(),
                    parlay_id=parlay_id,
                    game_id=game.id,
                    market_link_id=link.id,
                    outcome_id=outcome.id,
                    market_hash=market.market_hash,
                    is_outcome_one=outcome.is_outcome_one,
                    reference_decimal_odds=Decimal(str(ref_odds)) if ref_odds else None,
                )
            )
        db.add(ParlayEvent(id=uuid.uuid4(), parlay_id=parlay_id, state=parlay.state, code="created"))
        return parlay_id, True


def request_parlay_quote(engine, settings, parlay_id, adapter_cls=SxBetAdapter) -> dict:
    # Serialize creation per ticket. Persist the hash before polling for liquidity.
    with Session(engine) as db, db.begin():
        ticket = db.scalar(select(ParlayRequest).where(ParlayRequest.id == parlay_id).with_for_update())
        if not ticket:
            raise TradingError("not_found", "串关记录不存在")
        if ticket.state not in ("requesting", "quoted"):
            raise TradingError("parlay_invalid_state", "已提交的串关不能重新询价")
        wallet = wallet_for(settings, ticket.wallet_id)
        if ticket.wallet_address.lower() != wallet.wallet_address.lower():
            raise TradingError("wallet_mismatch", "串关钱包地址已变化")
        now = db_now(db)
        mhash = ticket.parlay_market_hash
        if not mhash or not ticket.quote_expires_at or ticket.quote_expires_at <= now:
            rows = list(db.scalars(select(ParlayLeg).where(ParlayLeg.parlay_id == parlay_id)))
            legs = {row.market_hash.lower(): row.is_outcome_one for row in rows}
            if len(rows) != len(legs) or not 2 <= len(legs) <= 10:
                raise TradingError("invalid_legs", "串关需要 2 到 10 个不同盘口")
            mhash, expiry_ms = adapter_cls(settings, wallet).request_parlay(ticket.base_token, legs)
            deadline = now + timedelta(seconds=PARLAY_TTL_SECONDS)
            if expiry_ms is not None:
                deadline = min(deadline, datetime.fromtimestamp(expiry_ms / 1000, UTC))
            if deadline <= db_now(db) or mhash == ticket.parlay_market_hash:
                raise TradingError("parlay_expired", "SX 返回的串关市场已过期")
            ticket.parlay_market_hash = mhash
            ticket.quote_expires_at = deadline
            ticket.state = "requesting"
            ticket.quoted_percentage_odds = ticket.quoted_decimal_odds = ticket.expected_payout = None
            ticket.updated_at = now
            db.add(ParlayEvent(id=uuid.uuid4(), parlay_id=parlay_id, state="requesting", code="rfq_created"))

    for attempt in range(12):
        try:
            return bind_and_quote_parlay(engine, settings, parlay_id, mhash, adapter_cls, require_bound=True)
        except TradingError as exc:
            if exc.code not in ("sx_market_missing", "parlay_no_quote") or attempt == 11:
                raise
            time.sleep(0.5)
    raise AssertionError("unreachable")


def _verify_market(adapter, mhash: str, legs: dict[str, bool]) -> dict[str, Any]:
    from .sxbet_client import SxBetApiError
    try:
        market = adapter.client.find_market(mhash)
    except SxBetApiError as exc:
        raise TradingError(exc.code, exc.message) from exc
    remote = market.get("legs") or []
    if not isinstance(remote, list) or len(remote) != len(legs) or len(legs) < 2 or any(
        not isinstance(leg, dict) for leg in remote
    ):
        raise TradingError("parlay_unverified", "无法核实 SX 串关的全部盘口及方向，已停止操作")
    remote_hashes = [str(leg.get("marketHash") or "").lower() for leg in remote]
    if len(set(remote_hashes)) != len(legs) or set(remote_hashes) != set(legs.keys()):
        raise TradingError("parlay_unverified", "无法核实 SX 串关的全部盘口及方向，已停止操作")
    for leg in remote:
        if "status" in leg and leg["status"] is not None and str(leg["status"]).upper() != "ACTIVE":
            raise TradingError("parlay_leg_inactive", "串关中存在不可用的底层盘口")
        if "bettingOutcomeOne" in leg and leg["bettingOutcomeOne"] is not None:
            side = leg["bettingOutcomeOne"]
            leg_hash = str(leg.get("marketHash") or "").lower()
            if type(side) is not bool or side != legs[leg_hash]:
                raise TradingError("parlay_unverified", "无法核实 SX 串关的全部盘口及方向，已停止操作")
    return market


def _parlay_min_expiry_seconds(meta: dict[str, Any], market: dict[str, Any], now_ts: int) -> int:
    betting_delay = meta.get("bettingDelay") or {}
    sport_map = betting_delay.get("sportIdToMs") or {}
    league_map = betting_delay.get("leagueIdToMs") or {}
    try:
        live_default = int(betting_delay.get("liveMsDefault") or 8000)
    except (TypeError, ValueError):
        live_default = 8000
    try:
        pregame_default = int(betting_delay.get("pregameMsDefault") or 0)
    except (TypeError, ValueError):
        pregame_default = 0

    legs = market.get("legs")
    items = legs if isinstance(legs, list) and legs else [market]
    max_delay_ms = 0
    for leg in items:
        if not isinstance(leg, dict):
            continue
        game_time = leg.get("gameTime")
        is_live = False
        if isinstance(game_time, (int, float)) and not isinstance(game_time, bool):
            is_live = int(game_time) <= now_ts
        elif leg.get("liveEnabled") is True and game_time is None:
            is_live = True
        if is_live:
            league_key = str(leg.get("leagueId")) if leg.get("leagueId") is not None else None
            sport_key = str(leg.get("sportId")) if leg.get("sportId") is not None else None
            raw_delay = (
                league_map.get(league_key)
                if league_key and league_key in league_map
                else (
                    sport_map.get(sport_key)
                    if sport_key and sport_key in sport_map
                    else live_default
                )
            )
            try:
                delay_ms = int(raw_delay)
            except (TypeError, ValueError):
                delay_ms = live_default
        else:
            delay_ms = pregame_default
        if delay_ms > max_delay_ms:
            max_delay_ms = delay_ms
    return max(3, math.ceil(max_delay_ms / 1000) + 3)


def bind_and_quote_parlay(
    engine,
    settings: Settings,
    parlay_id: uuid.UUID,
    parlay_market_hash: str,
    adapter_cls=SxBetAdapter,
    *, remaining_seconds: int = PARLAY_TTL_SECONDS, require_bound: bool = False,
) -> dict:
    """Bind an SX Bet temporary parlay marketHash and fetch live OBv3 quote."""
    mhash = parlay_market_hash.lower()
    with Session(engine) as db:
        parlay = db.get(ParlayRequest, parlay_id)
        if not parlay:
            raise TradingError("not_found", "串关记录不存在")
        wallet = wallet_for(settings, parlay.wallet_id)
        stake = parlay.stake_amount
        decimals = parlay.base_token_decimals
        started = db_now(db)
        original_hash = parlay.parlay_market_hash
        if require_bound and original_hash != mhash:
            raise TradingError("quote_changed", "串关市场已更新，请刷新记录")
        if original_hash == mhash and parlay.quote_expires_at and parlay.quote_expires_at <= started:
            raise TradingError("parlay_expired", "串关市场已过期，请重新询价")
        expires = started + timedelta(seconds=min(remaining_seconds, PARLAY_TTL_SECONDS))
        legs = {leg.market_hash.lower(): leg.is_outcome_one for leg in db.scalars(
            select(ParlayLeg).where(ParlayLeg.parlay_id == parlay_id)
        )}

    adapter = adapter_cls(settings, wallet)
    _verify_market(adapter, mhash, legs)
    meta = adapter.get_metadata()
    step_size = int(meta.get("oddsLadderStepSize") or DEFAULT_LADDER_STEP_SIZE)
    book = adapter.get_orderbook(mhash)
    rows = book.get("outcomeOne") or []
    if not isinstance(rows, list) or not rows or not isinstance(rows[0], dict) or not rows[0].get("percentageOdds"):
        raise TradingError("parlay_no_quote", "当前串关市场暂无做市商报价，请等待或刷新")
    raw_pct = rows[0]["percentageOdds"]
    cumulative_size = Decimal(0)
    saw_size = False
    for row in rows:
        if not isinstance(row, dict) or not row.get("percentageOdds"):
            continue
        raw_pct = row["percentageOdds"]
        size_val = row.get("size")
        if size_val not in (None, ""):
            saw_size = True
            cumulative_size += base_units_to_decimal(size_val, decimals)
            if cumulative_size >= stake:
                break
        elif not saw_size:
            break
    pct = round_percentage_odds_to_ladder_up(raw_pct, step_size)
    prob = percentage_odds_to_prob(pct)
    dec_odds = prob_to_decimal_odds(prob)
    payout = expected_payout(stake, prob)

    with Session(engine) as db, db.begin():
        parlay = db.scalar(select(ParlayRequest).where(ParlayRequest.id == parlay_id).with_for_update())
        now = db_now(db)
        if parlay.state not in ("requesting", "quoted"):
            raise TradingError("parlay_invalid_state", "已提交的串关不能重新绑定报价")
        if parlay.parlay_market_hash != original_hash:
            raise TradingError("quote_changed", "串关市场已更新，请刷新记录")
        if parlay.parlay_market_hash != mhash or not parlay.quote_expires_at:
            parlay.quote_expires_at = expires
        else:
            parlay.quote_expires_at = min(parlay.quote_expires_at, expires)
        if parlay.quote_expires_at <= now:
            raise TradingError("parlay_expired", "串关报价已过期")
        parlay.parlay_market_hash = mhash
        parlay.quoted_percentage_odds = Decimal(pct)
        parlay.quoted_decimal_odds = dec_odds.quantize(Decimal("0.00000001"))
        parlay.expected_payout = payout.quantize(Decimal("0.00000001"))
        parlay.state = "quoted"
        parlay.updated_at = now
        db.add(ParlayEvent(id=uuid.uuid4(), parlay_id=parlay.id, state="quoted", code="quote_fetched"))
        return parlay_data(db, parlay)


def execute_parlay(
    engine, settings: Settings, parlay_id: uuid.UUID, adapter_cls=SxBetAdapter,
    *, expected_hash: str, expected_pct: int,
) -> dict:
    if not settings.parlay_execution_enabled:
        raise TradingError("parlay_disabled", "串关实盘执行默认关闭，请配置 SXBET_PARLAY_EXECUTION_ENABLED=true")
    with Session(engine) as db:
        parlay = db.get(ParlayRequest, parlay_id)
        if not parlay:
            raise TradingError("not_found", "串关记录不存在")
        if parlay.state != "quoted" or not parlay.parlay_market_hash or not parlay.quoted_percentage_odds:
            raise TradingError("parlay_not_quoted", "串关尚未绑定有效 marketHash 并获取报价")
        if parlay.quote_expires_at and parlay.quote_expires_at <= db_now(db):
            raise TradingError("parlay_expired", "串关 60 秒报价已过期，请重新询价")
        wallet = wallet_for(settings, parlay.wallet_id)
        mhash = parlay.parlay_market_hash
        base_token = parlay.base_token
        stake = parlay.stake_amount
        decimals = parlay.base_token_decimals
        pct = int(parlay.quoted_percentage_odds)
        if mhash != expected_hash or pct != expected_pct:
            raise TradingError("quote_changed", "报价已更新，请刷新记录并重新确认")
        legs = {leg.market_hash.lower(): leg.is_outcome_one for leg in db.scalars(
            select(ParlayLeg).where(ParlayLeg.parlay_id == parlay_id)
        )}

    adapter = adapter_cls(settings, wallet)
    market = _verify_market(adapter, mhash, legs)
    meta = adapter.get_metadata()
    inspection = adapter.inspect_order(mhash, base_token, stake, pct, "IOC")
    with Session(engine) as db, db.begin():
        parlay = db.scalar(select(ParlayRequest).where(ParlayRequest.id == parlay_id).with_for_update())
        if parlay.state != "quoted":
            raise TradingError("parlay_invalid_state", f"当前状态 ({parlay.state}) 不可提交")
        if parlay.parlay_market_hash != mhash or parlay.quoted_percentage_odds != pct or not parlay.quote_expires_at:
            raise TradingError("parlay_changed", "串关报价已变更，请重新确认")
        now = db_now(db)
        now_ts = int(now.timestamp())
        min_ttl = _parlay_min_expiry_seconds(meta, market, now_ts)
        # SX may reject a late IOC or an expiry inside bettingDelay + 2s. Never extend the original quote.
        expiry = min(int(parlay.quote_expires_at.timestamp()), now_ts + max(15, min_ttl + 2))
        if expiry <= now_ts + min_ttl:
            raise TradingError("parlay_expired", "串关报价剩余时间不足以满足 SX 投注延迟窗口，请重新询价")
        reserve_buy_budget(db, settings, parlay.wallet_id, parlay.id, stake, inspection.balance)
        parlay.state = "executing"
        parlay.updated_at = db_now(db)
        db.add(ParlayEvent(id=uuid.uuid4(), parlay_id=parlay.id, state="executing", code="submitting"))
        existing_job = db.scalar(select(Job).where(Job.parlay_id == parlay.id))
        if not existing_job:
            db.add(
                Job(
                    id=uuid.uuid4(),
                    kind="parlay_reconcile",
                    dedupe_key="parlay:" + str(parlay.id),
                    parlay_id=parlay.id,
                    due_at=db_now(db) + timedelta(seconds=30),
                    status="pending",
                )
            )

    _, result = adapter.sign_and_submit_order(
        market_hash=mhash,
        base_token=base_token,
        stake=stake,
        decimals=decimals,
        percentage_odds=pct,
        expiry=expiry,
        is_outcome_one=True,
        time_in_force="IOC",
        client_order_id=str(parlay_id),
    )

    with Session(engine) as db, db.begin():
        parlay = db.scalar(select(ParlayRequest).where(ParlayRequest.id == parlay_id).with_for_update())
        now = db_now(db)
        if parlay.state != "executing":
            return parlay_data(db, parlay)
        parlay.external_order_id = result.external_order_id
        parlay.error_code = (result.error_code or result.message or "")[:80] or None
        if result.state in ("rejected", "cancelled", "expired"):
            parlay.state = "failed" if result.state == "cancelled" else result.state
            release_buy_budget(db, parlay.id)
        else:
            parlay.state = "unknown" if result.state == "unknown" else "executing"
        parlay.updated_at = now
        db.add(
            ParlayEvent(
                id=uuid.uuid4(),
                parlay_id=parlay.id,
                state=parlay.state,
                code=(parlay.error_code or result.state)[:80],
            )
        )
        return parlay_data(db, parlay)


def evaluate_parlay_settlement(legs_data: list[dict]) -> str | None:
    """All-legs-must-hit with Push/Void handling: any lost -> lost; all won -> won; won+push/void -> push."""
    if not legs_data:
        return None
    outcomes = [leg.get("settlement_outcome") for leg in legs_data]
    if any(o == "lost" for o in outcomes):
        return "lost"
    if any(o is None for o in outcomes):
        return None
    if all(o == "won" for o in outcomes):
        return "won"
    return "push"


def parlay_data(db: Session, parlay: ParlayRequest) -> dict:
    legs = list(db.scalars(select(ParlayLeg).where(ParlayLeg.parlay_id == parlay.id)))
    game_ids = {lg.game_id for lg in legs}
    link_ids = {lg.market_link_id for lg in legs}
    outcome_ids = {lg.outcome_id for lg in legs}
    games = objects_by_id(db, Game, game_ids)
    links = objects_by_id(db, MarketLink, link_ids)
    markets = objects_by_id(db, SxMarket, {lk.market_id for lk in links.values()})
    outcomes = objects_by_id(db, SxOutcome, outcome_ids)
    teams = objects_by_id(
        db, Team, {g.home_team_id for g in games.values()} | {g.away_team_id for g in games.values()}
    )
    bindings = (
        {
            b.game_id: b
            for b in db.scalars(select(ResultBindingRequest).where(ResultBindingRequest.game_id.in_(game_ids)))
        }
        if game_ids
        else {}
    )
    legs_out = []
    combined_ref_odds = Decimal(1)
    has_all_refs = bool(legs)
    for lg in legs:
        game = games.get(lg.game_id)
        link = links.get(lg.market_link_id)
        market = markets.get(link.market_id) if link else None
        outcome = outcomes.get(lg.outcome_id)
        home = teams.get(game.home_team_id) if game else None
        away = teams.get(game.away_team_id) if game else None
        binding = bindings.get(lg.game_id)
        verified = bool(
            game
            and binding
            and binding.state == "bound"
            and game.status == "finished"
            and game.home_score is not None
            and game.away_score is not None
        )
        leg_outcome = None
        basis = "赛果待确认"
        if game and market and outcome and verified:
            leg_outcome, basis = judge_sx_outcome(
                sport=game.sport,
                market_category=market.market_category,
                outcome_label=outcome.label,
                outcome_one_name=market.outcome_one_name,
                outcome_two_name=market.outcome_two_name,
                is_outcome_one=lg.is_outcome_one,
                line=market.line,
                home=home.source_name if home else None,
                away=away.source_name if away else None,
                home_score=game.home_score,
                away_score=game.away_score,
            )
        if lg.reference_decimal_odds and lg.reference_decimal_odds > 1:
            with localcontext() as ctx:
                ctx.prec = 60
                combined_ref_odds *= lg.reference_decimal_odds
        else:
            has_all_refs = False
        legs_out.append(
            {
                "id": str(lg.id),
                "game_id": str(lg.game_id),
                "market_hash": lg.market_hash,
                "is_outcome_one": lg.is_outcome_one,
                "sport": game.sport if game else None,
                "home": (home.name_zh or home.source_name) if home else None,
                "away": (away.name_zh or away.source_name) if away else None,
                "starts_at": game.starts_at.isoformat() if game else None,
                "market_question": market.question if market else lg.market_hash,
                "outcome_label": outcome.label if outcome else None,
                "reference_decimal_odds": canonical_decimal(lg.reference_decimal_odds) if lg.reference_decimal_odds else None,
                "score_verified": verified,
                "settlement_outcome": leg_outcome,
                "result_basis": basis,
            }
        )
    fill = db.scalar(select(ParlayFill).where(ParlayFill.parlay_id == parlay.id))
    fill_dict = (
        {
            "state": fill.state,
            "stake": canonical_decimal(fill.stake),
            "decimal_odds": canonical_decimal(fill.decimal_odds),
            "expected_payout": canonical_decimal(fill.expected_payout),
            "confirmed_at": fill.confirmed_at.isoformat() if fill.confirmed_at else None,
        }
        if fill
        else None
    )
    computed_settlement = parlay.settlement_outcome or evaluate_parlay_settlement(legs_out)
    return {
        "id": str(parlay.id),
        "wallet_id": str(parlay.wallet_id),
        "wallet_address": parlay.wallet_address,
        "base_token": parlay.base_token,
        "base_token_symbol": parlay.base_token_symbol,
        "stake_amount": canonical_decimal(parlay.stake_amount),
        "state": parlay.state,
        "parlay_market_hash": parlay.parlay_market_hash,
        "external_order_id": parlay.external_order_id,
        "quoted_percentage_odds": str(int(parlay.quoted_percentage_odds)) if parlay.quoted_percentage_odds else None,
        "quoted_decimal_odds": canonical_decimal(parlay.quoted_decimal_odds) if parlay.quoted_decimal_odds else None,
        "expected_payout": canonical_decimal(parlay.expected_payout) if parlay.expected_payout else None,
        "reference_combined_odds": canonical_decimal(combined_ref_odds.quantize(Decimal("0.0001"))) if has_all_refs else None,
        "quote_expires_at": parlay.quote_expires_at.isoformat() if parlay.quote_expires_at else None,
        "settlement_outcome": computed_settlement,
        "error_code": parlay.error_code,
        "leg_count": len(legs_out),
        "legs": legs_out,
        "fill": fill_dict,
        "created_at": parlay.created_at.isoformat(),
        "updated_at": parlay.updated_at.isoformat(),
        "pnl": parlay_pnl(
            state=parlay.state,
            stake_amount=parlay.stake_amount,
            quoted_decimal_odds=parlay.quoted_decimal_odds,
            expected_payout=parlay.expected_payout,
            settlement_outcome=computed_settlement,
            fill=fill_dict,
            currency=parlay.base_token_symbol,
        ),
    }
