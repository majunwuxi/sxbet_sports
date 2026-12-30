"""Unit tests for SX Bet OBv3 exact odds math and EIP-712 typed order signing."""

from decimal import Decimal

import pytest
from eth_account import Account
from eth_account.messages import encode_typed_data

from backend.sxbet_signing import (
    DEFAULT_LADDER_STEP_SIZE,
    ORDER_TYPES,
    SigningError,
    build_eip712_order,
    decimal_odds_to_prob,
    expected_payout,
    is_valid_ladder_odds,
    percentage_odds_to_prob,
    prob_to_decimal_odds,
    prob_to_percentage_odds,
    round_percentage_odds_to_ladder,
    round_percentage_odds_to_ladder_up,
    serialize_order_for_api,
    sign_eip712_order,
    stake_to_base_units,
)


def test_odds_conversions_and_ladder_rounding():
    prob = Decimal("0.5")
    pct = prob_to_percentage_odds(prob)
    assert pct == 50 * 10**18
    assert percentage_odds_to_prob(pct) == Decimal("0.5")
    assert prob_to_decimal_odds(prob) == Decimal("2")
    assert decimal_odds_to_prob("2") == Decimal("0.5")

    step = DEFAULT_LADDER_STEP_SIZE * 10**15
    raw = pct + step // 2
    rounded = round_percentage_odds_to_ladder(raw, DEFAULT_LADDER_STEP_SIZE)
    assert rounded == pct
    assert is_valid_ladder_odds(rounded, DEFAULT_LADDER_STEP_SIZE) is True
    assert is_valid_ladder_odds(raw, DEFAULT_LADDER_STEP_SIZE) is False


def test_round_percentage_odds_to_ladder_up():
    step = DEFAULT_LADDER_STEP_SIZE * 10**15
    exact = 50 * 10**18
    assert round_percentage_odds_to_ladder_up(exact, DEFAULT_LADDER_STEP_SIZE) == exact
    assert round_percentage_odds_to_ladder_up(exact + 1, DEFAULT_LADDER_STEP_SIZE) == exact + step
    assert round_percentage_odds_to_ladder_up(Decimal(exact) + Decimal("0.5"), DEFAULT_LADDER_STEP_SIZE) == exact + step
    with pytest.raises(SigningError):
        round_percentage_odds_to_ladder_up(10**20 - 1, DEFAULT_LADDER_STEP_SIZE)
    with pytest.raises(SigningError):
        round_percentage_odds_to_ladder_up(0, DEFAULT_LADDER_STEP_SIZE)


def test_payout_and_base_units():
    assert expected_payout(Decimal("10"), Decimal("0.5")) == Decimal("20")
    assert stake_to_base_units(Decimal("12.345678"), 6) == 12_345_678
    with pytest.raises(SigningError):
        stake_to_base_units(Decimal("1.1234567"), 6)


def test_eip712_order_signing_round_trip():
    acct = Account.create()
    domain = {
        "name": "OBv3 Escrow",
        "version": "1",
        "chainId": 4162,
        "verifyingContract": "0x890482680C3a0116aBB003B17e7D694D13a6c1eB",
    }
    order = build_eip712_order(
        market_hash="0x" + "ab" * 32,
        base_token="0x6629Ce1Cf35Cc1329ebB4F63202F3f197b3F050B",
        total_bet_size=10_000_000,
        percentage_odds=50 * 10**18,
        salt=123456789,
        expiry=1893456000,
        maker=acct.address,
        is_maker_betting_outcome_one=True,
    )
    assert list(order.keys()) == [f["name"] for f in ORDER_TYPES["Order"]]

    sig = sign_eip712_order(acct.key.hex(), domain, order)
    assert sig.startswith("0x") and len(sig) == 132

    recovered = Account.recover_message(
        encode_typed_data(
            domain_data={**domain, "verifyingContract": domain["verifyingContract"].lower()},
            message_types=ORDER_TYPES,
            message_data=order,
        ),
        signature=sig,
    )
    assert recovered.lower() == acct.address.lower()

    api_order = serialize_order_for_api(order)
    assert api_order["totalBetSize"] == "10000000"
    assert api_order["percentageOdds"] == str(50 * 10**18)
    assert api_order["isMakerBettingOutcomeOne"] is True
