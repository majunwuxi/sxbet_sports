"""SX Bet OBv3 exact odds math and EIP-712 typed order signing."""

from __future__ import annotations

import re
import secrets
from decimal import ROUND_DOWN, Decimal, InvalidOperation, localcontext
from typing import Any

from eth_account import Account
from eth_account.messages import encode_typed_data

ODDS_SCALE = Decimal(10) ** 20
LADDER_BASE_UNIT = Decimal(10) ** 15
DEFAULT_LADDER_STEP_SIZE = 125

ORDER_TYPES = {
    "Order": [
        {"name": "marketHash", "type": "bytes32"},
        {"name": "baseToken", "type": "address"},
        {"name": "totalBetSize", "type": "uint256"},
        {"name": "percentageOdds", "type": "uint256"},
        {"name": "salt", "type": "uint256"},
        {"name": "expiry", "type": "uint256"},
        {"name": "maker", "type": "address"},
        {"name": "isMakerBettingOutcomeOne", "type": "bool"},
    ]
}

_HASH_RE = re.compile(r"^0x[0-9a-fA-F]{64}$")
_ADDR_RE = re.compile(r"^0x[0-9a-fA-F]{40}$")


class SigningError(ValueError):
    """Raised when order parameters or EIP-712 signing inputs are invalid."""


def parse_decimal(value: Any, field: str) -> Decimal:
    if isinstance(value, bool) or value is None:
        raise SigningError(f"{field} 必须是有效的十进制数值")
    try:
        dec = value if isinstance(value, Decimal) else Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError) as exc:
        raise SigningError(f"{field} 格式无效") from exc
    if not dec.is_finite():
        raise SigningError(f"{field} 不是有限数值")
    return dec


def canonical_decimal(value: Decimal) -> str:
    text = format(value, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text or "0"


def percentage_odds_to_prob(percentage_odds: int | str | Decimal) -> Decimal:
    raw = parse_decimal(percentage_odds, "percentageOdds")
    if raw <= 0 or raw >= ODDS_SCALE:
        raise SigningError("percentageOdds 必须在 (0, 10^20) 之间")
    with localcontext() as ctx:
        ctx.prec = 60
        return raw / ODDS_SCALE


def prob_to_percentage_odds(prob: int | str | Decimal) -> int:
    p = parse_decimal(prob, "implied_prob")
    if p <= 0 or p >= 1:
        raise SigningError("隐含概率必须在 (0, 1) 之间")
    with localcontext() as ctx:
        ctx.prec = 60
        scaled = (p * ODDS_SCALE).to_integral_value(rounding=ROUND_DOWN)
    if scaled <= 0 or scaled >= int(ODDS_SCALE):
        raise SigningError("percentageOdds 超出有效范围")
    return int(scaled)


def prob_to_decimal_odds(prob: int | str | Decimal) -> Decimal:
    p = parse_decimal(prob, "implied_prob")
    if p <= 0 or p >= 1:
        raise SigningError("隐含概率必须在 (0, 1) 之间")
    with localcontext() as ctx:
        ctx.prec = 60
        return Decimal(1) / p


def decimal_odds_to_prob(decimal_odds: int | str | Decimal) -> Decimal:
    odds = parse_decimal(decimal_odds, "decimal_odds")
    if odds <= 1:
        raise SigningError("十进制赔率必须大于 1")
    with localcontext() as ctx:
        ctx.prec = 60
        return Decimal(1) / odds


def round_percentage_odds_to_ladder(raw_percentage_odds: int | str | Decimal, step_size: int = DEFAULT_LADDER_STEP_SIZE) -> int:
    """Round percentageOdds down to a valid multiple of step_size * 10^15."""
    if not isinstance(step_size, int) or step_size <= 0:
        raise SigningError("oddsLadderStepSize 无效")
    raw = parse_decimal(raw_percentage_odds, "percentageOdds")
    step = Decimal(step_size) * LADDER_BASE_UNIT
    with localcontext() as ctx:
        ctx.prec = 60
        rounded = (raw // step) * step
    result = int(rounded)
    if result <= 0 or result >= int(ODDS_SCALE):
        raise SigningError("阶梯取整后的 percentageOdds 超出有效范围")
    return result


def round_percentage_odds_to_ladder_up(
    raw_percentage_odds: int | str | Decimal, step_size: int = DEFAULT_LADDER_STEP_SIZE
) -> int:
    """Round percentageOdds up to a valid multiple of step_size * 10^15."""
    if not isinstance(step_size, int) or isinstance(step_size, bool) or step_size <= 0:
        raise SigningError("oddsLadderStepSize 无效")
    raw = parse_decimal(raw_percentage_odds, "percentageOdds")
    if raw <= 0 or raw >= ODDS_SCALE:
        raise SigningError("percentageOdds 必须在 (0, 10^20) 之间")
    step = Decimal(step_size) * LADDER_BASE_UNIT
    with localcontext() as ctx:
        ctx.prec = 60
        quotient, remainder = divmod(raw, step)
        rounded = (quotient + (1 if remainder else 0)) * step
    result = int(rounded)
    if result <= 0 or result >= int(ODDS_SCALE):
        raise SigningError("阶梯取整后的 percentageOdds 超出有效范围")
    return result


def is_valid_ladder_odds(percentage_odds: int, step_size: int = DEFAULT_LADDER_STEP_SIZE) -> bool:
    if not isinstance(step_size, int) or step_size <= 0:
        return False
    step = int(step_size) * int(LADDER_BASE_UNIT)
    return 0 < percentage_odds < int(ODDS_SCALE) and percentage_odds % step == 0


def expected_payout(stake: Decimal, implied_prob: Decimal) -> Decimal:
    """SX Bet gross payout on a winning bet (stake returned + profit = stake / implied_prob)."""
    s = parse_decimal(stake, "stake")
    p = parse_decimal(implied_prob, "implied_prob")
    if s <= 0 or p <= 0 or p >= 1:
        raise SigningError("投注额或隐含概率无效")
    with localcontext() as ctx:
        ctx.prec = 60
        return s / p


def stake_to_base_units(stake: Decimal, decimals: int = 6) -> int:
    s = parse_decimal(stake, "stake")
    if s <= 0 or decimals < 0 or decimals > 18:
        raise SigningError("投注额或代币精度无效")
    scale = Decimal(10) ** decimals
    with localcontext() as ctx:
        ctx.prec = 60
        units = s * scale
        if units != units.to_integral_value():
            raise SigningError(f"投注额最多支持 {decimals} 位小数")
    result = int(units)
    if result <= 0:
        raise SigningError("投注额必须大于 0")
    return result


def base_units_to_decimal(units: int | str, decimals: int = 6) -> Decimal:
    raw = parse_decimal(units, "amount")
    if raw < 0:
        raise SigningError("金额不能为负数")
    with localcontext() as ctx:
        ctx.prec = 60
        return raw.scaleb(-decimals)


def generate_salt() -> int:
    return int.from_bytes(secrets.token_bytes(32), "big")


def build_eip712_order(
    *,
    market_hash: str,
    base_token: str,
    total_bet_size: int,
    percentage_odds: int,
    salt: int,
    expiry: int,
    maker: str,
    is_maker_betting_outcome_one: bool,
) -> dict[str, Any]:
    """Construct the strict 8-field SX Bet OBv3 EIP-712 Order struct."""
    if not _HASH_RE.fullmatch(market_hash or ""):
        raise SigningError("marketHash 格式无效")
    if not _ADDR_RE.fullmatch(base_token or ""):
        raise SigningError("baseToken 地址无效")
    if not _ADDR_RE.fullmatch(maker or ""):
        raise SigningError("maker 地址无效")
    if int(total_bet_size) <= 0:
        raise SigningError("totalBetSize 必须大于 0")
    if not (0 < int(percentage_odds) < int(ODDS_SCALE)):
        raise SigningError("percentageOdds 必须在 (0, 10^20) 之间")
    if int(expiry) <= 0:
        raise SigningError("expiry 必须为正整数 Unix 秒时间戳")
    return {
        "marketHash": market_hash.lower(),
        "baseToken": base_token.lower(),
        "totalBetSize": int(total_bet_size),
        "percentageOdds": int(percentage_odds),
        "salt": int(salt),
        "expiry": int(expiry),
        "maker": maker.lower(),
        "isMakerBettingOutcomeOne": bool(is_maker_betting_outcome_one),
    }


def serialize_order_for_api(order: dict[str, Any]) -> dict[str, Any]:
    """Serialize a 32-byte hex salt and decimal amount strings for JSON submission to POST /orders-v3."""
    return {
        "marketHash": order["marketHash"],
        "baseToken": order["baseToken"],
        "totalBetSize": str(order["totalBetSize"]),
        "percentageOdds": str(order["percentageOdds"]),
        "salt": format(order["salt"], "#066x"),
        "expiry": int(order["expiry"]),
        "maker": order["maker"],
        "isMakerBettingOutcomeOne": bool(order["isMakerBettingOutcomeOne"]),
    }


def sign_eip712_order(private_key: str, domain: dict[str, Any], order: dict[str, Any]) -> str:
    """Sign an OBv3 Order struct using eth_account EIP-712 typed data signing."""
    required = ("name", "version", "chainId", "verifyingContract")
    for key in required:
        if key not in domain or domain[key] in (None, ""):
            raise SigningError(f"EIP-712 domain 缺少 {key}")
    typed_domain = {
        "name": str(domain["name"]),
        "version": str(domain["version"]),
        "chainId": int(domain["chainId"]),
        "verifyingContract": str(domain["verifyingContract"]).lower(),
    }
    encoded = encode_typed_data(
        domain_data=typed_domain,
        message_types=ORDER_TYPES,
        message_data=order,
    )
    signed = Account.sign_message(encoded, private_key=private_key)
    sig_hex = signed.signature.hex()
    return sig_hex if sig_hex.startswith("0x") else "0x" + sig_hex
