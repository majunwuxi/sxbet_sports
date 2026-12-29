from unittest.mock import Mock

import pytest
from pydantic import ValidationError

from backend.exchange_adapter import TradingError
from backend.parlay_api import BindParlayQuoteBody, ExecuteParlayBody
from backend.parlay_service import _verify_market


def test_matching_market_allows_reordered_legs():
    adapter = Mock()
    adapter.client.find_market.return_value = {"legs": [
        {"marketHash": "B", "bettingOutcomeOne": False},
        {"marketHash": "A", "bettingOutcomeOne": True},
    ]}
    _verify_market(adapter, "parent", {"a": True, "b": False})
    adapter.client.find_market.assert_called_once_with("parent")


@pytest.mark.parametrize("second", [
    {"marketHash": "b"},
    {"marketHash": "b", "bettingOutcomeOne": 0},
    {"marketHash": "b", "bettingOutcomeOne": True},
    {"marketHash": "a", "bettingOutcomeOne": True},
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
