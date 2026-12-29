"""Reconcile SX Bet OBv3 orders and fills against order detail and GET /fills-v3."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from .config import Settings
from .exchange_adapter import SxBetAdapter
from .models import TradeFill, TradeIntent, TradeStateEvent
from .risk_limits import adjust_buy_budget, release_buy_budget
from .scheduler import db_now
from .sxbet_signing import base_units_to_decimal, expected_payout, percentage_odds_to_prob
from .trading import wallet_for


def fetch_order(engine, intent_id: uuid.UUID, settings: Settings, adapter_cls=SxBetAdapter) -> dict:
    with Session(engine) as db:
        intent = db.get(TradeIntent, intent_id)
        if not intent:
            return {"status": "missing"}
        if intent.state in ("rejected", "cancelled", "expired") and intent.cancel_state is None:
            return {"status": "terminal", "state": intent.state}
        wallet = wallet_for(settings, intent.wallet_id)
        market_hash = intent.market_hash
        ext_id = intent.external_order_id
        decimals = intent.base_token_decimals

    adapter = adapter_cls(settings, wallet)
    return {**adapter.fetch_execution(ext_id, str(intent_id), market_hash), "decimals": decimals}


def execution_amounts(order: dict, fills: list[dict], decimals: int, stake: Decimal):
    """Do not release reserves while order and fill feeds disagree."""
    total = base_units_to_decimal(order["totalBetSize"], decimals)
    remaining = base_units_to_decimal(order["remainingSize"], decimals)
    if total != stake or remaining > total:
        raise ValueError("SX order size mismatch")
    matched = total - remaining
    observed = Decimal(0)
    locked = Decimal(0)
    for row in fills:
        size = base_units_to_decimal(row["fillAmount"], decimals)
        observed += size
        if row["status"] in ("LOCKED", "SETTLED"):
            locked += size
        elif row["status"] != "FAILED":
            return None
    return locked if observed == matched else None


def apply_order_reconcile(db: Session, intent_id: uuid.UUID, payload: dict) -> tuple[bool, timedelta | None]:
    if payload.get("status") in ("terminal", "missing"):
        return True, None
    intent = db.scalar(select(TradeIntent).where(TradeIntent.id == intent_id).with_for_update())
    if not intent:
        return True, None
    now = db_now(db)
    order = payload.get("order")
    fills = payload.get("fills") or []
    decimals = int(payload.get("decimals") or intent.base_token_decimals)

    if not isinstance(order, dict) or order.get("status") not in ("ACTIVE", "INACTIVE"):
        return False, timedelta(seconds=15)
    intent.external_order_id = order["id"]
    filled_stake = execution_amounts(order, fills, decimals, intent.stake_amount)
    if filled_stake is None:
        return False, timedelta(seconds=15)
    for raw in fills:
        if raw["status"] == "FAILED":
            continue
        fill_id = str(raw.get("fillId") or raw.get("id") or raw.get("txHash") or "")
        if not fill_id:
            continue
        exists = db.scalar(
            select(TradeFill.id).where(TradeFill.intent_id == intent.id, TradeFill.external_fill_id == fill_id)
        )
        if exists:
            continue
        stake = base_units_to_decimal(raw["fillAmount"], decimals)
        raw_odds = raw["fillOdds"]
        prob = percentage_odds_to_prob(raw_odds)
        pay = (
            base_units_to_decimal(raw["returnAmount"], decimals)
            if raw.get("returnAmount")
            else expected_payout(stake, prob)
        )
        ts_raw = raw.get("matchedAt") or raw.get("createdAt")
        try:
            matched_at = datetime.fromisoformat(str(ts_raw).replace("Z", "+00:00")) if ts_raw else now
        except ValueError:
            matched_at = now
        if matched_at.tzinfo is None:
            matched_at = matched_at.replace(tzinfo=UTC)
        db.add(
            TradeFill(
                id=uuid.uuid4(),
                intent_id=intent.id,
                external_fill_id=fill_id[:255],
                role="maker" if raw.get("isMaker") else "taker",
                stake=stake,
                percentage_odds=Decimal(str(raw_odds)),
                implied_prob=prob.quantize(Decimal("0.000000000001")),
                payout=pay.quantize(Decimal("0.00000001")),
                status=str(raw.get("status") or "CONFIRMED").upper()[:40],
                tx_hash=str(raw.get("txHash") or "")[:255] or None,
                matched_at=matched_at,
                observed_at=now,
            )
        )

    reason = str(order.get("inactiveReason") or "").upper()
    if order["status"] == "ACTIVE":
        new_state = "partially_filled" if filled_stake else "pending"
    else:
        intent.cancel_state = None
        if filled_stake == intent.stake_amount:
            new_state = "filled"
        elif reason == "EXPIRED":
            new_state = "expired"
        else:
            new_state = "cancelled"
    intent.filled_stake = filled_stake

    if intent.state == "unknown" and filled_stake and intent.game_id:
        from .result_binding import request_binding_for_accepted_order

        request_binding_for_accepted_order(db, intent.game_id)
    if new_state != intent.state:
        intent.state = new_state
        intent.updated_at = now
        if new_state in ("cancelled", "expired"):
            intent.cancel_state = None
            if intent.filled_stake and intent.filled_stake > 0:
                adjust_buy_budget(db, intent.id, intent.filled_stake)
            else:
                release_buy_budget(db, intent.id)
        db.add(TradeStateEvent(id=uuid.uuid4(), intent_id=intent.id, state=new_state, code=reason[:80] or "reconciled"))

    terminal = intent.state in ("filled", "cancelled", "expired", "rejected")
    return terminal, (None if terminal else timedelta(seconds=60))
