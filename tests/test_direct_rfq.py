import json
import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock

import httpx
import pytest

from backend import parlay_service as service
from backend.exchange_adapter import TradingError
from backend.sxbet_client import SxBetApiError, SxBetClient

HASH = "0x" + "a" * 64
LEGS = {"0x" + "b" * 64: True, "0x" + "c" * 64: False}


@pytest.mark.parametrize("wrapped", [True, False])
def test_rfq_contract(wrapped):
    def handler(req):
        assert req.method == "POST" and req.url.path == "/markets/parlay"
        assert req.headers["x-sx-api-key"] == "test"
        assert json.loads(req.content) == {
            "requestor": "sender", "baseToken": "token", "chainVersion": "SXR",
            "legs": [{"marketHash": key, "bettingOutcomeOne": value} for key, value in LEGS.items()],
        }
        result = {"marketHash": HASH, "expiry": 1900000000000}
        return httpx.Response(200, json={"data": result} if wrapped else result)

    with httpx.Client(transport=httpx.MockTransport(handler)) as http:
        assert SxBetClient(http_client=http).request_parlay("sender", "token", LEGS, "test") == (
            HASH, 1900000000000
        )


@pytest.mark.parametrize("body", [{"marketHash": "bad"}, {"marketHash": HASH, "expiry": 123}])
def test_invalid_rfq(body):
    transport = httpx.MockTransport(lambda req: httpx.Response(200, json=body))
    with httpx.Client(transport=transport) as http, pytest.raises(SxBetApiError):
        SxBetClient(http_client=http).request_parlay("sender", "token", LEGS, "test")


def test_poll_reuses_market_and_honors_expiry(monkeypatch):
    now = datetime(2026, 1, 1, tzinfo=UTC)
    deadline = now + timedelta(seconds=25)
    ticket = SimpleNamespace(
        state="requesting", wallet_address="sender", wallet_id=uuid.uuid4(),
        parlay_market_hash=None, base_token="token",
    )
    db = MagicMock()
    db.__enter__.return_value = db
    db.scalar.return_value = ticket
    db.scalars.return_value = [SimpleNamespace(market_hash=k, is_outcome_one=v) for k, v in LEGS.items()]
    monkeypatch.setattr(service, "Session", Mock(return_value=db))
    monkeypatch.setattr(service, "db_now", lambda db: now)
    monkeypatch.setattr(service, "wallet_for", lambda *_: ticket)
    monkeypatch.setattr(service, "time", Mock())
    adapter = Mock()
    adapter.return_value.request_parlay.return_value = (HASH, int(deadline.timestamp() * 1000))
    quote = Mock(side_effect=[TradingError("parlay_no_quote", "wait"), {}, {}])
    monkeypatch.setattr(service, "bind_and_quote_parlay", quote)
    pid = uuid.uuid4()
    for _ in range(2):
        service.request_parlay_quote(None, None, pid, adapter)
    assert ticket.quote_expires_at == deadline
    assert ticket.parlay_market_hash == HASH
    assert quote.call_count == 3
    adapter.return_value.request_parlay.assert_called_once_with("token", LEGS)
    adapter.return_value.sign_and_submit_order.assert_not_called()
    ticket.state = "executing"
    with pytest.raises(TradingError):
        service.request_parlay_quote(None, None, pid, adapter)
