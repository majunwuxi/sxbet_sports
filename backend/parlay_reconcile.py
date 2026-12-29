"""Reconcile SX Bet parlay execution against GET /orders-v3."""

from __future__ import annotations

import uuid
from datetime import timedelta
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from .config import Settings
from .exchange_adapter import SxBetAdapter
from .models import ParlayEvent, ParlayFill, ParlayRequest
from .risk_limits import release_buy_budget
from .scheduler import db_now
from .trading import wallet_for


def fetch_parlay(engine, parlay_id: uuid.UUID, settings: Settings, adapter_cls=SxBetAdapter) -> dict:
    with Session(engine) as db:
        parlay = db.get(ParlayRequest, parlay_id)
        if not parlay or not parlay.parlay_market_hash:
            return {"order": None}
        if parlay.state in ("confirmed", "rejected", "failed", "expired"):
            return {"terminal": True, "state": parlay.state}
        wallet = wallet_for(settings, parlay.wallet_id)
        mhash = parlay.parlay_market_hash
        ext_id = parlay.external_order_id

    adapter = adapter_cls(settings, wallet)
    orders = adapter.fetch_orders(market_hashes=[mhash])
    matched = None
    for row in orders:
        rid = str(row.get("orderId") or row.get("id") or "")
        cid = str(row.get("clientOrderId") or "")
        if (ext_id and rid == ext_id) or cid == str(parlay_id):
            matched = row
            break
    return {"order": matched}


def apply_parlay_reconcile(db: Session, parlay_id: uuid.UUID, payload: dict) -> tuple[bool, timedelta | None]:
    if payload.get("terminal"):
        return True, None
    parlay = db.scalar(select(ParlayRequest).where(ParlayRequest.id == parlay_id).with_for_update())
    if not parlay:
        return True, None
    order = payload.get("order")
    if not isinstance(order, dict):
        return False, timedelta(seconds=60)
    now = db_now(db)
    status = str(order.get("status") or "").upper()
    reason = str(order.get("inactiveReason") or "").upper()
    if status == "INACTIVE":
        if reason == "FILLED":
            parlay.state = "confirmed"
            existing = db.scalar(select(ParlayFill).where(ParlayFill.parlay_id == parlay.id))
            if not existing:
                db.add(
                    ParlayFill(
                        id=uuid.uuid4(),
                        parlay_id=parlay.id,
                        stake=parlay.stake_amount,
                        percentage_odds=parlay.quoted_percentage_odds or Decimal("50000000000000000000"),
                        decimal_odds=parlay.quoted_decimal_odds or Decimal("2"),
                        expected_payout=parlay.expected_payout or parlay.stake_amount * Decimal("2"),
                        state="confirmed",
                        observed_at=now,
                        confirmed_at=now,
                    )
                )
        elif reason == "EXPIRED":
            parlay.state = "expired"
            release_buy_budget(db, parlay.id)
        else:
            parlay.state = "failed"
            release_buy_budget(db, parlay.id)
        parlay.updated_at = now
        db.add(ParlayEvent(id=uuid.uuid4(), parlay_id=parlay.id, state=parlay.state, code=reason or "reconciled"))
        return True, None
    return False, timedelta(seconds=60)
