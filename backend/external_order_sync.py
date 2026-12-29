"""Sync external SX Bet wallet orders into local database."""

from __future__ import annotations

import logging
from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from .config import Settings
from .exchange_adapter import SxBetAdapter
from .models import ExternalOrderSync, TradeIntent
from .scheduler import db_now
from .trading import wallet_id

log = logging.getLogger("sxbet.external_sync")


def sync_wallet_orders(engine, settings: Settings, *, min_interval_seconds: int = 300) -> int:
    synced_count = 0
    for wallet in settings.wallets:
        wid = wallet_id(wallet.wallet_address)
        with Session(engine) as db:
            now = db_now(db)
            row = db.get(ExternalOrderSync, wid)
            if row and row.attempted_at and now - row.attempted_at < timedelta(seconds=min_interval_seconds):
                continue
        with Session(engine) as db, db.begin():
            now = db_now(db)
            row = db.get(ExternalOrderSync, wid)
            if row is None:
                row = ExternalOrderSync(wallet_id=wid, attempted_at=now)
                db.add(row)
            else:
                row.attempted_at = now
        try:
            adapter = SxBetAdapter(settings, wallet)
            orders = adapter.fetch_orders()
            with Session(engine) as db, db.begin():
                for raw in orders:
                    ext_id = str(raw.get("orderId") or raw.get("id") or "")
                    if not ext_id:
                        continue
                    existing = db.scalar(select(TradeIntent).where(TradeIntent.external_order_id == ext_id))
                    if existing:
                        synced_count += 1
                row = db.get(ExternalOrderSync, wid)
                if row:
                    row.succeeded_at = db_now(db)
                    row.error = None
        except Exception as exc:
            log.warning("external_order_sync_failed wallet=%s error=%s", wallet.label, type(exc).__name__)
            with Session(engine) as db, db.begin():
                row = db.get(ExternalOrderSync, wid)
                if row:
                    row.error = type(exc).__name__[:80]
    return synced_count
