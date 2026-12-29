"""Unit tests for SX Bet trading normalization, preview tokens, risk limits, and adapter."""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace

import pytest
from eth_account import Account

from backend.config import Settings
from backend.exchange_adapter import SxBetAdapter, TradingError
from backend.risk_limits import effective_period_limit, period_window
from backend.trading import decode_token, encode_token, normalize_order_request


def _make_settings(acct) -> Settings:
    return Settings(
        _env_file=None,
        database_url="postgresql+psycopg://sxbet:secret@127.0.0.1:5432/sxbet",
        auth_secret="s" * 40,
        public_origin="https://sxbet.example.com",
        wallets=[
            {
                "label": "Main",
                "wallet_address": acct.address,
                "signer_address": acct.address,
                "wallet_type": "EOA",
                "credential_ref": "main",
            }
        ],
        wallet_credentials={
            "main": {
                "private_key": acct.key.hex(),
                "sx_api_key": "test_sx_api_key",
            }
        },
    )


def test_normalize_order_request_maker_and_taker():
    wid = uuid.uuid4()
    lid = uuid.uuid4()
    oid = uuid.uuid4()

    taker_body = SimpleNamespace(
        wallet_id=wid,
        market_link_id=lid,
        outcome_id=oid,
        order_mode="taker",
        time_in_force="IOC",
        stake_amount="10",
        decimal_odds="2.0",
        percentage_odds=None,
        implied_prob=None,
        expiry_seconds=3600,
    )
    data, stake, pct, prob, dec_odds, payout, exp = normalize_order_request(taker_body, 125)
    assert data["order_mode"] == "taker"
    assert data["time_in_force"] == "IOC"
    assert stake == Decimal(10)
    assert pct == 50 * 10**18
    assert prob == Decimal("0.5")
    assert dec_odds == Decimal(2)
    assert payout == Decimal(20)
    assert exp == 3600

    maker_body = SimpleNamespace(**{**taker_body.__dict__, "order_mode": "maker", "time_in_force": "GTC"})
    data2, *_ = normalize_order_request(maker_body, 125)
    assert data2["order_mode"] == "maker"
    assert data2["time_in_force"] == "GTC"

    bad_body = SimpleNamespace(**{**taker_body.__dict__, "order_mode": "maker", "time_in_force": "IOC"})
    with pytest.raises(TradingError) as exc_info:
        normalize_order_request(bad_body, 125)
    assert exc_info.value.code == "invalid_tif"


def test_preview_token_round_trip_and_tamper():
    acct = Account.create()
    settings = _make_settings(acct)
    payload = {"fingerprint": "abc", "book_version": "42", "expires_at": 1900000000}
    token = encode_token(settings, payload)
    assert decode_token(settings, token) == payload
    with pytest.raises(TradingError) as exc_info:
        decode_token(settings, token + "x")
    assert exc_info.value.code == "preview_stale"


def test_risk_limit_period_window_and_fallback():
    tz8 = timezone(timedelta(hours=8))
    period_am, _, day_am, _ = period_window(datetime(2026, 12, 29, 9, 0, tzinfo=tz8))
    period_pm, _, day_pm, _ = period_window(datetime(2026, 12, 29, 15, 0, tzinfo=tz8))
    assert period_am == "am" and day_am.day == 29
    assert period_pm == "pm" and day_pm.day == 29

    split_cfg = SimpleNamespace(max_morning_usd=Decimal(50), max_afternoon_usd=Decimal(100), max_daily_usd=Decimal(200))
    assert effective_period_limit(split_cfg, "am") == Decimal(50)
    assert effective_period_limit(split_cfg, "pm") == Decimal(100)

    legacy_cfg = SimpleNamespace(max_morning_usd=None, max_afternoon_usd=None, max_daily_usd=Decimal(80))
    assert effective_period_limit(legacy_cfg, "am") == Decimal(80)
    assert effective_period_limit(legacy_cfg, "pm") == Decimal(80)


def test_adapter_sign_submit_and_cancel():
    acct = Account.create()
    settings = _make_settings(acct)
    calls: dict[str, object] = {}

    class FakeClient:
        def get_metadata_obv3(self, *, fresh: bool = False):
            return {
                "chainId": 4162,
                "domain": {
                    "name": "OBv3 Escrow",
                    "version": "1",
                    "chainId": 4162,
                    "verifyingContract": "0x890482680C3a0116aBB003B17e7D694D13a6c1eB",
                },
                "oddsLadderStepSize": 125,
            }

        def post_orders_v3(self, api_key, orders, *, wait_for_outcome=True):
            calls["post_api_key"] = api_key
            calls["orders"] = orders
            calls["wait"] = wait_for_outcome
            return {"data": [{"orderId": "ord-123", "status": "FILLED", "filledSize": "10000000"}]}

        def delete_orders_v3(self, api_key, order_ids):
            calls["cancel_api_key"] = api_key
            calls["cancel_ids"] = order_ids
            return {"status": "success"}

    adapter = SxBetAdapter(settings, settings.wallets[0], client=FakeClient())
    salt, res = adapter.sign_and_submit_order(
        market_hash="0x" + "aa" * 32,
        base_token="0x6629ce1cf35cc1329ebb4f63202f3f197b3f050b",
        stake=Decimal(10),
        decimals=6,
        percentage_odds=50 * 10**18,
        expiry=1893456000,
        is_outcome_one=True,
        time_in_force="IOC",
        client_order_id=str(uuid.uuid4()),
    )
    assert salt > 0
    assert res.ok is True
    assert res.state == "filled"
    assert res.external_order_id == "ord-123"
    assert res.filled_stake == Decimal(10)
    assert calls["post_api_key"] == "test_sx_api_key"
    assert calls["wait"] is True

    cancel_res = adapter.cancel_order("ord-123")
    assert cancel_res["status"] == "success"
    assert calls["cancel_ids"] == ["ord-123"]
