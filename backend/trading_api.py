"""SX Bet single-order, wallet summary, and trade limit API routes."""

from __future__ import annotations

import uuid
from decimal import Decimal, localcontext
from typing import Literal

from fastapi import APIRouter, Request
from pydantic import BaseModel, Field
from sqlalchemy import desc, func, select, text
from sqlalchemy.orm import Session

from . import auth
from .email_notifications import notify_single_order_async
from .exchange_adapter import SxBetAdapter, TradingError
from .models import ParlayRequest, TradeIntent, TradeLimitSettingsRow
from .risk_limits import configured_limits
from .sxbet_signing import canonical_decimal
from .trading import as_data, cancel_intent, execute, prefetch_intents, prepare, wallet_id

router = APIRouter(prefix="/api/v1")


def ok(request: Request, data):
    return {"data": data, "request_id": request.state.request_id}


class SingleOrderBody(BaseModel):
    wallet_id: uuid.UUID
    market_link_id: uuid.UUID
    outcome_id: uuid.UUID
    order_mode: Literal["maker", "taker"] = "taker"
    time_in_force: Literal["GTC", "IOC", "FOK"] = "IOC"
    stake_amount: str = Field(min_length=1, max_length=40)
    percentage_odds: str | None = Field(default=None, max_length=30)
    decimal_odds: str | None = Field(default=None, max_length=20)
    implied_prob: str | None = Field(default=None, max_length=20)
    expiry_seconds: int = Field(default=3600, ge=60, le=7 * 86400)
    preview_token: str | None = Field(default=None, max_length=1024)


class TradeLimitSettingsBody(BaseModel):
    order_limit_percent: str | None = None
    order_limit_floor_usd: str = "1"
    max_morning_usd: str | None = None
    max_afternoon_usd: str | None = None
    max_daily_usd: str | None = None


@router.post("/single-orders/preview")
def preview_single_order(request: Request, body: SingleOrderBody):
    try:
        data = prepare(request.app.state.engine, request.app.state.settings, body)
    except TradingError as exc:
        return auth.error(request, 400, exc.code, exc.message, exc.retry_after)
    return ok(request, data)


@router.post("/single-orders", status_code=201)
def submit_single_order(request: Request, body: SingleOrderBody):
    raw_key = request.headers.get("Idempotency-Key", "")
    try:
        request_id = uuid.UUID(raw_key)
    except (ValueError, TypeError):
        return auth.error(request, 422, "VALIDATION_ERROR", "必须提供有效的 Idempotency-Key UUID")
    try:
        intent_id, created = execute(request.app.state.engine, request.app.state.settings, body, request_id)
    except TradingError as exc:
        status = 409 if exc.code in ("idempotency_conflict", "duplicate_unresolved") else 400
        return auth.error(request, status, exc.code, exc.message, exc.retry_after)

    with Session(request.app.state.engine) as db:
        intent = db.get(TradeIntent, intent_id)
        payload = as_data(intent, db)

    if created and payload.get("state") in ("pending", "partially_filled", "filled"):
        notify_single_order_async(request.app.state.engine, request.app.state.settings, payload)
    return ok(request, {"intent": payload, "created": created})


@router.post("/single-orders/{intent_id}/cancel")
def cancel_single_order(request: Request, intent_id: uuid.UUID):
    try:
        res = cancel_intent(request.app.state.engine, request.app.state.settings, intent_id)
    except TradingError as exc:
        status = 404 if exc.code == "not_found" else 400
        return auth.error(request, status, exc.code, exc.message, exc.retry_after)
    return ok(request, res)


@router.get("/trade-intents")
def list_trade_intents(
    request: Request,
    state: str | None = None,
    wallet: uuid.UUID | None = None,
    limit: int = 50,
):
    limit = min(max(limit, 1), 200)
    with Session(request.app.state.engine) as db:
        query = select(TradeIntent).order_by(desc(TradeIntent.created_at), desc(TradeIntent.id)).limit(limit)
        if state:
            query = query.where(TradeIntent.state == state)
        if wallet:
            query = query.where(TradeIntent.wallet_id == wallet)
        rows = list(db.scalars(query))
        prefetched = prefetch_intents(db, rows)
        items = [as_data(row, db, related=prefetched.get(row.id)) for row in rows]
    return ok(request, {"items": items, "total": len(items)})


@router.get("/trade-intents/{intent_id}")
def get_trade_intent(request: Request, intent_id: uuid.UUID):
    with Session(request.app.state.engine) as db:
        intent = db.get(TradeIntent, intent_id)
        if not intent:
            return auth.error(request, 404, "not_found", "订单不存在")
        return ok(request, as_data(intent, db))


@router.get("/wallet-summary")
def wallet_summary(request: Request):
    settings = request.app.state.settings
    total_balance = Decimal(0)
    balance_known = True
    wallets_out = []
    for w in settings.wallets:
        wid = wallet_id(w.wallet_address)
        bal_dec = None
        try:
            adapter = SxBetAdapter(settings, w)
            health = adapter.check_wallet_health()
            if health.get("balance") is not None:
                bal_dec = Decimal(str(health["balance"]))
                total_balance += bal_dec
            else:
                balance_known = False
        except Exception:
            balance_known = False
        wallets_out.append(
            {
                "id": str(wid),
                "label": w.label,
                "wallet_address": w.wallet_address,
                "balance": canonical_decimal(bal_dec) if bal_dec is not None else None,
            }
        )

    with Session(request.app.state.engine) as db:
        single_open = db.scalar(
            select(func.coalesce(func.sum(TradeIntent.stake_amount), 0)).where(
                TradeIntent.state.in_(("submitting", "pending", "partially_filled", "filled")),
                TradeIntent.settlement_outcome.is_(None),
            )
        )
        parlay_open = db.scalar(
            select(func.coalesce(func.sum(ParlayRequest.stake_amount), 0)).where(
                ParlayRequest.state.in_(("executing", "confirmed")),
                ParlayRequest.settlement_outcome.is_(None),
            )
        )
    with localcontext() as ctx:
        ctx.prec = 60
        open_stake = Decimal(str(single_open or 0)) + Decimal(str(parlay_open or 0))
        total_equity = total_balance + open_stake if balance_known else None
    return ok(
        request,
        {
            "currency": "USDC",
            "balance": canonical_decimal(total_balance) if balance_known else None,
            "open_stake": canonical_decimal(open_stake),
            "total_equity": canonical_decimal(total_equity) if total_equity is not None else None,
            "wallets": wallets_out,
        },
    )


@router.get("/system/trade-limits")
def get_trade_limits(request: Request):
    settings = request.app.state.settings
    with Session(request.app.state.engine) as db:
        row = configured_limits(db, settings)
        return ok(
            request,
            {
                "currency": "USDC",
                "order_limit_percent": canonical_decimal(row.order_limit_percent)
                if row.order_limit_percent is not None
                else None,
                "order_limit_floor_usd": canonical_decimal(row.order_limit_floor_usd),
                "max_morning_usd": canonical_decimal(row.max_morning_usd)
                if getattr(row, "max_morning_usd", None) is not None
                else None,
                "max_afternoon_usd": canonical_decimal(row.max_afternoon_usd)
                if getattr(row, "max_afternoon_usd", None) is not None
                else None,
                "max_daily_usd": canonical_decimal(row.max_daily_usd) if row.max_daily_usd is not None else None,
            },
        )


@router.put("/system/trade-limits")
def update_trade_limits(request: Request, body: TradeLimitSettingsBody):
    def _opt(val: str | None) -> Decimal | None:
        if val is None or not val.strip():
            return None
        d = Decimal(val.strip())
        if not d.is_finite() or d <= 0:
            raise ValueError("must be positive")
        return d

    try:
        pct = _opt(body.order_limit_percent)
        if pct is not None and pct > 100:
            raise ValueError("percent must be <= 100")
        floor = Decimal(body.order_limit_floor_usd.strip())
        if not floor.is_finite() or floor < 0:
            raise ValueError("floor must be >= 0")
        morning = _opt(body.max_morning_usd)
        afternoon = _opt(body.max_afternoon_usd)
        daily = _opt(body.max_daily_usd)
    except Exception:
        return auth.error(request, 422, "VALIDATION_ERROR", "限额参数格式无效")

    with Session(request.app.state.engine) as db, db.begin():
        db.execute(text("SELECT pg_advisory_xact_lock(hashtextextended('sxbet:trade-limit-settings', 0))"))
        row = db.get(TradeLimitSettingsRow, 1)
        if row is None:
            row = TradeLimitSettingsRow(
                id=1,
                order_limit_percent=pct,
                order_limit_floor_usd=floor,
                max_morning_usd=morning,
                max_afternoon_usd=afternoon,
                max_daily_usd=daily,
            )
            db.add(row)
        else:
            row.order_limit_percent = pct
            row.order_limit_floor_usd = floor
            row.max_morning_usd = morning
            row.max_afternoon_usd = afternoon
            row.max_daily_usd = daily
    return get_trade_limits(request)
