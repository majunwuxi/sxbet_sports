import json
import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock

import httpx
import pytest

from backend import parlay_service as service
from backend.exchange_adapter import SxBetAdapter, TradingError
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


@pytest.mark.parametrize("status,check_status,expected", [
    (401, None, "可获取实时令牌"),
    (403, 401, "实时令牌接口也被拒绝"),
    (403, 429, "验证未完成"),
])
def test_denial_diagnosis(status, check_status, expected):
    client = Mock()
    client.request_parlay.side_effect = SxBetApiError("denied", "secret", status_code=status)
    if check_status:
        client.get_realtime_token.side_effect = SxBetApiError("denied", "secret", status_code=check_status)
    adapter = SxBetAdapter(Mock(), Mock(), client)
    adapter._credential = Mock()
    adapter._credential.return_value.sx_api_key.get_secret_value.return_value = "secret"
    with pytest.raises(TradingError) as caught:
        adapter.request_parlay("token", LEGS)
    assert caught.value.code == f"rfq_http_{status}"
    assert expected in caught.value.message and "secret" not in caught.value.message
    client.request_parlay.assert_called_once()
    client.get_realtime_token.assert_called_once_with("secret")


def test_non_auth_rfq_error_preserves_detail_and_redacts_key():
    client = Mock()
    client.request_parlay.side_effect = SxBetApiError(
        "sx_request_rejected",
        "PARLAY_LEG_INACTIVE secret",
        status_code=400,
        error_detail={"message": "PARLAY_LEG_INACTIVE secret"},
    )
    adapter = SxBetAdapter(Mock(), Mock(), client)
    adapter._credential = Mock()
    adapter._credential.return_value.sx_api_key.get_secret_value.return_value = "secret"
    with pytest.raises(TradingError) as caught:
        adapter.request_parlay("token", LEGS)
    assert caught.value.code == "sx_request_rejected"
    assert "PARLAY_LEG_INACTIVE" in caught.value.message
    assert "secret" not in caught.value.message
