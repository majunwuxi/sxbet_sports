"""SX Bet OBv3 single-order preview, idempotent submission, cancellation, and serialization."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import time
import uuid
from datetime import timedelta
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .config import Settings
from .exchange_adapter import SxBetAdapter, TradingError
from .markets import valid_link
from .models import (
    Game,
    Job,
    MarketLink,
    ResultBindingRequest,
    SxMarket,
    SxOutcome,
    Team,
    TradeFill,
    TradeIntent,
    TradeStateEvent,
    TradeSubmission,
    WatchedGame,
)
from .order_resolution import judge_sx_outcome
from .pnl import single_pnl
from .prefetch import objects_by_id
from .scheduler import db_now, watch_game
from .sxbet_signing import (
    DEFAULT_LADDER_STEP_SIZE,
    SigningError,
    canonical_decimal,
    decimal_odds_to_prob,
    expected_payout,
    parse_decimal,
    percentage_odds_to_prob,
    prob_to_decimal_odds,
    prob_to_percentage_odds,
    round_percentage_odds_to_ladder,
)

PREVIEW_SECONDS = 30
DEFAULT_ORDER_TTL_SECONDS = 3600
log = logging.getLogger("sxbet.trading")


def wallet_id(address: str) -> uuid.UUID:
    return uuid.uuid5(uuid.NAMESPACE_URL, "sxbet-wallet:" + address.lower())


def wallet_for(settings: Settings, ident: uuid.UUID):
    value = next((w for w in settings.wallets if wallet_id(w.wallet_address) == ident), None)
    if value is None:
        raise TradingError("wallet_not_found", "未找到已配置的钱包")
    return value


def resolve_odds_input(body, ladder_step_size: int = DEFAULT_LADDER_STEP_SIZE) -> tuple[int, Decimal, Decimal]:
    """Accept percentage_odds, implied_prob, or decimal_odds and normalize to ladder-rounded values."""
    try:
        if getattr(body, "percentage_odds", None):
            raw_pct = int(parse_decimal(body.percentage_odds, "percentage_odds"))
        elif getattr(body, "decimal_odds", None):
            raw_pct = prob_to_percentage_odds(decimal_odds_to_prob(body.decimal_odds))
        elif getattr(body, "implied_prob", None):
            raw_pct = prob_to_percentage_odds(body.implied_prob)
        else:
            raise TradingError("invalid_odds", "必须提供赔率或隐含概率")
        pct = round_percentage_odds_to_ladder(raw_pct, ladder_step_size)
        prob = percentage_odds_to_prob(pct)
        dec_odds = prob_to_decimal_odds(prob)
        return pct, prob, dec_odds
    except SigningError as exc:
        raise TradingError("invalid_odds", str(exc)) from exc


def normalize_order_request(body, ladder_step_size: int = DEFAULT_LADDER_STEP_SIZE):
    try:
        stake = parse_decimal(body.stake_amount, "投注额")
    except SigningError as exc:
        raise TradingError("invalid_amount", str(exc)) from exc
    if stake <= 0 or stake.adjusted() >= 20 or stake.as_tuple().exponent < -18:
        raise TradingError("invalid_amount", "投注额超出有效精度或范围")

    order_mode = getattr(body, "order_mode", "taker")
    if order_mode not in ("maker", "taker"):
        raise TradingError("invalid_mode", "order_mode 仅支持 maker 或 taker")
    tif = getattr(body, "time_in_force", "GTC" if order_mode == "maker" else "IOC")
    if order_mode == "maker" and tif != "GTC":
        raise TradingError("invalid_tif", "Maker 挂单仅支持 GTC")
    if order_mode == "taker" and tif not in ("IOC", "FOK"):
        raise TradingError("invalid_tif", "Taker 吃单仅支持 IOC 或 FOK")

    pct, prob, dec_odds = resolve_odds_input(body, ladder_step_size)
    payout = expected_payout(stake, prob)
    expiry_seconds = int(getattr(body, "expiry_seconds", DEFAULT_ORDER_TTL_SECONDS) or DEFAULT_ORDER_TTL_SECONDS)
    if not (60 <= expiry_seconds <= 7 * 86400):
        raise TradingError("invalid_expiry", "订单有效期必须在 60 秒到 7 天之间")

    data = {
        "wallet_id": str(body.wallet_id),
        "market_link_id": str(body.market_link_id),
        "outcome_id": str(body.outcome_id),
        "order_mode": order_mode,
        "time_in_force": tif,
        "stake_amount": canonical_decimal(stake),
        "percentage_odds": str(pct),
        "implied_prob": canonical_decimal(prob.quantize(Decimal("0.000000000001"))),
        "decimal_odds": canonical_decimal(dec_odds.quantize(Decimal("0.00000001"))),
        "expected_payout": canonical_decimal(payout.quantize(Decimal("0.00000001"))),
        "expiry_seconds": expiry_seconds,
    }
    return data, stake, pct, prob, dec_odds, payout, expiry_seconds


def fingerprint(data: dict) -> str:
    stable = {k: v for k, v in data.items() if k != "expiry_seconds"}
    return hashlib.sha256(json.dumps(stable, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def encode_token(settings: Settings, payload: dict) -> str:
    value = base64.urlsafe_b64encode(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()).decode().rstrip("=")
    signature = hmac.new(
        settings.auth_secret.get_secret_value().encode(), ("sx-single-preview:" + value).encode(), hashlib.sha256
    ).hexdigest()
    return f"{value}.{signature}"


def decode_token(settings: Settings, token: str) -> dict:
    try:
        encoded, signature = token.split(".", 1)
        expected = hmac.new(
            settings.auth_secret.get_secret_value().encode(), ("sx-single-preview:" + encoded).encode(), hashlib.sha256
        ).hexdigest()
        if not hmac.compare_digest(signature, expected):
            raise ValueError("bad sig")
        value = json.loads(base64.urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4)))
        if not isinstance(value, dict):
            raise ValueError("not dict")
        return value
    except Exception as exc:
        raise TradingError("preview_stale", "预览无效或已过期，请重新预览") from exc


def resolve_link(db: Session, market_link_id: uuid.UUID, outcome_id: uuid.UUID):
    link = db.get(MarketLink, market_link_id)
    outcome = db.get(SxOutcome, outcome_id)
    if not link or not outcome or link.market_id != outcome.market_id:
        raise TradingError("mapping_invalid", "市场映射或选项不存在")
    market = db.get(SxMarket, link.market_id)
    if not market or market.status != "ACTIVE" or market.market_type == 88:
        raise TradingError("market_unavailable", "市场当前不可接单")
    if not valid_link(db, link):
        raise TradingError("mapping_invalid", "赛事映射未确认或已过期，请先刷新市场")
    return link, market, outcome


def prepare(engine, settings: Settings, body, adapter_cls=SxBetAdapter) -> dict:
    wallet = wallet_for(settings, body.wallet_id)
    adapter = adapter_cls(settings, wallet)
    meta = adapter.get_metadata()
    step_size = int(meta.get("oddsLadderStepSize") or DEFAULT_LADDER_STEP_SIZE)
    data, stake, pct, prob, dec_odds, payout, _ = normalize_order_request(body, step_size)

    with Session(engine) as db:
        link, market, outcome = resolve_link(db, body.market_link_id, body.outcome_id)
        game_id = link.game_id
        market_hash = market.market_hash
        base_token = market.base_token
        now = db_now(db)

    inspection = adapter.inspect_order(market_hash, base_token, stake, pct, data["time_in_force"])
    token = encode_token(
        settings,
        {
            "fingerprint": fingerprint(data),
            "book_version": inspection.book_version,
            "expiry_seconds": data["expiry_seconds"],
            "market_hash": market_hash,
            "is_outcome_one": outcome.is_outcome_one,
            "expires_at": int((now + timedelta(seconds=PREVIEW_SECONDS)).timestamp()),
        },
    )
    return {
        "preview_token": token,
        "expires_at": (now + timedelta(seconds=PREVIEW_SECONDS)).isoformat(),
        "game_id": str(game_id),
        "market_hash": market_hash,
        "is_outcome_one": outcome.is_outcome_one,
        "base_token": inspection.base_token,
        "base_token_symbol": inspection.base_token_symbol,
        "base_token_decimals": inspection.base_token_decimals,
        "ladder_step_size": inspection.ladder_step_size,
        "min_order_size": canonical_decimal(inspection.min_order_size),
        "balance": canonical_decimal(inspection.balance) if inspection.balance is not None else None,
        "allowance": canonical_decimal(inspection.allowance) if inspection.allowance is not None else None,
        "allowance_status": inspection.allowance_status,
        "maintenance_post_only": inspection.maintenance_post_only,
        "book_observed_at": now.isoformat(),
        **data,
        "warnings": ["SX Bet 真实资金订单；Maker 挂单未成交前可撤单"],
    }


def get_existing(db: Session, wallet_uuid: uuid.UUID, request_id: uuid.UUID, fp: str) -> TradeIntent | None:
    intent = db.scalar(
        select(TradeIntent).where(TradeIntent.wallet_id == wallet_uuid, TradeIntent.client_request_id == request_id)
    )
    if intent and intent.request_fingerprint != fp:
        raise TradingError("idempotency_conflict", "同一幂等键对应不同订单参数")
    return intent


def save_result(
    engine,
    intent_id: uuid.UUID,
    state: str,
    *,
    code: str | None = None,
    order_id: str | None = None,
    filled_stake: Decimal | None = None,
    salt: int | None = None,
) -> None:
    with Session(engine) as db, db.begin():
        job = db.scalar(select(Job).where(Job.trade_intent_id == intent_id).with_for_update())
        intent = db.scalar(select(TradeIntent).where(TradeIntent.id == intent_id).with_for_update())
        if not intent or intent.state not in ("submitting", "unknown", "pending", "partially_filled"):
            return
        now = db_now(db)
        if state in ("rejected", "expired", "cancelled") and (filled_stake is None or filled_stake <= 0):
            from .risk_limits import release_buy_budget

            release_buy_budget(db, intent_id)
        intent.state = state
        if order_id:
            intent.external_order_id = order_id
        if filled_stake is not None:
            intent.filled_stake = filled_stake
        if salt is not None:
            intent.salt = str(salt)
        intent.error_code = code
        intent.updated_at = now

        submission = db.scalar(select(TradeSubmission).where(TradeSubmission.intent_id == intent_id).with_for_update())
        if submission:
            submission.state = state
            submission.error_code = code
            submission.finished_at = now
        db.add(TradeStateEvent(id=uuid.uuid4(), intent_id=intent.id, state=state, code=code))

        if state in ("pending", "partially_filled", "filled") and intent.game_id:
            from .result_binding import request_binding_for_accepted_order

            request_binding_for_accepted_order(db, intent.game_id)
        if job and job.status == "pending":
            if state in ("rejected", "expired", "cancelled"):
                job.status = "done"
            else:
                job.due_at = now + timedelta(seconds=30)


def execute(engine, settings: Settings, body, request_id: uuid.UUID, adapter_cls=SxBetAdapter) -> tuple[uuid.UUID, bool]:
    wallet = wallet_for(settings, body.wallet_id)
    adapter = adapter_cls(settings, wallet)
    meta = adapter.get_metadata()
    step_size = int(meta.get("oddsLadderStepSize") or DEFAULT_LADDER_STEP_SIZE)
    data, stake, pct, prob, dec_odds, payout, expiry_seconds = normalize_order_request(body, step_size)
    fp = fingerprint(data)

    with Session(engine) as db:
        existing = get_existing(db, body.wallet_id, request_id, fp)
        if existing:
            return existing.id, False

    token = decode_token(settings, body.preview_token) if getattr(body, "preview_token", None) else None
    with Session(engine) as db:
        now = db_now(db)
        if token and (
            token.get("fingerprint") != fp
            or token.get("expiry_seconds") != expiry_seconds
            or type(token.get("expires_at")) is not int
            or token["expires_at"] <= int(now.timestamp())
        ):
            raise TradingError("preview_stale", "预览已过期或订单参数改变")
        link, market, outcome = resolve_link(db, body.market_link_id, body.outcome_id)
        market_hash = market.market_hash
        base_token = market.base_token
        is_outcome_one = outcome.is_outcome_one
        if token and (token.get("market_hash") != market_hash or token.get("is_outcome_one") != is_outcome_one):
            raise TradingError("preview_stale", "盘口或投注方向已变化，请重新预览")

    inspection = adapter.inspect_order(market_hash, base_token, stake, pct, data["time_in_force"])
    expiry = int(time.time()) + expiry_seconds

    from .risk_limits import reserve_buy_budget

    try:
        with Session(engine) as tx, tx.begin():
            existing = get_existing(tx, body.wallet_id, request_id, fp)
            if existing:
                return existing.id, False
            tx.scalar(select(Game).where(Game.id == link.game_id).with_for_update())
            tx.scalar(select(SxMarket).where(SxMarket.id == link.market_id).with_for_update())
            verified, current, side = resolve_link(tx, body.market_link_id, body.outcome_id)
            if (current.market_hash, current.base_token, side.is_outcome_one) != (market_hash, base_token, is_outcome_one):
                raise TradingError("mapping_changed", "盘口或方向已变化，请重新预览")
            now = db_now(tx)
            intent_id = uuid.uuid4()
            reserve_buy_budget(tx, settings, body.wallet_id, intent_id, stake, inspection.balance)
            intent = TradeIntent(
                id=intent_id,
                wallet_id=body.wallet_id,
                wallet_address=wallet.wallet_address,
                client_request_id=request_id,
                request_fingerprint=fp,
                game_id=verified.game_id,
                market_link_id=verified.id,
                outcome_id=body.outcome_id,
                market_hash=market_hash,
                is_outcome_one=is_outcome_one,
                order_mode=data["order_mode"],
                time_in_force=data["time_in_force"],
                base_token=inspection.base_token,
                base_token_symbol=inspection.base_token_symbol,
                base_token_decimals=inspection.base_token_decimals,
                percentage_odds=Decimal(pct),
                implied_prob=prob.quantize(Decimal("0.000000000001")),
                decimal_odds=dec_odds.quantize(Decimal("0.00000001")),
                stake_amount=stake,
                expected_payout=payout.quantize(Decimal("0.00000001")),
                salt="0",
                expiry=expiry,
                state="submitting",
            )
            tx.add(intent)
            tx.flush()
            game = tx.get(Game, intent.game_id)
            if game and game.provider != "sxbet":
                watch_game(tx, intent.game_id)
            tx.add(TradeSubmission(id=uuid.uuid4(), intent_id=intent.id, state="submitting"))
            tx.add(TradeStateEvent(id=uuid.uuid4(), intent_id=intent.id, state="submitting"))
            tx.add(
                Job(
                    id=uuid.uuid4(),
                    kind="trade_reconcile",
                    dedupe_key="trade:" + str(intent.id),
                    trade_intent_id=intent.id,
                    due_at=now + timedelta(seconds=60),
                    status="pending",
                )
            )
    except IntegrityError as exc:
        with Session(engine) as lookup:
            existing = get_existing(lookup, body.wallet_id, request_id, fp)
            if existing:
                return existing.id, False
            active = lookup.scalar(
                select(TradeIntent).where(
                    TradeIntent.wallet_id == body.wallet_id,
                    TradeIntent.request_fingerprint == fp,
                    TradeIntent.state.in_(["submitting", "pending", "partially_filled", "unknown"]),
                )
            )
            if active:
                raise TradingError("duplicate_unresolved", f"已有相同参数的未解决订单：{active.id}") from exc
        raise

    used_salt, result = adapter.sign_and_submit_order(
        market_hash=market_hash,
        base_token=inspection.base_token,
        stake=stake,
        decimals=inspection.base_token_decimals,
        percentage_odds=pct,
        expiry=expiry,
        is_outcome_one=is_outcome_one,
        time_in_force=data["time_in_force"],
        client_order_id=str(intent_id),
    )
    # A matching outcome is not proof of escrow. Keep the reconcile job active.
    save_result(
        engine,
        intent_id,
        "pending" if result.state == "filled" else result.state,
        code=result.error_code,
        order_id=result.external_order_id,
        filled_stake=result.filled_stake,
        salt=used_salt,
    )
    return intent_id, True


def parse_cancel(response: dict, ext_id: str) -> str:
    data = response.get("data") if isinstance(response.get("data"), dict) else {}

    def contains(field):
        rows = data.get(field)
        return isinstance(rows, list) and any(isinstance(item, dict) and item.get("orderId") == ext_id for item in rows)

    if contains("notCancelled"):
        raise TradingError("sx_cancel_declined", "SX 未撤销该订单，请核对成交状态")
    if not (contains("cancelled") or contains("unconfirmed")):
        raise TradingError("sx_cancel_unknown", "未收到对应的撤单回执，请核对订单状态")
    return "cancel_confirmed" if contains("cancelled") else "cancel_requested"


def cancel_intent(engine, settings: Settings, intent_id: uuid.UUID, adapter_cls=SxBetAdapter) -> dict:
    with Session(engine) as db:
        intent = db.get(TradeIntent, intent_id)
        if not intent:
            raise TradingError("not_found", "订单不存在")
        if intent.state not in ("pending", "partially_filled"):
            raise TradingError("cannot_cancel", f"当前状态 ({intent.state}) 不支持撤单")
        if not intent.external_order_id:
            raise TradingError("cannot_cancel", "订单缺少外部订单号，无法撤单")
        wallet = wallet_for(settings, intent.wallet_id)
        ext_id = intent.external_order_id

    adapter = adapter_cls(settings, wallet)
    response = adapter.cancel_order(ext_id)
    cancel_state = parse_cancel(response, ext_id)
    with Session(engine) as db, db.begin():
        intent = db.scalar(select(TradeIntent).where(TradeIntent.id == intent_id).with_for_update())
        if intent and intent.state in ("pending", "partially_filled"):
            intent.cancel_state = cancel_state
            intent.updated_at = db_now(db)
            db.add(TradeStateEvent(id=uuid.uuid4(), intent_id=intent.id, state=intent.state, code=cancel_state))
    return {"id": str(intent_id), "cancel_state": cancel_state}


def prefetch_intents(db: Session, intents) -> dict:
    intents = list(intents)
    if not intents:
        return {}
    game_ids = {i.game_id for i in intents if i.game_id}
    link_ids = {i.market_link_id for i in intents if i.market_link_id}
    outcome_ids = {i.outcome_id for i in intents if i.outcome_id}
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
    watches = (
        {w.game_id: w for w in db.scalars(select(WatchedGame).where(WatchedGame.game_id.in_(game_ids)))}
        if game_ids
        else {}
    )
    watch_ids = {w.id for w in watches.values()}
    jobs = (
        {
            j.watched_game_id: j
            for j in db.scalars(select(Job).where(Job.watched_game_id.in_(watch_ids), Job.kind == "result_poll"))
        }
        if watch_ids
        else {}
    )
    out = {}
    for intent in intents:
        link = links.get(intent.market_link_id) if intent.market_link_id else None
        game = games.get(intent.game_id) if intent.game_id else None
        watch = watches.get(intent.game_id) if intent.game_id else None
        out[intent.id] = {
            "game": game,
            "link": link,
            "market": markets.get(link.market_id) if link else None,
            "outcome": outcomes.get(intent.outcome_id) if intent.outcome_id else None,
            "home": teams.get(game.home_team_id) if game else None,
            "away": teams.get(game.away_team_id) if game else None,
            "binding": bindings.get(intent.game_id) if intent.game_id else None,
            "watch": watch,
            "job": jobs.get(watch.id) if watch else None,
        }
    return out


def as_data(intent: TradeIntent, db: Session | None = None, fills=None, related=None) -> dict:
    value = {
        "id": str(intent.id),
        "wallet_id": str(intent.wallet_id),
        "wallet_address": intent.wallet_address,
        "game_id": str(intent.game_id) if intent.game_id else None,
        "market_link_id": str(intent.market_link_id) if intent.market_link_id else None,
        "outcome_id": str(intent.outcome_id) if intent.outcome_id else None,
        "market_hash": intent.market_hash,
        "is_outcome_one": intent.is_outcome_one,
        "order_mode": intent.order_mode,
        "time_in_force": intent.time_in_force,
        "base_token": intent.base_token,
        "base_token_symbol": intent.base_token_symbol,
        "base_token_decimals": intent.base_token_decimals,
        "percentage_odds": str(intent.percentage_odds),
        "implied_prob": canonical_decimal(intent.implied_prob),
        "decimal_odds": canonical_decimal(intent.decimal_odds),
        "stake_amount": canonical_decimal(intent.stake_amount),
        "filled_stake": canonical_decimal(intent.filled_stake) if intent.filled_stake is not None else None,
        "expected_payout": canonical_decimal(intent.expected_payout),
        "expiry": intent.expiry,
        "state": intent.state,
        "settlement_outcome": intent.settlement_outcome,
        "external_order_id": intent.external_order_id,
        "cancel_state": intent.cancel_state,
        "error_code": intent.error_code,
        "created_at": intent.created_at.isoformat(),
        "updated_at": intent.updated_at.isoformat(),
        "can_cancel": intent.state in ("pending", "partially_filled") and bool(intent.external_order_id),
    }
    if db is not None:
        if related is None and intent.game_id:
            related = prefetch_intents(db, [intent]).get(intent.id, {})
        related = related or {}
        game = related.get("game")
        market = related.get("market")
        outcome = related.get("outcome")
        home = related.get("home")
        away = related.get("away")
        binding = related.get("binding")
        watch = related.get("watch")
        job = related.get("job")
        verified = bool(
            game
            and binding
            and binding.state == "bound"
            and game.status == "finished"
            and game.home_score is not None
            and game.away_score is not None
        )
        computed_outcome = intent.settlement_outcome
        basis = "已结算" if computed_outcome else "外部赛果尚未绑定核实"
        if game and market and outcome and verified:
            auto_outcome, basis = judge_sx_outcome(
                sport=game.sport,
                market_category=market.market_category,
                outcome_label=outcome.label,
                outcome_one_name=market.outcome_one_name,
                outcome_two_name=market.outcome_two_name,
                is_outcome_one=intent.is_outcome_one,
                line=market.line,
                home=home.source_name if home else None,
                away=away.source_name if away else None,
                home_score=game.home_score,
                away_score=game.away_score,
            )
            if not computed_outcome:
                computed_outcome = auto_outcome
        if fills is None:
            fills = [
                {
                    "stake": f.stake,
                    "implied_prob": f.implied_prob,
                    "payout": f.payout,
                    "status": f.status,
                    "matched_at": f.matched_at,
                }
                for f in db.scalars(select(TradeFill).where(TradeFill.intent_id == intent.id))
            ]
        value.update(
            {
                "home": (home.name_zh or home.source_name) if home else None,
                "away": (away.name_zh or away.source_name) if away else None,
                "sport": game.sport if game else None,
                "starts_at": game.starts_at.isoformat() if game else None,
                "first_poll_at": watch.first_due_at.isoformat() if watch else None,
                "next_poll_at": job.due_at.isoformat() if job and job.status == "pending" else None,
                "market_question": market.question if market else intent.market_hash,
                "market_category": market.market_category if market else None,
                "outcome_label": outcome.label if outcome else ("Outcome 1" if intent.is_outcome_one else "Outcome 2"),
                "game_finished": bool(game and game.status == "finished"),
                "score_verified": verified,
                "settlement_outcome": computed_outcome,
                "result_basis": basis,
                "pnl": single_pnl(
                    state=intent.state,
                    stake_amount=intent.stake_amount,
                    filled_stake=intent.filled_stake,
                    implied_prob=intent.implied_prob,
                    settlement_outcome=computed_outcome,
                    fills=fills,
                    score_verified=verified,
                    currency=intent.base_token_symbol,
                ),
            }
        )
    return value
