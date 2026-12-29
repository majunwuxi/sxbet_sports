"""SX Bet PnL calculation for single bets and parlays (won / lost / push / void)."""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal, InvalidOperation, localcontext

_STEP = Decimal('0.0001')


def _decimal(value) -> Decimal | None:
    try:
        number = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        return None
    return number if number.is_finite() else None


def _money(value: Decimal) -> str:
    with localcontext() as ctx:
        ctx.prec = 60
        rounded = value.quantize(_STEP, rounding=ROUND_HALF_UP)
    text = format(rounded, 'f')
    return (text.rstrip('0').rstrip('.') if '.' in text else text) or '0'


def _pending(reason: str, currency: str = 'USDC') -> dict:
    return {
        'amount': None,
        'tone': 'pending',
        'label': '盈亏待确认',
        'basis': None,
        'estimated': False,
        'detail': reason,
        'cost': None,
        'payout': None,
        'currency': currency,
    }


def _not_applicable(reason: str, currency: str = 'USDC') -> dict:
    return {
        'amount': None,
        'tone': 'na',
        'label': '未成交不计',
        'basis': None,
        'estimated': False,
        'detail': reason,
        'cost': None,
        'payout': None,
        'currency': currency,
    }


def _result(
    *,
    pnl: Decimal,
    cost: Decimal,
    payout: Decimal,
    basis: str,
    estimated: bool,
    detail: str,
    currency: str,
    outcome: str | None = None,
) -> dict:
    tone = 'profit' if pnl > 0 else 'loss' if pnl < 0 else 'flat'
    if outcome in ('push', 'void'):
        word = '走盘退本' if outcome == 'push' else '无效退本'
        label = word
    else:
        word = '盈利' if pnl > 0 else '亏损' if pnl < 0 else '持平'
        prefix = '约' if estimated else ''
        label = f'{prefix}{word} {_money(abs(pnl))} {currency}' if tone != 'flat' else f'{prefix}盈亏持平'
    return {
        'amount': _money(abs(pnl)),
        'tone': tone,
        'label': label,
        'basis': basis,
        'estimated': estimated,
        'detail': detail,
        'cost': _money(cost),
        'payout': _money(payout),
        'currency': currency,
        'outcome': outcome,
    }


def single_pnl(
    *,
    state: str,
    stake_amount,
    filled_stake=None,
    implied_prob=None,
    settlement_outcome: str | None = None,
    fills=None,
    score_verified: bool = False,
    currency: str = 'USDC',
) -> dict:
    """Calculate SX Bet single order PnL.

    - won:  payout = stake / implied_prob, pnl = payout - stake
    - lost: payout = 0, pnl = -stake
    - push/void: payout = stake, pnl = 0
    """
    if state in ('rejected', 'cancelled', 'expired'):
        filled = _decimal(filled_stake)
        if not filled or filled <= 0:
            return _not_applicable(f'订单状态为 {state} 且无成交，不计盈亏', currency)

    confirmed_fills = [f for f in (fills or []) if str(f.get('status', '')).upper() in ('CONFIRMED', 'FILLED', 'LOCKED', 'SETTLED')]
    fill_stake = Decimal(0)
    fill_payout = Decimal(0)
    has_valid_fills = False
    if confirmed_fills:
        valid = True
        with localcontext() as ctx:
            ctx.prec = 60
            for item in confirmed_fills:
                s = _decimal(item.get('stake'))
                p = _decimal(item.get('implied_prob'))
                pay = _decimal(item.get('payout'))
                if s is None or s <= 0 or (pay is None and (p is None or p <= 0 or p >= 1)):
                    valid = False
                    break
                fill_stake += s
                fill_payout += pay if pay is not None else (s / p)
        has_valid_fills = valid and fill_stake > 0

    if not has_valid_fills and state in ("pending", "submitting", "unknown", "partially_filled"):
        return _pending("等待 SX 确认成交及资金锁定", currency)
    if has_valid_fills:
        cost = fill_stake
        gross_win_payout = fill_payout
        basis, estimated = 'confirmed_fills', False
    else:
        cost = _decimal(filled_stake) if _decimal(filled_stake) and _decimal(filled_stake) > 0 else _decimal(stake_amount)
        prob = _decimal(implied_prob)
        if cost is None or cost <= 0 or prob is None or prob <= 0 or prob >= 1:
            return _pending('缺少有效投注额或赔率，暂不标注盈亏', currency)
        with localcontext() as ctx:
            ctx.prec = 60
            gross_win_payout = cost / prob
        basis, estimated = 'order_estimate', True

    if settlement_outcome not in ('won', 'lost', 'push', 'void'):
        if not score_verified:
            return _pending('赛果尚未确认，等待结算', currency)
        return _pending('盘口赛果口径待核实', currency)

    with localcontext() as ctx:
        ctx.prec = 60
        if settlement_outcome == 'won':
            payout = gross_win_payout
            detail = f'投注 {_money(cost)} {currency} · 命中返还 {_money(payout)} {currency}'
        elif settlement_outcome == 'lost':
            payout = Decimal(0)
            detail = f'投注 {_money(cost)} {currency} · 未命中返还 0 {currency}'
        else:
            payout = cost
            label = '走盘' if settlement_outcome == 'push' else '无效盘'
            detail = f'投注 {_money(cost)} {currency} · {label}退还本金 {_money(payout)} {currency}'
        return _result(
            pnl=payout - cost,
            cost=cost,
            payout=payout,
            basis=basis,
            estimated=estimated,
            detail=detail,
            currency=currency,
            outcome=settlement_outcome,
        )


def parlay_pnl(
    *,
    state: str,
    stake_amount,
    quoted_decimal_odds=None,
    expected_payout=None,
    settlement_outcome: str | None = None,
    fill: dict | None = None,
    currency: str = 'USDC',
) -> dict:
    """Calculate SX Bet parlay PnL."""
    if state in ('rejected', 'failed', 'expired'):
        return _not_applicable(f'串关状态为 {state}，不计盈亏', currency)

    fill = fill or {}
    fill_stake = _decimal(fill.get('stake'))
    fill_payout = _decimal(fill.get('expected_payout'))
    if fill.get('state') == 'confirmed' and fill_stake and fill_stake > 0 and fill_payout and fill_payout > 0:
        cost = fill_stake
        gross_win_payout = fill_payout
        basis, estimated = 'parlay_fill', False
    else:
        cost = _decimal(stake_amount)
        gross_win_payout = _decimal(expected_payout)
        odds = _decimal(quoted_decimal_odds)
        if gross_win_payout is None and cost and odds and odds > 1:
            with localcontext() as ctx:
                ctx.prec = 60
                gross_win_payout = cost * odds
        if cost is None or cost <= 0 or gross_win_payout is None or gross_win_payout <= 0:
            return _pending('缺少有效串关本金或赔率，暂不标注盈亏', currency)
        basis, estimated = 'quote_estimate', True

    if settlement_outcome not in ('won', 'lost', 'push', 'void'):
        return _pending('串关赛果尚未全部确认，等待结算', currency)

    with localcontext() as ctx:
        ctx.prec = 60
        if settlement_outcome == 'won':
            payout = gross_win_payout
            detail = f'串关本金 {_money(cost)} {currency} · 全中返还 {_money(payout)} {currency}'
        elif settlement_outcome == 'lost':
            payout = Decimal(0)
            detail = f'串关本金 {_money(cost)} {currency} · 未全中返还 0 {currency}'
        else:
            payout = cost
            word = '走盘' if settlement_outcome == 'push' else '无效'
            detail = f'串关本金 {_money(cost)} {currency} · {word}退本 {_money(payout)} {currency}'
        return _result(
            pnl=payout - cost,
            cost=cost,
            payout=payout,
            basis=basis,
            estimated=estimated,
            detail=detail,
            currency=currency,
            outcome=settlement_outcome,
        )
