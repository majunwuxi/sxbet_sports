import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock

import pytest
from pydantic import ValidationError

from backend import parlay_service as service
from backend.exchange_adapter import SubmitOrderResult, TradingError
from backend.parlay_api import BindParlayQuoteBody, ExecuteParlayBody
from backend.parlay_service import _parlay_min_expiry_seconds, _verify_market
from backend.sxbet_signing import DEFAULT_LADDER_STEP_SIZE, LADDER_BASE_UNIT


def test_matching_market_allows_reordered_legs():
    adapter = Mock()
    adapter.client.find_market.return_value = {"legs": [
        {"marketHash": "B", "bettingOutcomeOne": False},
        {"marketHash": "A", "bettingOutcomeOne": True},
    ]}
    result = _verify_market(adapter, "parent", {"a": True, "b": False})
    assert len(result["legs"]) == 2
    adapter.client.find_market.assert_called_once_with("parent")


def test_matching_market_allows_official_legs_without_betting_outcome_one():
    adapter = Mock()
    adapter.client.find_market.return_value = {
        "status": "ACTIVE",
        "legs": [
            {"marketHash": "B", "status": "ACTIVE"},
            {"marketHash": "A", "status": "ACTIVE"},
        ],
    }
    result = _verify_market(adapter, "parent", {"a": True, "b": False})
    assert len(result["legs"]) == 2


def test_inactive_leg_blocked():
    adapter = Mock()
    adapter.client.find_market.return_value = {
        "legs": [
            {"marketHash": "a", "status": "ACTIVE"},
            {"marketHash": "b", "status": "INACTIVE"},
        ]
    }
    with pytest.raises(TradingError) as error:
        _verify_market(adapter, "parent", {"a": True, "b": False})
    assert error.value.code == "parlay_leg_inactive"


@pytest.mark.parametrize("second", [
    {"marketHash": "b", "bettingOutcomeOne": 0},
    {"marketHash": "b", "bettingOutcomeOne": True},
    {"marketHash": "a", "bettingOutcomeOne": True},
    {"marketHash": "c"},
    None,
])
def test_unverified_parlay_blocked(second):
    adapter = Mock()
    adapter.client.find_market.return_value = {"legs": [
        {"marketHash": "a", "bettingOutcomeOne": True}, second,
    ]}
    with pytest.raises(TradingError) as error:
        _verify_market(adapter, "parent", {"a": True, "b": False})
    assert error.value.code == "parlay_unverified"


def test_quote_constraints():
    parent = "0x" + "a" * 64
    for ttl in [0, 61, True]:
        with pytest.raises(ValidationError):
            BindParlayQuoteBody(parlay_market_hash=parent, remaining_seconds=ttl)
    with pytest.raises(ValidationError):
        ExecuteParlayBody(parlay_market_hash=parent)


def test_parlay_min_expiry_seconds_pregame_vs_live():
    now_ts = 1_700_000_000
    meta = {
        "bettingDelay": {
            "liveMsDefault": 8000,
            "pregameMsDefault": 0,
            "sportIdToMs": {"5": 10000},
            "leagueIdToMs": {"1": 4000},
        }
    }
    pregame = {"legs": [{"gameTime": now_ts + 3600, "sportId": 5, "leagueId": 2}]}
    assert _parlay_min_expiry_seconds(meta, pregame, now_ts) == 3

    live_league = {"legs": [{"gameTime": now_ts - 60, "sportId": 5, "leagueId": 1}]}
    assert _parlay_min_expiry_seconds(meta, live_league, now_ts) == 7

    live_sport = {"legs": [{"gameTime": now_ts - 60, "sportId": 5, "leagueId": 999}]}
    assert _parlay_min_expiry_seconds(meta, live_sport, now_ts) == 13

    live_default = {"legs": [{"gameTime": now_ts - 60, "sportId": 99, "leagueId": 999}]}
    assert _parlay_min_expiry_seconds(meta, live_default, now_ts) == 11


def test_bind_and_quote_selects_depth_and_rounds_up(monkeypatch):
    now = datetime(2026, 1, 1, tzinfo=UTC)
    parlay_id = uuid.uuid4()
    parent = "0x" + "a" * 64
    leg_a = "0x" + "b" * 64
    leg_b = "0x" + "c" * 64
    ticket = SimpleNamespace(
        id=parlay_id,
        wallet_id=uuid.uuid4(),
        stake_amount=Decimal("5"),
        base_token_decimals=6,
        state="requesting",
        parlay_market_hash=None,
        quote_expires_at=None,
        quoted_percentage_odds=None,
        quoted_decimal_odds=None,
        expected_payout=None,
        updated_at=now,
    )
    db = MagicMock()
    db.__enter__.return_value = db
    db.get.return_value = ticket
    db.scalar.return_value = ticket
    db.scalars.return_value = [
        SimpleNamespace(market_hash=leg_a, is_outcome_one=True),
        SimpleNamespace(market_hash=leg_b, is_outcome_one=False),
    ]
    monkeypatch.setattr(service, "Session", Mock(return_value=db))
    monkeypatch.setattr(service, "db_now", lambda db: now)
    monkeypatch.setattr(service, "wallet_for", lambda *_: SimpleNamespace(wallet_address="0x" + "1" * 40))
    monkeypatch.setattr(service, "parlay_data", lambda db, p: {"pct": str(int(p.quoted_percentage_odds))})

    step = DEFAULT_LADDER_STEP_SIZE * int(LADDER_BASE_UNIT)
    level1 = 25 * 10**18
    level2 = 25 * 10**18 + step + 1  # non-multiple -> must round UP to + 2 * step
    adapter = Mock()
    adapter.return_value.client.find_market.return_value = {
        "legs": [{"marketHash": leg_a, "status": "ACTIVE"}, {"marketHash": leg_b, "status": "ACTIVE"}]
    }
    adapter.return_value.get_metadata.return_value = {"oddsLadderStepSize": DEFAULT_LADDER_STEP_SIZE}
    adapter.return_value.get_orderbook.return_value = {
        "outcomeOne": [
            {"percentageOdds": str(level1), "size": "2000000"},
            {"percentageOdds": str(level2), "size": "4000000"},
        ]
    }

    res = service.bind_and_quote_parlay(None, None, parlay_id, parent, adapter)
    expected_pct = 25 * 10**18 + 2 * step
    assert res["pct"] == str(expected_pct)
    assert ticket.quoted_percentage_odds == Decimal(expected_pct)


def test_execute_parlay_preserves_sx_error_code(monkeypatch):
    now = datetime(2026, 1, 1, tzinfo=UTC)
    parlay_id = uuid.uuid4()
    parent = "0x" + "a" * 64
    leg_a = "0x" + "b" * 64
    leg_b = "0x" + "c" * 64
    pct = 25 * 10**18
    ticket = SimpleNamespace(
        id=parlay_id,
        wallet_id=uuid.uuid4(),
        state="quoted",
        parlay_market_hash=parent,
        base_token="0x" + "2" * 40,
        stake_amount=Decimal("5"),
        base_token_decimals=6,
        quoted_percentage_odds=Decimal(pct),
        quote_expires_at=now + timedelta(seconds=30),
        external_order_id=None,
        error_code=None,
        updated_at=now,
    )
    db = MagicMock()
    db.__enter__.return_value = db
    db.get.return_value = ticket
    db.scalar.side_effect = [ticket, None, ticket]
    db.scalars.return_value = [
        SimpleNamespace(market_hash=leg_a, is_outcome_one=True),
        SimpleNamespace(market_hash=leg_b, is_outcome_one=False),
    ]
    monkeypatch.setattr(service, "Session", Mock(return_value=db))
    monkeypatch.setattr(service, "db_now", lambda db: now)
    monkeypatch.setattr(service, "wallet_for", lambda *_: SimpleNamespace(wallet_address="0x" + "1" * 40))
    monkeypatch.setattr(service, "reserve_buy_budget", Mock())
    monkeypatch.setattr(service, "release_buy_budget", Mock())
    monkeypatch.setattr(service, "parlay_data", lambda db, p: {"state": p.state, "error_code": p.error_code})

    adapter = Mock()
    adapter.return_value.client.find_market.return_value = {
        "legs": [{"marketHash": leg_a, "status": "ACTIVE"}, {"marketHash": leg_b, "status": "ACTIVE"}]
    }
    adapter.return_value.get_metadata.return_value = {"bettingDelay": {"pregameMsDefault": 0, "liveMsDefault": 8000}}
    adapter.return_value.inspect_order.return_value = SimpleNamespace(balance=Decimal("100"))
    adapter.return_value.sign_and_submit_order.return_value = (
        1,
        SubmitOrderResult(
            ok=False,
            state="rejected",
            error_code="PARLAY_ORDER_EXPIRY_BEYOND_PARLAY_EXPIRY",
            message="PARLAY_ORDER_EXPIRY_BEYOND_PARLAY_EXPIRY",
        ),
    )
    settings = SimpleNamespace(parlay_execution_enabled=True)
    res = service.execute_parlay(None, settings, parlay_id, adapter, expected_hash=parent, expected_pct=pct)
    assert res == {"state": "rejected", "error_code": "PARLAY_ORDER_EXPIRY_BEYOND_PARLAY_EXPIRY"}


def test_execute_parlay_rejects_expiry_inside_betting_delay(monkeypatch):
    now = datetime(2026, 1, 1, tzinfo=UTC)
    parlay_id = uuid.uuid4()
    parent = "0x" + "a" * 64
    leg_a = "0x" + "b" * 64
    leg_b = "0x" + "c" * 64
    pct = 25 * 10**18
    ticket = SimpleNamespace(
        id=parlay_id,
        wallet_id=uuid.uuid4(),
        state="quoted",
        parlay_market_hash=parent,
        base_token="0x" + "2" * 40,
        stake_amount=Decimal("5"),
        base_token_decimals=6,
        quoted_percentage_odds=Decimal(pct),
        quote_expires_at=now + timedelta(seconds=8),
        external_order_id=None,
        error_code=None,
        updated_at=now,
    )
    db = MagicMock()
    db.__enter__.return_value = db
    db.get.return_value = ticket
    db.scalar.return_value = ticket
    db.scalars.return_value = [
        SimpleNamespace(market_hash=leg_a, is_outcome_one=True),
        SimpleNamespace(market_hash=leg_b, is_outcome_one=False),
    ]
    monkeypatch.setattr(service, "Session", Mock(return_value=db))
    monkeypatch.setattr(service, "db_now", lambda db: now)
    monkeypatch.setattr(service, "wallet_for", lambda *_: SimpleNamespace(wallet_address="0x" + "1" * 40))

    adapter = Mock()
    adapter.return_value.client.find_market.return_value = {
        "legs": [
            {"marketHash": leg_a, "status": "ACTIVE", "gameTime": int(now.timestamp()) - 60, "sportId": 5},
            {"marketHash": leg_b, "status": "ACTIVE"},
        ]
    }
    adapter.return_value.get_metadata.return_value = {
        "bettingDelay": {"liveMsDefault": 8000, "pregameMsDefault": 0, "sportIdToMs": {"5": 10000}}
    }
    adapter.return_value.inspect_order.return_value = SimpleNamespace(balance=Decimal("100"))
    settings = SimpleNamespace(parlay_execution_enabled=True)
    with pytest.raises(TradingError) as err:
        service.execute_parlay(None, settings, parlay_id, adapter, expected_hash=parent, expected_pct=pct)
    assert err.value.code == "parlay_expired"
    adapter.return_value.sign_and_submit_order.assert_not_called()
