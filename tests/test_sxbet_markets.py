"""Unit tests for SX Bet market filtering and normalization."""

from backend.sxbet_markets import names_match, normalize_market

DEFAULT_USDC = "0x6629ce1cf35cc1329ebb4f63202f3f197b3f050b"


def test_filters_outright_and_the_field():
    raw_outright = {
        "marketHash": "0x" + "11" * 32,
        "type": 274,
        "teamOneName": "Real Madrid",
        "teamTwoName": "The Field",
        "outcomeOneName": "Real Madrid",
        "outcomeTwoName": "The Field",
        "leagueLabel": "UEFA Champions League Winner",
    }
    assert normalize_market(raw_outright, DEFAULT_USDC) is None


def test_filters_half_and_quarter_markets():
    raw_half = {
        "marketHash": "0x" + "22" * 32,
        "type": 2,
        "teamOneName": "Lakers",
        "teamTwoName": "Celtics",
        "outcomeOneName": "Over",
        "outcomeTwoName": "Under",
        "group1": "First Half Total",
        "line": 110.5,
    }
    assert normalize_market(raw_half, DEFAULT_USDC) is None


def test_normalizes_full_game_totals_and_spreads():
    raw_total = {
        "marketHash": "0x" + "33" * 32,
        "type": 2,
        "teamOneName": "Arsenal",
        "teamTwoName": "Chelsea",
        "outcomeOneName": "Over",
        "outcomeTwoName": "Under",
        "line": 2.5,
        "status": "ACTIVE",
        "liveEnabled": True,
    }
    market = normalize_market(raw_total, DEFAULT_USDC)
    assert market is not None
    assert market.category == "totals"
    assert str(market.line) == "2.5"
    assert len(market.outcomes) == 2
    assert market.outcomes[0].is_outcome_one is True
    assert market.outcomes[1].is_outcome_one is False
    assert market.base_token == DEFAULT_USDC


def test_names_match():
    assert names_match(["Manchester United", "Man Utd"], "Manchester United FC")
    assert not names_match(["Arsenal"], "Chelsea")
