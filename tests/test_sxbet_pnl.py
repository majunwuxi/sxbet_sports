"""Unit tests for SX Bet PnL calculation and external score resolution."""

from decimal import Decimal

from backend.order_resolution import judge_sx_outcome
from backend.parlay_service import evaluate_parlay_settlement
from backend.pnl import parlay_pnl, single_pnl


def test_single_pnl_won_lost_push_void():
    won = single_pnl(state="filled", stake_amount="10", implied_prob="0.5", settlement_outcome="won", score_verified=True)
    assert won["tone"] == "profit"
    assert won["payout"] == "20"
    assert won["amount"] == "10"

    lost = single_pnl(state="filled", stake_amount="10", implied_prob="0.5", settlement_outcome="lost", score_verified=True)
    assert lost["tone"] == "loss"
    assert lost["payout"] == "0"
    assert lost["amount"] == "10"

    push = single_pnl(state="filled", stake_amount="10", implied_prob="0.5", settlement_outcome="push", score_verified=True)
    assert push["tone"] == "flat"
    assert push["payout"] == "10"
    assert push["amount"] == "0"

    void = single_pnl(state="filled", stake_amount="10", implied_prob="0.5", settlement_outcome="void", score_verified=True)
    assert void["tone"] == "flat"
    assert void["payout"] == "10"


def test_single_pnl_cancelled_without_fill():
    res = single_pnl(state="cancelled", stake_amount="10", filled_stake="0", implied_prob="0.5")
    assert res["tone"] == "na"


def test_parlay_pnl_and_settlement():
    assert evaluate_parlay_settlement([{"settlement_outcome": "won"}, {"settlement_outcome": "won"}]) == "won"
    assert evaluate_parlay_settlement([{"settlement_outcome": "won"}, {"settlement_outcome": "lost"}]) == "lost"
    assert evaluate_parlay_settlement([{"settlement_outcome": "won"}, {"settlement_outcome": "push"}]) == "push"
    assert evaluate_parlay_settlement([{"settlement_outcome": "won"}, {"settlement_outcome": None}]) is None

    res = parlay_pnl(state="confirmed", stake_amount="5", quoted_decimal_odds="4", expected_payout="20", settlement_outcome="won")
    assert res["tone"] == "profit"
    assert res["amount"] == "15"


def test_judge_sx_outcome_markets():
    o, _ = judge_sx_outcome(
        sport="football",
        market_category="totals",
        outcome_label="Over",
        outcome_one_name="Over",
        outcome_two_name="Under",
        is_outcome_one=True,
        line=Decimal("3"),
        home="Arsenal",
        away="Chelsea",
        home_score=2,
        away_score=1,
    )
    assert o == "push"

    o2, _ = judge_sx_outcome(
        sport="nba",
        market_category="spreads",
        outcome_label="Lakers -5.5",
        outcome_one_name="Lakers -5.5",
        outcome_two_name="Celtics +5.5",
        is_outcome_one=True,
        line=Decimal("-5.5"),
        home="Los Angeles Lakers",
        away="Boston Celtics",
        home_score=110,
        away_score=100,
    )
    assert o2 == "won"

    o3, _ = judge_sx_outcome(
        sport="football",
        market_category="dnb",
        outcome_label="Arsenal",
        outcome_one_name="Arsenal",
        outcome_two_name="Chelsea",
        is_outcome_one=True,
        line=None,
        home="Arsenal",
        away="Chelsea",
        home_score=1,
        away_score=1,
    )
    assert o3 == "push"
