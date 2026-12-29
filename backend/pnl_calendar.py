"""每日盈亏日历（SX Bet）：按北京时间 12:00 起算归日，聚合单场与串关投入、返还与盈亏。"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation, localcontext

from sqlalchemy import select
from sqlalchemy.orm import Session

from .models import ParlayRequest, TradeFill, TradeIntent
from .parlay_service import parlay_data
from .trading import as_data, prefetch_intents

TZ8 = timezone(timedelta(hours=8))
CALENDAR_SHIFT = timedelta(hours=12)
STEP = Decimal("0.0001")
SETTLED_TONES = ("profit", "loss", "flat")
SPORT_NAMES = {"football": "足球", "nba": "篮球", "mixed": "跨运动串关", "unknown": "未关联赛事"}


class CalendarError(ValueError):
    """月份或时间范围参数无效。"""


def _dec(value) -> Decimal | None:
    try:
        number = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        return None
    return number if number.is_finite() else None


def _money(value: Decimal) -> str:
    with localcontext() as ctx:
        ctx.prec = 60
        rounded = value.quantize(STEP, rounding=ROUND_HALF_UP)
    text = format(rounded, "f")
    return (text.rstrip("0").rstrip(".") if "." in text else text) or "0"


def calendar_day(created_at: datetime) -> date:
    return (created_at.astimezone(TZ8) - CALENDAR_SHIFT).date()


def day_bounds(day: date) -> tuple[datetime, datetime]:
    start = datetime.combine(day, time(12, 0), tzinfo=TZ8)
    return start, start + timedelta(days=1)


def month_bounds(month: str) -> tuple[date, date, datetime, datetime]:
    try:
        year, mon = (int(part) for part in month.split("-"))
        first = date(year, mon, 1)
    except (AttributeError, TypeError, ValueError):
        raise CalendarError("月份格式应为 YYYY-MM") from None
    following = date(year + 1, 1, 1) if mon == 12 else date(year, mon + 1, 1)
    return first, following, datetime.combine(first, time(12, 0), tzinfo=TZ8), datetime.combine(following, time(12, 0), tzinfo=TZ8)


def _aggregate_items(items: list[dict]) -> dict:
    stake = Decimal(0)
    payout = Decimal(0)
    pnl = Decimal(0)
    settled_count = 0
    pending_count = 0
    win_count = 0
    loss_count = 0
    push_count = 0
    for item in items:
        p = item.get("pnl") or {}
        tone = p.get("tone")
        cost = _dec(p.get("cost")) or _dec(item.get("stake_amount")) or Decimal(0)
        stake += cost
        if tone in SETTLED_TONES:
            settled_count += 1
            pay = _dec(p.get("payout")) or Decimal(0)
            payout += pay
            pnl += pay - cost
            if tone == "profit":
                win_count += 1
            elif tone == "loss":
                loss_count += 1
            else:
                push_count += 1
        elif tone == "pending":
            pending_count += 1
    return {
        "currency": "USDC",
        "total_count": len(items),
        "settled_count": settled_count,
        "pending_count": pending_count,
        "win_count": win_count,
        "loss_count": loss_count,
        "push_count": push_count,
        "stake": _money(stake),
        "payout": _money(payout),
        "pnl": _money(pnl),
        "tone": "profit" if pnl > 0 else "loss" if pnl < 0 else "flat",
    }


def build_month_calendar(db: Session, month: str) -> dict:
    first, following, start_dt, end_dt = month_bounds(month)
    singles = list(
        db.scalars(
            select(TradeIntent).where(
                TradeIntent.created_at >= start_dt,
                TradeIntent.created_at < end_dt,
                TradeIntent.state.notin_(("rejected",)),
            )
        )
    )
    parlays = list(
        db.scalars(
            select(ParlayRequest).where(
                ParlayRequest.created_at >= start_dt,
                ParlayRequest.created_at < end_dt,
                ParlayRequest.state.notin_(("rejected", "failed", "expired")),
            )
        )
    )
    pref = prefetch_intents(db, singles)
    by_day: dict[date, list[dict]] = {}
    for row in singles:
        fills = [
            {"stake": f.stake, "implied_prob": f.implied_prob, "payout": f.payout, "status": f.status}
            for f in db.scalars(select(TradeFill).where(TradeFill.intent_id == row.id))
        ]
        d = as_data(row, db, fills=fills, related=pref.get(row.id))
        d["kind"] = "single"
        by_day.setdefault(calendar_day(row.created_at), []).append(d)
    for row in parlays:
        d = parlay_data(db, row)
        d["kind"] = "parlay"
        sports = {lg.get("sport") for lg in d.get("legs") or [] if lg.get("sport")}
        d["sport"] = next(iter(sports)) if len(sports) == 1 else ("mixed" if sports else "unknown")
        by_day.setdefault(calendar_day(row.created_at), []).append(d)

    days_out = []
    cur = first
    all_items: list[dict] = []
    while cur < following:
        items = by_day.get(cur, [])
        all_items.extend(items)
        summary = _aggregate_items(items)
        days_out.append({"day": cur.isoformat(), **summary})
        cur += timedelta(days=1)

    return {
        "month": month,
        "currency": "USDC",
        "window_rule": "北京时间 12:00 至次日 11:59",
        "summary": _aggregate_items(all_items),
        "days": days_out,
    }


def build_day_detail(db: Session, day_str: str) -> dict:
    try:
        target = date.fromisoformat(day_str)
    except ValueError as exc:
        raise CalendarError("日期格式应为 YYYY-MM-DD") from exc
    start_dt, end_dt = day_bounds(target)
    singles = list(
        db.scalars(
            select(TradeIntent).where(
                TradeIntent.created_at >= start_dt,
                TradeIntent.created_at < end_dt,
                TradeIntent.state.notin_(("rejected",)),
            )
        )
    )
    parlays = list(
        db.scalars(
            select(ParlayRequest).where(
                ParlayRequest.created_at >= start_dt,
                ParlayRequest.created_at < end_dt,
                ParlayRequest.state.notin_(("rejected", "failed", "expired")),
            )
        )
    )
    pref = prefetch_intents(db, singles)
    items = []
    for row in singles:
        d = as_data(row, db, related=pref.get(row.id))
        d["kind"] = "single"
        items.append(d)
    for row in parlays:
        d = parlay_data(db, row)
        d["kind"] = "parlay"
        sports = {lg.get("sport") for lg in d.get("legs") or [] if lg.get("sport")}
        d["sport"] = next(iter(sports)) if len(sports) == 1 else ("mixed" if sports else "unknown")
        items.append(d)
    items.sort(key=lambda x: x.get("created_at") or "", reverse=True)
    return {
        "day": target.isoformat(),
        "currency": "USDC",
        "summary": _aggregate_items(items),
        "items": items,
    }
