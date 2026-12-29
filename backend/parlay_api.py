"""SX Bet Parlay RFQ API endpoints."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Request
from pydantic import BaseModel, Field
from sqlalchemy import desc, select
from sqlalchemy.orm import Session

from . import auth
from .email_notifications import notify_parlay_order_async
from .exchange_adapter import TradingError
from .models import ParlayRequest
from .parlay_service import (
    bind_and_quote_parlay,
    create_parlay_draft,
    execute_parlay,
    parlay_data,
    request_parlay_quote,
)

router = APIRouter(prefix="/api/v1")


def ok(request: Request, data):
    return {"data": data, "request_id": request.state.request_id}


class ParlayLegInput(BaseModel):
    market_link_id: uuid.UUID
    outcome_id: uuid.UUID
    reference_decimal_odds: str | None = None


class CreateParlayBody(BaseModel):
    wallet_id: uuid.UUID
    stake_amount: str = Field(min_length=1, max_length=40)
    legs: list[ParlayLegInput] = Field(min_length=2, max_length=10)
    parlay_market_hash: str | None = Field(default=None, pattern=r"^0x[0-9a-fA-F]{64}$")


class ExecuteParlayBody(BaseModel):
    parlay_market_hash: str = Field(pattern=r"^0x[0-9a-fA-F]{64}$")
    percentage_odds: str = Field(pattern=r"^[0-9]{1,20}$")


class BindParlayQuoteBody(BaseModel):
    remaining_seconds: int = Field(default=60, ge=1, le=60, strict=True)
    parlay_market_hash: str = Field(pattern=r"^0x[0-9a-fA-F]{64}$")


@router.get("/parlays")
def list_parlays(request: Request, state: str | None = None, limit: int = 50):
    limit = min(max(limit, 1), 200)
    with Session(request.app.state.engine) as db:
        query = select(ParlayRequest).order_by(desc(ParlayRequest.created_at), desc(ParlayRequest.id)).limit(limit)
        if state:
            query = query.where(ParlayRequest.state == state)
        rows = list(db.scalars(query))
        items = [parlay_data(db, row) for row in rows]
    return ok(
        request,
        {
            "items": items,
            "total": len(items),
            "execution_enabled": bool(request.app.state.settings.parlay_execution_enabled),
        },
    )


@router.get("/parlays/{parlay_id}")
def get_parlay(request: Request, parlay_id: uuid.UUID):
    with Session(request.app.state.engine) as db:
        row = db.get(ParlayRequest, parlay_id)
        if not row:
            return auth.error(request, 404, "not_found", "串关记录不存在")
        return ok(request, parlay_data(db, row))


@router.post("/parlays", status_code=201)
def create_parlay(request: Request, body: CreateParlayBody):
    raw_key = request.headers.get("Idempotency-Key", "")
    try:
        request_id = uuid.UUID(raw_key)
    except (ValueError, TypeError):
        return auth.error(request, 422, "VALIDATION_ERROR", "必须提供有效的 Idempotency-Key UUID")
    try:
        parlay_id, created = create_parlay_draft(request.app.state.engine, request.app.state.settings, body, request_id)
    except TradingError as exc:
        return auth.error(request, 400, exc.code, exc.message, exc.retry_after)
    with Session(request.app.state.engine) as db:
        row = db.get(ParlayRequest, parlay_id)
        data = parlay_data(db, row)
    return ok(request, {"parlay": data, "created": created})


@router.post("/parlays/{parlay_id}/rfq")
def request_quote(request: Request, parlay_id: uuid.UUID):
    try:
        return ok(request, request_parlay_quote(request.app.state.engine, request.app.state.settings, parlay_id))
    except TradingError as exc:
        return auth.error(request, 404 if exc.code == "not_found" else 400, exc.code, exc.message, exc.retry_after)


@router.post("/parlays/{parlay_id}/quote")
def quote_parlay(request: Request, parlay_id: uuid.UUID, body: BindParlayQuoteBody):
    try:
        data = bind_and_quote_parlay(
            request.app.state.engine,
            request.app.state.settings,
            parlay_id,
            body.parlay_market_hash,
            remaining_seconds=body.remaining_seconds,
        )
    except TradingError as exc:
        status = 404 if exc.code == "not_found" else 400
        return auth.error(request, status, exc.code, exc.message, exc.retry_after)
    return ok(request, data)


@router.post("/parlays/{parlay_id}/execute")
def execute_parlay_route(request: Request, parlay_id: uuid.UUID, body: ExecuteParlayBody):
    try:
        data = execute_parlay(
            request.app.state.engine, request.app.state.settings, parlay_id,
            expected_hash=body.parlay_market_hash.lower(), expected_pct=int(body.percentage_odds),
        )
    except TradingError as exc:
        status = 404 if exc.code == "not_found" else 400
        return auth.error(request, status, exc.code, exc.message, exc.retry_after)
    if data.get("state") in ("confirmed", "executing"):
        notify_parlay_order_async(request.app.state.engine, request.app.state.settings, data)
    return ok(request, data)
