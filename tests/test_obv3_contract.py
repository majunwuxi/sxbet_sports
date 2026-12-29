"""Offline contract tests based on the SX OBv3 OpenAPI examples."""

import json
import uuid
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import MagicMock

import httpx
import pytest

from backend import trade_reconcile
from backend.exchange_adapter import parse_submission
from backend.sxbet_client import SxBetApiError, SxBetClient


@pytest.mark.parametrize(
    ("state", "amount", "expected"),
    [
        ("FULLY_FILLED", "2000000", "filled"),
        ("RESTED", "0", "pending"),
        ("PARTIAL_FILL_DONE", "500000", "partially_filled"),
        ("PARTIAL_FILL_RESTED", "500000", "partially_filled"),
        ("CANCELLED", "0", "cancelled"),
        ("TIMEOUT", "0", "unknown"),
        ("FULLY_FILLED", "1", "unknown"),
        ("CANCELLED", "1", "unknown"),
    ],
)
def test_matching_result(state, amount, expected):
    result = parse_submission(
        {"orderId": "oid", "status": "SUBMITTED", "outcome": {"state": state, "fillAmount": amount}}, 6, Decimal(2)
    )
    assert result.state == expected
    assert result.external_order_id == "oid"


def test_failure_reason():
    result = parse_submission({"status": "FAILED", "failureReason": "INVALID_MARKET"}, 6, Decimal(2))
    assert result.error_code == "INVALID_MARKET" and not result.ok


def test_authenticated_requests():
    seen = []

    def handle(request):
        assert request.headers["x-sx-api-key"] == "test"
        path = request.url.path
        seen.append(path)
        params = dict(request.url.params)
        if request.method == "DELETE":
            if path == "/orders-v3":
                assert json.loads(request.content) == {"orders": [{"orderId": "oid"}]}
            else:
                assert path == "/orders-v3/market" and params == {"marketHash": "mh"} and not request.content
            return httpx.Response(200, json={"status": "success"})
        if path in ("/orders-v3/client/cid", "/orders-v3/oid"):
            data = {"order": {"id": "oid", "clientOrderId": "cid"}}
        elif path == "/fills-v3":
            assert params.pop("orderId") == "oid"
            if params:
                assert params == {"nextKey": "cursor"}
                data = {"fills": [{"id": "b"}]}
            else:
                data = {"fills": [{"id": "a"}], "nextKey": "cursor"}
        else:
            assert path == "/orders-v3" and params == {"marketHash": "mh"}
            data = {"orders": []}
        return httpx.Response(200, json={"data": data})

    with httpx.Client(transport=httpx.MockTransport(handle)) as http:
        c = SxBetClient(http_client=http)
        for oid in ("oid", None):
            assert c.get_order("test", oid, "cid")["id"] == "oid"
        assert len(c.get_fills("test", order_id="oid")) == 2
        assert c.get_orders_v3("test", market_hashes=["MH"]) == []
        c.delete_orders_v3("test", ["oid"])
        c.delete_market_orders_v3("test", "MH")
    assert len(seen) == 7


def test_cursor_loop_fails_closed():
    def loop(req):
        return httpx.Response(200, json={"data": {"orders": [], "nextKey": "same"}})

    with httpx.Client(transport=httpx.MockTransport(loop)) as http, pytest.raises(SxBetApiError):
        SxBetClient(http_client=http).get_orders_v3("key")


@pytest.mark.parametrize(
    ("status", "done", "cost"),
    [
        ("MATCHED", False, None),
        ("FAILED", True, 0),
        ("LOCKED", True, 1),
        ("SETTLED", True, 1),
    ],
)
def test_partial_ioc_reconciliation(monkeypatch, status, done, cost):
    db = MagicMock()
    intent = SimpleNamespace(
        id=uuid.uuid4(),
        stake_amount=Decimal(2),
        state="partially_filled",
        base_token_decimals=6,
        cancel_state="cancel_requested",
    )
    db.scalar.side_effect = [intent, None]
    adjust, release = MagicMock(), MagicMock()
    monkeypatch.setattr(trade_reconcile, "adjust_buy_budget", adjust)
    monkeypatch.setattr(trade_reconcile, "release_buy_budget", release)
    monkeypatch.setattr(trade_reconcile, "db_now", lambda db: None)
    data = {
        "order": {
            "id": "oid",
            "status": "INACTIVE",
            "totalBetSize": "2000000",
            "remainingSize": "1000000",
            "inactiveReason": "IOC",
        },
        "fills": [
            {
                "id": "fi",
                "status": status,
                "fillAmount": "1000000",
                "fillOdds": "40000000000000000000",
                "returnAmount": "2500000",
                "createdAt": "2026-01-01T00:00:00Z",
            }
        ],
    }
    assert trade_reconcile.apply_order_reconcile(db, intent.id, data)[0] is done
    if cost:
        adjust.assert_called_once_with(db, intent.id, Decimal(1))
        assert db.add.call_args_list[0].args[0].payout == Decimal("2.5")
    elif done:
        release.assert_called_once_with(db, intent.id)
    else:
        adjust.assert_not_called()
        release.assert_not_called()


def test_wait_for_all_fill_pages():
    assert trade_reconcile.execution_amounts({"totalBetSize": "10", "remainingSize": "0"}, [], 0, Decimal(10)) is None


@pytest.mark.parametrize(
    ("field", "expected"), [("cancelled", "cancel_confirmed"), ("unconfirmed", "cancel_requested")]
)
def test_cancel_receipt(field, expected):
    from backend.trading import parse_cancel

    assert parse_cancel({"data": {field: [{"orderId": "oid"}]}}, "oid") == expected


@pytest.mark.parametrize("data", [{"notCancelled": [{"orderId": "oid"}]}, {"cancelled": [{"orderId": "wrong"}]}, None])
def test_cancel_not_confirmed(data):
    from backend.exchange_adapter import TradingError
    from backend.trading import parse_cancel

    with pytest.raises(TradingError):
        parse_cancel({"data": data}, "oid")


def test_production_rejects_mixed_network():
    from backend.config import Settings

    with pytest.raises(ValueError, match="official network"):
        Settings(
            _env_file=None,
            environment="production",
            public_origin="https://example.invalid",
            database_url="postgresql+psycopg://test@localhost/example",
            auth_secret="a" * 48,
            sx_chain_id=79479957,
            sx_api_base_url="https://api.sx.bet",
        )


def test_quick_prices_use_batched_taker_books():
    hashes = ["0x" + format(i, "064x") for i in range(101)]
    sizes = []

    def handler(req):
        assert req.url.path == "/orders-v3/odds/best"
        assert req.headers["x-sx-api-key"] == "example"
        assert req.url.params["showTakerPerspective"] == "true"
        batch = req.url.params["marketHashes"].split(",")
        sizes.append(len(batch))
        rows = [{"marketHash": h, "outcomeOne": None,
                 "outcomeTwo": {"size": "5000000", "percentageOdds": "47000000000000000000"}} for h in batch]
        return httpx.Response(200, json={"data": {"bestOdds": rows}})

    with httpx.Client(transport=httpx.MockTransport(handler)) as http:
        result = SxBetClient(http_client=http).best_taker_odds(hashes, "example")
    assert len(result) == 101 and max(sizes) <= 100
    assert result[hashes[-1]]["outcomeOne"] is None
    assert result[hashes[-1]]["outcomeTwo"]["percentageOdds"] == "47000000000000000000"
