"""History, daily PnL calendar, and safe CSV/XLSX export routes for SX Bet."""

from __future__ import annotations

import csv
import io
from datetime import date, datetime, timedelta, timezone

from fastapi import APIRouter, Request
from fastapi.responses import Response, StreamingResponse
from openpyxl import Workbook
from sqlalchemy import desc, select
from sqlalchemy.orm import Session

from . import auth
from .models import ParlayRequest, TradeIntent
from .parlay_service import parlay_data
from .pnl_calendar import CalendarError, build_day_detail, build_month_calendar
from .trading import as_data, prefetch_intents

router = APIRouter(prefix="/api/v1")
TZ8 = timezone(timedelta(hours=8))


def ok(request: Request, data):
    return {"data": data, "request_id": request.state.request_id}


def _safe_cell(value) -> str:
    text = "" if value is None else str(value)
    if text and text[0] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + text
    return text


def _query_history(
    db: Session,
    *,
    sport: str | None = None,
    day: str | None = None,
    state: str | None = None,
    limit: int = 200,
) -> list[dict]:
    q_single = select(TradeIntent).order_by(desc(TradeIntent.created_at), desc(TradeIntent.id)).limit(limit)
    q_parlay = select(ParlayRequest).order_by(desc(ParlayRequest.created_at), desc(ParlayRequest.id)).limit(limit)
    if state:
        q_single = q_single.where(TradeIntent.state == state)
        q_parlay = q_parlay.where(ParlayRequest.state == state)
    if day:
        try:
            d = date.fromisoformat(day)
        except ValueError:
            d = None
        if d:
            start_dt = datetime(d.year, d.month, d.day, 12, 0, tzinfo=TZ8)
            end_dt = start_dt + timedelta(days=1)
            q_single = q_single.where(TradeIntent.created_at >= start_dt, TradeIntent.created_at < end_dt)
            q_parlay = q_parlay.where(ParlayRequest.created_at >= start_dt, ParlayRequest.created_at < end_dt)

    singles = list(db.scalars(q_single))
    parlays = list(db.scalars(q_parlay))
    pref = prefetch_intents(db, singles)
    items = []
    for row in singles:
        d = as_data(row, db, related=pref.get(row.id))
        d["kind"] = "single"
        if sport and d.get("sport") != sport:
            continue
        items.append(d)
    for row in parlays:
        d = parlay_data(db, row)
        d["kind"] = "parlay"
        sports = {lg.get("sport") for lg in d.get("legs") or [] if lg.get("sport")}
        d["sport"] = next(iter(sports)) if len(sports) == 1 else ("mixed" if sports else "unknown")
        if sport and d.get("sport") != sport:
            continue
        items.append(d)
    items.sort(key=lambda x: x.get("created_at") or "", reverse=True)
    return items[:limit]


@router.get("/pnl-calendar")
def get_pnl_calendar(request: Request, month: str | None = None):
    target_month = month or datetime.now(TZ8).strftime("%Y-%m")
    try:
        with Session(request.app.state.engine) as db:
            return ok(request, build_month_calendar(db, target_month))
    except CalendarError as exc:
        return auth.error(request, 422, "VALIDATION_ERROR", str(exc))


@router.get("/pnl-calendar/{day}")
def get_pnl_calendar_day(request: Request, day: str):
    try:
        with Session(request.app.state.engine) as db:
            return ok(request, build_day_detail(db, day))
    except CalendarError as exc:
        return auth.error(request, 422, "VALIDATION_ERROR", str(exc))


@router.get("/history")
def list_history(
    request: Request,
    sport: str | None = None,
    day: str | None = None,
    state: str | None = None,
    limit: int = 100,
):
    limit = min(max(limit, 1), 500)
    with Session(request.app.state.engine) as db:
        items = _query_history(db, sport=sport, day=day, state=state, limit=limit)
    return ok(request, {"items": items, "total": len(items), "currency": "USDC"})


@router.get("/history/export")
def export_history(
    request: Request,
    format: str = "csv",
    sport: str | None = None,
    day: str | None = None,
    state: str | None = None,
):
    with Session(request.app.state.engine) as db:
        items = _query_history(db, sport=sport, day=day, state=state, limit=500)

    headers = ["类型", "时间", "项目", "状态", "本金(USDC)", "十进制赔率", "预计返还(USDC)", "结算结果", "盈亏标签", "订单编号"]
    rows = []
    for item in items:
        pnl = item.get("pnl") or {}
        if item["kind"] == "single":
            rows.append([
                "单场",
                item.get("created_at"),
                item.get("sport"),
                item.get("state"),
                item.get("stake_amount"),
                item.get("decimal_odds"),
                item.get("expected_payout"),
                item.get("settlement_outcome") or "",
                pnl.get("label") or "",
                item.get("external_order_id") or item.get("id"),
            ])
        else:
            rows.append([
                f"串关({item.get('leg_count', 0)}腿)",
                item.get("created_at"),
                item.get("sport"),
                item.get("state"),
                item.get("stake_amount"),
                item.get("quoted_decimal_odds") or item.get("reference_combined_odds") or "",
                item.get("expected_payout") or "",
                item.get("settlement_outcome") or "",
                pnl.get("label") or "",
                item.get("parlay_market_hash") or item.get("id"),
            ])

    if format == "xlsx":
        wb = Workbook()
        ws = wb.active
        ws.title = "SXBet History"
        ws.append(headers)
        for r in rows:
            ws.append([_safe_cell(c) for c in r])
        buf = io.BytesIO()
        wb.save(buf)
        buf.seek(0)
        return Response(
            content=buf.getvalue(),
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={"Content-Disposition": 'attachment; filename="sxbet-history.xlsx"'},
        )

    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(headers)
    for r in rows:
        writer.writerow([_safe_cell(c) for c in r])
    return StreamingResponse(
        iter([out.getvalue().encode("utf-8-sig")]),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="sxbet-history.csv"'},
    )
