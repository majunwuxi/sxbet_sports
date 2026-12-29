"""Opt-in PostgreSQL integration check. All test rows are rolled back."""

import os
import uuid
from decimal import Decimal

import pytest
from sqlalchemy import create_engine, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from backend.models import ParlayFill, ParlayRequest, TradeFill, TradeIntent
from backend.parlay_reconcile import apply_parlay_reconcile
from backend.trade_reconcile import apply_order_reconcile


@pytest.mark.skipif(not os.getenv("SX_TEST_POSTGRES"), reason="requires isolated loopback PostgreSQL")
@pytest.mark.parametrize("combo", [False, True])
def test_ioc_budget_and_fill_replay(combo):
    url = make_url(os.environ["SX_TEST_POSTGRES"])
    assert url.host in ("localhost", "127.0.0.1", "::1") and not url.query
    engine = create_engine(url)
    uid = uuid.uuid4()
    common = dict(
        id=uid,
        wallet_id=uuid.uuid4(),
        wallet_address="0x" + "a" * 40,
        client_request_id=uuid.uuid4(),
        base_token="0x" + "b" * 40,
        stake_amount=Decimal(2),
    )
    if combo:
        obj = ParlayRequest(**common, state="executing", fingerprint="c" * 64)
        reconcile, model, key = apply_parlay_reconcile, ParlayFill, ParlayFill.parlay_id
    else:
        obj = TradeIntent(
            **common,
            state="pending",
            request_fingerprint="c" * 64,
            market_hash="0x" + "e" * 64,
            is_outcome_one=True,
            order_mode="taker",
            time_in_force="IOC",
            percentage_odds=5 * 10**19,
            implied_prob=Decimal("0.5"),
            decimal_odds=2,
            expected_payout=4,
            salt="10",
            expiry=1900000000,
        )
        reconcile, model, key = apply_order_reconcile, TradeFill, TradeFill.intent_id
    fill = {
        "id": str(uuid.uuid4()),
        "status": "MATCHED",
        "fillAmount": "1000000",
        "fillOdds": "40000000000000000000",
        "returnAmount": "2500000",
    }
    payload = {
        "order": {
            "id": str(uuid.uuid4()),
            "status": "INACTIVE",
            "totalBetSize": "2000000",
            "remainingSize": "1000000",
            "inactiveReason": "IOC",
        },
        "fills": [fill],
    }
    with Session(engine) as db:
        db.add(obj)
        db.flush()
        db.execute(
            text(
                "INSERT INTO trade_budget_reservations(order_id,wallet_id,day,period,amount) "
                "VALUES (:id,:wallet,CURRENT_DATE,'am',2)"
            ),
            {"id": uid, "wallet": obj.wallet_id},
        )
        amount = text("SELECT amount FROM trade_budget_reservations WHERE order_id=:id")
        assert not reconcile(db, uid, payload)[0]
        assert db.scalar(amount, {"id": uid}) == 2
        fill["status"] = "LOCKED"
        for _ in range(2):
            assert reconcile(db, uid, payload)[0]
            db.flush()
        assert db.scalar(amount, {"id": uid}) == 1
        assert obj.state == ("confirmed" if combo else "cancelled")
        saved = db.scalars(select(model).where(key == uid)).one()
        assert saved.stake == 1
        assert (saved.expected_payout if combo else saved.payout) == Decimal("2.5")
        db.rollback()
    engine.dispose()
