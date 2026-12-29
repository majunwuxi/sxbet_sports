"""Reconcile SX Bet OBv3 orders and fills against GET /orders-v3 and GET /fills."""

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
        if intent.state in ("filled", "rejected", "cancelled", "expired") and intent.cancel_state is None:
            return {"status": "terminal", "state": intent.state}
        wallet = wallet_for(settings, intent.wallet_id)
        market_hash = intent.market_hash
        ext_id = intent.external_order_id
        decimals = intent.base_token_decimals

    adapter = adapter_cls(settings, wallet)
    orders = adapter.fetch_orders(market_hashes=[market_hash])
    fills = adapter.fetch_fills(market_hashes=[market_hash])
    matched_order = None
    for row in orders:
        rid = str(row.get("orderId") or row.get("id") or "")
        cid = str(row.get("clientOrderId") or "")
        if (ext_id and rid == ext_id) or cid == str(intent_id):
            matched_order = row
            break
    relevant_fills = [
        f
        for f in fills
        if str(f.get("orderId") or "") in ({ext_id} if ext_id else set())
        or str(f.get("clientOrderId") or "") == str(intent_id)
    ]
    return {"order": matched_order, "fills": relevant_fills, "decimals": decimals}


def apply_order_reconcile(db: Session, intent_id: uuid.UUID, payload: dict) -> tuple[bool, timedelta | None]:
    intent = db.scalar(select(TradeIntent).where(TradeIntent.id == intent_id).with_for_update())
    if not intent:
        return True, None
    now = db_now(db)
    order = payload.get("order")
    fills = payload.get("fills") or []
    decimals = int(payload.get("decimals") or intent.base_token_decimals)

    for raw in fills:
        fill_id = str(raw.get("fillId") or raw.get("id") or raw.get("txHash") or "")
        if not fill_id:
            continue
        exists = db.scalar(
            select(TradeFill.id).where(TradeFill.intent_id == intent.id, TradeFill.external_fill_id == fill_id)
        )
        if exists:
            continue
        raw_stake = raw.get("stake") or raw.get("fillAmount") or raw.get("size")
        raw_odds = raw.get("percentageOdds") or str(intent.percentage_odds)
        if not raw_stake:
            continue
        stake = base_units_to_decimal(raw_stake, decimals)
        prob = percentage_odds_to_prob(raw_odds)
        pay = expected_payout(stake, prob)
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
                role=intent.order_mode,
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

    if not isinstance(order, dict):
        return False, timedelta(seconds=60)

    ext_status = str(order.get("status") or "").upper()
    reason = str(order.get("inactiveReason") or "").upper()
    ext_id = str(order.get("orderId") or order.get("id") or "")
    if ext_id and not intent.external_order_id:
        intent.external_order_id = ext_id
    raw_filled = order.get("filledSize") or order.get("fillAmount")
    filled_stake = base_units_to_decimal(raw_filled, decimals) if raw_filled not in (None, "") else intent.filled_stake

    new_state = intent.state
    if ext_status == "ACTIVE":
        new_state = "partially_filled" if (filled_stake and filled_stake > 0) else "pending"
    elif ext_status == "INACTIVE":
        if reason == "FILLED" or (filled_stake and filled_stake >= intent.stake_amount):
            new_state = "filled"
        elif reason in ("CANCELLED", "CANCELED"):
            new_state = "cancelled"
        elif reason == "EXPIRED":
            new_state = "expired"
        elif filled_stake and filled_stake > 0:
            new_state = "filled"
        else:
            new_state = "cancelled"

    if filled_stake is not None:
        intent.filled_stake = min(filled_stake, intent.stake_amount)

    if new_state != intent.state:
        intent.state = new_state
        intent.updated_at = now
        if new_state in ("cancelled", "expired"):
            intent.cancel_state = None
            if intent.filled_stake and intent.filled_stake > 0:
                adjust_buy_budget(db, intent.id, intent.filled_stake)
            else:
                release_buy_budget(db, intent.id)
        db.add(TradeStateEvent(id=uuid.uuid4(), intent_id=intent.id, state=new_state, code=reason or "reconciled"))

    terminal = intent.state in ("filled", "cancelled", "expired", "rejected")
    return terminal, (None if terminal else timedelta(seconds=60))
