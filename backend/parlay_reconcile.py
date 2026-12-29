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
from .risk_limits import adjust_buy_budget, release_buy_budget
from .scheduler import db_now
from .sxbet_signing import base_units_to_decimal, prob_to_percentage_odds
from .trade_reconcile import execution_amounts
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
    return adapter.fetch_execution(ext_id, str(parlay_id), mhash)


def apply_parlay_reconcile(db: Session, parlay_id: uuid.UUID, payload: dict) -> tuple[bool, timedelta | None]:
    if payload.get("terminal"):
        return True, None
    parlay = db.scalar(select(ParlayRequest).where(ParlayRequest.id == parlay_id).with_for_update())
    if not parlay or parlay.state in ("confirmed", "failed", "expired", "rejected"):
        return True, None
    order = payload.get("order")
    if not isinstance(order, dict):
        return False, timedelta(seconds=60)
    now = db_now(db)
    status = str(order.get("status") or "").upper()
    reason = str(order.get("inactiveReason") or "").upper()
    if status != "INACTIVE":
        return False, timedelta(seconds=15)
    parlay.external_order_id = order["id"]
    fills = payload.get("fills") or []
    decimals = parlay.base_token_decimals
    stake = execution_amounts(order, fills, decimals, parlay.stake_amount)
    if stake is None:
        return False, timedelta(seconds=15)
    if stake:
        payout = sum(base_units_to_decimal(f["returnAmount"], decimals) for f in fills if f["status"] != "FAILED")
        if payout <= stake:
            raise ValueError("Invalid SX parlay return")
        parlay.state = "confirmed"
        adjust_buy_budget(db, parlay.id, stake)
        if not db.scalar(select(ParlayFill).where(ParlayFill.parlay_id == parlay.id)):
            db.add(
                ParlayFill(
                    id=uuid.uuid4(),
                    parlay_id=parlay.id,
                    stake=stake,
                    percentage_odds=Decimal(prob_to_percentage_odds(stake / payout)),
                    decimal_odds=payout / stake,
                    expected_payout=payout,
                    state="confirmed",
                    observed_at=now,
                    confirmed_at=now,
                )
            )
    else:
        parlay.state = "expired" if reason == "EXPIRED" else "failed"
        release_buy_budget(db, parlay.id)
    parlay.updated_at = now
    db.add(ParlayEvent(id=uuid.uuid4(), parlay_id=parlay.id, state=parlay.state, code=reason[:80] or "reconciled"))
    return True, None
