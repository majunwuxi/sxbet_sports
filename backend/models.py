from __future__ import annotations

import uuid
from datetime import date, datetime, time
from decimal import Decimal

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    Time,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from .database import Base


class AdminUser(Base):
    __tablename__ = "admin_users"
    __table_args__ = (
        CheckConstraint("singleton", name="ck_admin_singleton_true"),
        UniqueConstraint("singleton", name="uq_admin_singleton"),
        UniqueConstraint("username", name="uq_admin_username"),
    )
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    singleton: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("true"))
    username: Mapped[str] = mapped_column(String(100), nullable=False)
    password_hash: Mapped[str] = mapped_column(Text, nullable=False)
    disabled: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class AdminSession(Base):
    __tablename__ = "admin_sessions"
    __table_args__ = (
        UniqueConstraint("token_hash", name="uq_session_token_hash"),
        Index("ix_admin_sessions_admin_expiry", "admin_id", "expires_at"),
    )
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    admin_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("admin_users.id", ondelete="RESTRICT"), nullable=False
    )
    token_hash: Mapped[str] = mapped_column(String(128), nullable=False)
    csrf_secret_hash: Mapped[str] = mapped_column(String(128), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class AuthRateLimit(Base):
    __tablename__ = "auth_rate_limits"
    __table_args__ = (
        CheckConstraint("attempt_count >= 0", name="ck_auth_attempt_count"),
        Index("ix_auth_rate_limits_updated_at", "updated_at"),
    )
    bucket_key: Mapped[str] = mapped_column(String(128), primary_key=True)
    window_start: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    attempt_count: Mapped[int] = mapped_column(Integer, nullable=False)
    blocked_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class AuditEvent(Base):
    __tablename__ = "audit_events"
    __table_args__ = (
        Index("ix_audit_events_created_at", text("created_at DESC")),
        Index("ix_audit_events_entity", "entity_type", "entity_id", text("created_at DESC")),
    )
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    actor_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("admin_users.id", ondelete="RESTRICT"), nullable=True
    )
    action: Mapped[str] = mapped_column(String(100), nullable=False)
    entity_type: Mapped[str | None] = mapped_column(String(80), nullable=True)
    entity_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    correlation_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    details: Mapped[dict] = mapped_column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class Team(Base):
    __tablename__ = "teams"
    __table_args__ = (
        CheckConstraint("sport IN ('football','nba')", name="ck_teams_sport"),
        CheckConstraint(
            "translation_status IN ('verified','missing') AND (translation_status != 'verified' OR (name_zh IS NOT NULL AND length(trim(name_zh)) > 0))",
            name="ck_teams_translation",
        ),
    )
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    sport: Mapped[str] = mapped_column(String(16), nullable=False)
    source_name: Mapped[str] = mapped_column(Text, nullable=False)
    name_zh: Mapped[str | None] = mapped_column(Text)
    translation_status: Mapped[str] = mapped_column(String(16), nullable=False, server_default="missing")
    logo_url: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class TeamSourceId(Base):
    __tablename__ = "team_source_ids"
    __table_args__ = (
        UniqueConstraint("provider", "external_id", name="uq_team_source"),
        Index("ix_team_source_team", "team_id"),
    )
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    team_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("teams.id", ondelete="RESTRICT"), nullable=False
    )
    provider: Mapped[str] = mapped_column(String(32), nullable=False)
    external_id: Mapped[str] = mapped_column(String(255), nullable=False)


class TeamAlias(Base):
    __tablename__ = "team_aliases"
    __table_args__ = (
        UniqueConstraint("team_id", "normalized_alias", "language", name="uq_team_alias"),
        Index("ix_team_alias_normalized", "normalized_alias"),
    )
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    team_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("teams.id", ondelete="RESTRICT"), nullable=False
    )
    alias: Mapped[str] = mapped_column(Text, nullable=False)
    normalized_alias: Mapped[str] = mapped_column(Text, nullable=False)
    language: Mapped[str] = mapped_column(String(16), nullable=False)
    verified: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))


class League(Base):
    __tablename__ = "leagues"
    __table_args__ = (
        UniqueConstraint("provider", "external_id", name="uq_league_source"),
        CheckConstraint("sport IN ('football','nba')", name="ck_leagues_sport"),
    )
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    provider: Mapped[str] = mapped_column(String(32), nullable=False)
    external_id: Mapped[str] = mapped_column(String(255), nullable=False)
    sport: Mapped[str] = mapped_column(String(16), nullable=False)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    name_zh: Mapped[str | None] = mapped_column(Text)
    logo_url: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class SyncSchedule(Base):
    __tablename__ = "sync_schedules"
    __table_args__ = (UniqueConstraint("provider", "sport", "utc_time", name="uq_sync_schedule"),)
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    provider: Mapped[str] = mapped_column(String(32), nullable=False)
    sport: Mapped[str] = mapped_column(String(16), nullable=False)
    utc_time: Mapped[time] = mapped_column(Time, nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("true"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class ScheduleRevision(Base):
    __tablename__ = "schedule_revisions"
    __table_args__ = (CheckConstraint("id = 1", name="ck_schedule_revision_singleton"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True, default=1)
    revision: Mapped[int] = mapped_column(Integer, nullable=False, server_default="1")


class SyncRun(Base):
    __tablename__ = "sync_runs"
    __table_args__ = (
        Index("ix_sync_runs_provider_started", "provider", text("started_at DESC")),
        Index(
            "uq_sync_schedule_occurrence",
            "schedule_id",
            "scheduled_for",
            unique=True,
            postgresql_where=text("schedule_id IS NOT NULL"),
        ),
    )
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    provider: Mapped[str] = mapped_column(String(32), nullable=False)
    sport: Mapped[str] = mapped_column(String(16), nullable=False)
    trigger_type: Mapped[str] = mapped_column(String(16), nullable=False)
    scheduled_for: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    schedule_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("sync_schedules.id", ondelete="RESTRICT")
    )
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    status: Mapped[str] = mapped_column(String(20), nullable=False)
    window_start: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    window_end: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    pages_fetched: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    items_received: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    items_upserted: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    error_code: Mapped[str | None] = mapped_column(String(80))
    error_summary: Mapped[str | None] = mapped_column(Text)


class Game(Base):
    __tablename__ = "games"
    __table_args__ = (
        UniqueConstraint("provider", "external_id", name="uq_game_source"),
        CheckConstraint("sport IN ('football','nba')", name="ck_games_sport"),
        CheckConstraint("home_team_id <> away_team_id", name="ck_games_distinct_teams"),
        CheckConstraint(
            "(home_score IS NULL OR home_score >= 0) AND (away_score IS NULL OR away_score >= 0)",
            name="ck_games_scores",
        ),
        Index("ix_games_sport_starts", "sport", "starts_at", "id"),
        Index("ix_games_status_starts", "status", "starts_at"),
    )
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    provider: Mapped[str] = mapped_column(String(32), nullable=False)
    external_id: Mapped[str] = mapped_column(String(255), nullable=False)
    sport: Mapped[str] = mapped_column(String(16), nullable=False)
    league_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("leagues.id", ondelete="RESTRICT")
    )
    home_team_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("teams.id", ondelete="RESTRICT"), nullable=False
    )
    away_team_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("teams.id", ondelete="RESTRICT"), nullable=False
    )
    starts_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    status: Mapped[str] = mapped_column(String(24), nullable=False)
    provider_status: Mapped[str | None] = mapped_column(String(100))
    market_available: Mapped[bool | None] = mapped_column(Boolean)
    home_score: Mapped[int | None] = mapped_column(Integer)
    away_score: Mapped[int | None] = mapped_column(Integer)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    source_updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_synced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class GameRevision(Base):
    __tablename__ = "game_revisions"
    __table_args__ = (Index("ix_game_revisions_game_observed", "game_id", text("observed_at DESC")),)
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    game_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("games.id", ondelete="RESTRICT"), nullable=False
    )
    observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    provider_status: Mapped[str | None] = mapped_column(String(100))
    old_starts_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    new_starts_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    old_status: Mapped[str | None] = mapped_column(String(24))
    new_status: Mapped[str | None] = mapped_column(String(24))
    home_score: Mapped[int | None] = mapped_column(Integer)
    away_score: Mapped[int | None] = mapped_column(Integer)
    source_run_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("sync_runs.id", ondelete="RESTRICT")
    )
    change_reason: Mapped[str] = mapped_column(String(80), nullable=False)


class WatchedGame(Base):
    __tablename__ = "watched_games"
    __table_args__ = (
        UniqueConstraint("game_id", name="uq_watched_game"),
        CheckConstraint("state IN ('active','completed','paused')", name="ck_watched_state"),
    )
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    game_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("games.id", ondelete="RESTRICT"), nullable=False
    )
    state: Mapped[str] = mapped_column(String(20), nullable=False)
    watched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    first_due_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    last_checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class SxEvent(Base):
    __tablename__ = "sx_events"
    __table_args__ = (
        UniqueConstraint("sport_x_event_id", name="uq_sx_event_source"),
        CheckConstraint("sport IN ('football','nba')", name="ck_sx_event_sport"),
        Index("ix_sx_events_sport_starts", "sport", "starts_at"),
    )
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    sport_x_event_id: Mapped[str] = mapped_column(String(255), nullable=False)
    sport: Mapped[str] = mapped_column(String(16), nullable=False)
    sport_id: Mapped[int] = mapped_column(Integer, nullable=False)
    league_id: Mapped[int | None] = mapped_column(Integer)
    league_label: Mapped[str | None] = mapped_column(Text)
    starts_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    home_name: Mapped[str] = mapped_column(Text, nullable=False)
    away_name: Mapped[str] = mapped_column(Text, nullable=False)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class SxMarket(Base):
    __tablename__ = "sx_markets"
    __table_args__ = (
        UniqueConstraint("market_hash", name="uq_sx_market_hash"),
        CheckConstraint("market_hash ~ '^0x[0-9a-f]{64}$'", name="ck_sx_market_hash"),
        CheckConstraint("base_token ~ '^0x[0-9a-f]{40}$'", name="ck_sx_market_base_token"),
        CheckConstraint(
            "market_category IN ('1x2','moneyline','spreads','totals','dnb','other')",
            name="ck_sx_market_category",
        ),
        Index("ix_sx_markets_event", "sx_event_id"),
        Index("ix_sx_markets_status", "status"),
    )
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    market_hash: Mapped[str] = mapped_column(String(66), nullable=False)
    sx_event_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("sx_events.id", ondelete="RESTRICT"), nullable=False
    )
    market_type: Mapped[int] = mapped_column(Integer, nullable=False)
    market_category: Mapped[str] = mapped_column(String(24), nullable=False)
    line: Mapped[Decimal | None] = mapped_column(Numeric(12, 4))
    outcome_one_name: Mapped[str] = mapped_column(Text, nullable=False)
    outcome_two_name: Mapped[str] = mapped_column(Text, nullable=False)
    question: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(String(24), nullable=False)
    live_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    base_token: Mapped[str] = mapped_column(String(42), nullable=False)
    fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    last_verified_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class SxOutcome(Base):
    __tablename__ = "sx_outcomes"
    __table_args__ = (
        UniqueConstraint("market_id", "outcome_index", name="uq_sx_outcome_index"),
        CheckConstraint("outcome_index IN (0, 1)", name="ck_sx_outcome_index"),
    )
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    market_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("sx_markets.id", ondelete="RESTRICT"), nullable=False
    )
    outcome_index: Mapped[int] = mapped_column(Integer, nullable=False)
    is_outcome_one: Mapped[bool] = mapped_column(Boolean, nullable=False)
    label: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class MarketLink(Base):
    __tablename__ = "market_links"
    __table_args__ = (
        UniqueConstraint("game_id", "market_id", name="uq_market_link_game_market"),
        CheckConstraint("state IN ('candidate','confirmed','rejected','stale')", name="ck_market_link_state"),
        Index("ix_market_links_market_state", "market_id", "state"),
        Index("ix_market_links_game_state", "game_id", "state"),
        Index("uq_market_confirmed_market", "market_id", unique=True, postgresql_where=text("state = 'confirmed'")),
    )
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    game_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("games.id", ondelete="RESTRICT"), nullable=False
    )
    market_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("sx_markets.id", ondelete="RESTRICT"), nullable=False
    )
    state: Mapped[str] = mapped_column(String(16), nullable=False)
    match_method: Mapped[str] = mapped_column(String(24), nullable=False)
    evidence: Mapped[dict] = mapped_column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    confirmed_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("admin_users.id", ondelete="RESTRICT")
    )
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class MarketRefresh(Base):
    __tablename__ = "market_refreshes"
    game_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("games.id", ondelete="RESTRICT"), primary_key=True
    )
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    error_code: Mapped[str | None] = mapped_column(String(80))


class FootballDisplaySettings(Base):
    __tablename__ = "football_display_settings"
    __table_args__ = (CheckConstraint("id = 1", name="ck_football_display_singleton"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    competition_ids: Mapped[list[str] | None] = mapped_column(JSONB(none_as_null=True))


class TradeLimitSettingsRow(Base):
    __tablename__ = "trade_limit_settings"
    __table_args__ = (CheckConstraint("id = 1", name="ck_trade_limit_settings_singleton"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    order_limit_percent: Mapped[Decimal | None] = mapped_column(Numeric)
    order_limit_floor_usd: Mapped[Decimal] = mapped_column(Numeric)
    max_daily_usd: Mapped[Decimal | None] = mapped_column(Numeric)
    max_morning_usd: Mapped[Decimal | None] = mapped_column(Numeric)
    max_afternoon_usd: Mapped[Decimal | None] = mapped_column(Numeric)


class EmailNotificationSettings(Base):
    __tablename__ = "email_notification_settings"
    __table_args__ = (
        CheckConstraint("id = 1", name="ck_email_notification_singleton"),
        CheckConstraint("smtp_security IN ('ssl','starttls','none')", name="ck_email_notification_security"),
    )
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    recipient_email: Mapped[str | None] = mapped_column(String(320))
    smtp_host: Mapped[str | None] = mapped_column(String(255))
    smtp_port: Mapped[int] = mapped_column(Integer, nullable=False, server_default="465")
    smtp_security: Mapped[str] = mapped_column(String(16), nullable=False, server_default="ssl")
    smtp_username: Mapped[str | None] = mapped_column(String(320))
    smtp_password_enc: Mapped[str | None] = mapped_column(Text)
    from_email: Mapped[str | None] = mapped_column(String(320))
    from_name: Mapped[str | None] = mapped_column(String(120))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class TradeBudgetReservation(Base):
    __tablename__ = "trade_budget_reservations"
    __table_args__ = (
        CheckConstraint("amount > 0", name="ck_trade_budget_positive"),
        CheckConstraint("period IN ('am','pm')", name="ck_trade_budget_period"),
        Index("ix_trade_budget_wallet_day_period", "wallet_id", "day", "period"),
    )
    order_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    wallet_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    day: Mapped[date] = mapped_column(Date, nullable=False)
    period: Mapped[str] = mapped_column(String(2), nullable=False, server_default="pm")
    amount: Mapped[Decimal] = mapped_column(Numeric, nullable=False)


class TradeIntent(Base):
    __tablename__ = "trade_intents"
    __table_args__ = (
        UniqueConstraint("wallet_id", "client_request_id", name="uq_trade_wallet_request"),
        UniqueConstraint("external_order_id", name="uq_trade_external_order"),
        Index(
            "uq_trade_unresolved_fingerprint",
            "wallet_id",
            "request_fingerprint",
            unique=True,
            postgresql_where=text("state IN ('submitting','pending','partially_filled','unknown')"),
        ),
        Index("ix_trade_intents_game_id", "game_id"),
        Index("ix_trade_created", "created_at", "id"),
        CheckConstraint(
            "state IN ('submitting','pending','partially_filled','filled','rejected','cancelled','expired','unknown')",
            name="ck_trade_state",
        ),
        CheckConstraint("order_mode IN ('maker','taker')", name="ck_trade_order_mode"),
        CheckConstraint("time_in_force IN ('GTC','IOC','FOK')", name="ck_trade_tif"),
        CheckConstraint("market_hash ~ '^0x[0-9a-f]{64}$'", name="ck_trade_market_hash"),
        CheckConstraint("base_token ~ '^0x[0-9a-f]{40}$'", name="ck_trade_base_token"),
        CheckConstraint(
            "percentage_odds > 0 AND percentage_odds < 100000000000000000000",
            name="ck_trade_percentage_odds",
        ),
        CheckConstraint(
            "implied_prob > 0 AND implied_prob < 1 AND decimal_odds > 1",
            name="ck_trade_odds_bounds",
        ),
        CheckConstraint(
            "stake_amount > 0 AND (filled_stake IS NULL OR (filled_stake >= 0 AND filled_stake <= stake_amount))",
            name="ck_trade_stakes",
        ),
        CheckConstraint(
            "settlement_outcome IS NULL OR settlement_outcome IN ('won','lost','push','void')",
            name="ck_trade_settlement_outcome",
        ),
    )
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    wallet_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    wallet_address: Mapped[str] = mapped_column(String(42), nullable=False)
    client_request_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    request_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    game_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("games.id", ondelete="RESTRICT"), nullable=True
    )
    market_link_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("market_links.id", ondelete="RESTRICT"), nullable=True
    )
    outcome_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("sx_outcomes.id", ondelete="RESTRICT"), nullable=True
    )
    market_hash: Mapped[str] = mapped_column(String(66), nullable=False)
    is_outcome_one: Mapped[bool] = mapped_column(Boolean, nullable=False)
    order_mode: Mapped[str] = mapped_column(String(12), nullable=False)
    time_in_force: Mapped[str] = mapped_column(String(8), nullable=False)
    base_token: Mapped[str] = mapped_column(String(42), nullable=False)
    base_token_symbol: Mapped[str] = mapped_column(String(16), nullable=False, server_default="USDC")
    base_token_decimals: Mapped[int] = mapped_column(Integer, nullable=False, server_default="6")
    percentage_odds: Mapped[Decimal] = mapped_column(Numeric(38, 0), nullable=False)
    implied_prob: Mapped[Decimal] = mapped_column(Numeric(18, 12), nullable=False)
    decimal_odds: Mapped[Decimal] = mapped_column(Numeric(18, 8), nullable=False)
    stake_amount: Mapped[Decimal] = mapped_column(Numeric(38, 18), nullable=False)
    filled_stake: Mapped[Decimal | None] = mapped_column(Numeric(38, 18))
    expected_payout: Mapped[Decimal] = mapped_column(Numeric(38, 18), nullable=False)
    salt: Mapped[str] = mapped_column(String(80), nullable=False)
    expiry: Mapped[int] = mapped_column(Integer, nullable=False)
    state: Mapped[str] = mapped_column(String(24), nullable=False)
    settlement_outcome: Mapped[str | None] = mapped_column(String(16))
    external_order_id: Mapped[str | None] = mapped_column(String(255))
    cancel_state: Mapped[str | None] = mapped_column(String(24))
    error_code: Mapped[str | None] = mapped_column(String(80))
    retry_after_seconds: Mapped[int | None] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class TradeSubmission(Base):
    __tablename__ = "trade_submissions"
    __table_args__ = (UniqueConstraint("intent_id", name="uq_trade_submission_intent"),)
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    intent_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("trade_intents.id", ondelete="RESTRICT"), nullable=False
    )
    state: Mapped[str] = mapped_column(String(24), nullable=False)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    error_code: Mapped[str | None] = mapped_column(String(80))


class TradeStateEvent(Base):
    __tablename__ = "trade_state_events"
    __table_args__ = (Index("ix_trade_state_intent", "intent_id", "created_at"),)
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    intent_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("trade_intents.id", ondelete="RESTRICT"), nullable=False
    )
    state: Mapped[str] = mapped_column(String(24), nullable=False)
    code: Mapped[str | None] = mapped_column(String(80))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class TradeFill(Base):
    __tablename__ = "trade_fills"
    __table_args__ = (
        UniqueConstraint("intent_id", "external_fill_id", name="uq_trade_fill_external"),
        CheckConstraint("stake > 0 AND implied_prob > 0 AND implied_prob < 1", name="ck_trade_fill_amounts"),
        CheckConstraint("role IN ('maker','taker')", name="ck_trade_fill_role"),
        Index("ix_trade_fills_intent_time", "intent_id", "matched_at"),
    )
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    intent_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("trade_intents.id", ondelete="RESTRICT"), nullable=False
    )
    external_fill_id: Mapped[str] = mapped_column(String(255), nullable=False)
    role: Mapped[str] = mapped_column(String(12), nullable=False)
    stake: Mapped[Decimal] = mapped_column(Numeric(38, 18), nullable=False)
    percentage_odds: Mapped[Decimal] = mapped_column(Numeric(38, 0), nullable=False)
    implied_prob: Mapped[Decimal] = mapped_column(Numeric(18, 12), nullable=False)
    payout: Mapped[Decimal] = mapped_column(Numeric(38, 18), nullable=False)
    status: Mapped[str] = mapped_column(String(40), nullable=False)
    tx_hash: Mapped[str | None] = mapped_column(String(255))
    matched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class ParlayRequest(Base):
    __tablename__ = "parlay_requests"
    __table_args__ = (
        UniqueConstraint("wallet_id", "client_request_id", name="uq_parlay_wallet_request"),
        UniqueConstraint("parlay_market_hash", name="uq_parlay_market_hash"),
        Index(
            "uq_parlay_unresolved",
            "wallet_id",
            "fingerprint",
            unique=True,
            postgresql_where=text("state IN ('requesting','quoted','accepting','executing','unknown')"),
        ),
        Index("ix_parlay_requests_created_id", "created_at", "id"),
        Index("ix_parlay_requests_state_created", "state", "created_at", "id"),
        CheckConstraint(
            "state IN ('requesting','quoted','accepting','executing','confirmed','expired','rejected','failed','unknown')",
            name="ck_parlay_state",
        ),
        CheckConstraint("base_token ~ '^0x[0-9a-f]{40}$'", name="ck_parlay_base_token"),
        CheckConstraint("stake_amount > 0", name="ck_parlay_stake"),
        CheckConstraint(
            "settlement_outcome IS NULL OR settlement_outcome IN ('won','lost','push','void')",
            name="ck_parlay_settlement_outcome",
        ),
    )
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    wallet_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    wallet_address: Mapped[str] = mapped_column(String(42), nullable=False)
    client_request_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    base_token: Mapped[str] = mapped_column(String(42), nullable=False)
    base_token_symbol: Mapped[str] = mapped_column(String(16), nullable=False, server_default="USDC")
    base_token_decimals: Mapped[int] = mapped_column(Integer, nullable=False, server_default="6")
    stake_amount: Mapped[Decimal] = mapped_column(Numeric(38, 18), nullable=False)
    state: Mapped[str] = mapped_column(String(24), nullable=False)
    parlay_market_hash: Mapped[str | None] = mapped_column(String(66))
    external_order_id: Mapped[str | None] = mapped_column(String(255))
    quoted_percentage_odds: Mapped[Decimal | None] = mapped_column(Numeric(38, 0))
    quoted_decimal_odds: Mapped[Decimal | None] = mapped_column(Numeric(18, 8))
    expected_payout: Mapped[Decimal | None] = mapped_column(Numeric(38, 18))
    quote_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    settlement_outcome: Mapped[str | None] = mapped_column(String(16))
    error_code: Mapped[str | None] = mapped_column(String(80))
    tx_hash: Mapped[str | None] = mapped_column(String(255))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class ParlayLeg(Base):
    __tablename__ = "parlay_legs"
    __table_args__ = (
        UniqueConstraint("parlay_id", "market_hash", name="uq_parlay_leg_market"),
        Index("ix_parlay_legs_game_id", "game_id"),
    )
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    parlay_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("parlay_requests.id", ondelete="RESTRICT"), nullable=False
    )
    game_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("games.id", ondelete="RESTRICT"), nullable=False
    )
    market_link_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("market_links.id", ondelete="RESTRICT"), nullable=False
    )
    outcome_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("sx_outcomes.id", ondelete="RESTRICT"), nullable=False
    )
    market_hash: Mapped[str] = mapped_column(String(66), nullable=False)
    is_outcome_one: Mapped[bool] = mapped_column(Boolean, nullable=False)
    reference_decimal_odds: Mapped[Decimal | None] = mapped_column(Numeric(18, 8))


class ParlayFill(Base):
    __tablename__ = "parlay_fills"
    __table_args__ = (
        UniqueConstraint("parlay_id", name="uq_parlay_fill_parlay"),
        CheckConstraint("state IN ('pending','confirmed','void')", name="ck_parlay_fill_state"),
        CheckConstraint("stake > 0 AND expected_payout > 0", name="ck_parlay_fill_amounts"),
    )
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    parlay_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("parlay_requests.id", ondelete="RESTRICT"), nullable=False
    )
    stake: Mapped[Decimal] = mapped_column(Numeric(38, 18), nullable=False)
    percentage_odds: Mapped[Decimal] = mapped_column(Numeric(38, 0), nullable=False)
    decimal_odds: Mapped[Decimal] = mapped_column(Numeric(18, 8), nullable=False)
    expected_payout: Mapped[Decimal] = mapped_column(Numeric(38, 18), nullable=False)
    state: Mapped[str] = mapped_column(String(16), nullable=False)
    tx_hash: Mapped[str | None] = mapped_column(String(255))
    observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ParlayEvent(Base):
    __tablename__ = "parlay_events"
    __table_args__ = (Index("ix_parlay_events_parlay_time", "parlay_id", "created_at"),)
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    parlay_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("parlay_requests.id", ondelete="RESTRICT"), nullable=False
    )
    state: Mapped[str] = mapped_column(String(24), nullable=False)
    code: Mapped[str | None] = mapped_column(String(80))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class Job(Base):
    __tablename__ = "jobs"
    __table_args__ = (
        UniqueConstraint("dedupe_key", name="uq_jobs_dedupe"),
        CheckConstraint(
            "kind IN ('sync','result_poll','trade_reconcile','parlay_reconcile','cleanup','ou45_snapshot')",
            name="ck_jobs_kind",
        ),
        CheckConstraint("status IN ('pending','leased','done','cancelled','failed')", name="ck_jobs_status"),
        CheckConstraint(
            "(status = 'leased' AND lease_owner IS NOT NULL AND lease_until IS NOT NULL AND lease_token IS NOT NULL) "
            "OR (status <> 'leased' AND lease_owner IS NULL AND lease_until IS NULL AND lease_token IS NULL)",
            name="ck_jobs_lease",
        ),
        CheckConstraint(
            "(kind = 'result_poll' AND watched_game_id IS NOT NULL AND sync_run_id IS NULL AND trade_intent_id IS NULL AND parlay_id IS NULL) OR "
            "(kind = 'sync' AND watched_game_id IS NULL AND sync_run_id IS NOT NULL AND trade_intent_id IS NULL AND parlay_id IS NULL) OR "
            "(kind = 'trade_reconcile' AND trade_intent_id IS NOT NULL AND watched_game_id IS NULL AND sync_run_id IS NULL AND parlay_id IS NULL) OR "
            "(kind = 'parlay_reconcile' AND parlay_id IS NOT NULL AND watched_game_id IS NULL AND sync_run_id IS NULL AND trade_intent_id IS NULL) OR "
            "(kind = 'cleanup' AND watched_game_id IS NULL AND sync_run_id IS NULL AND trade_intent_id IS NULL AND parlay_id IS NULL AND schedule_id IS NULL) OR "
            "(kind = 'ou45_snapshot' AND watched_game_id IS NULL AND sync_run_id IS NULL AND trade_intent_id IS NULL AND parlay_id IS NULL AND schedule_id IS NULL)",
            name="ck_jobs_target",
        ),
        Index("ix_jobs_pending_due", "due_at", "id", postgresql_where=text("status = 'pending'")),
        Index("ix_jobs_leased_until", "lease_until", "id", postgresql_where=text("status = 'leased'")),
        Index("ix_jobs_due_id", "due_at", "id"),
        Index("ix_jobs_watched", "watched_game_id"),
        Index(
            "uq_jobs_trade_intent", "trade_intent_id", unique=True, postgresql_where=text("trade_intent_id IS NOT NULL")
        ),
        Index("uq_jobs_parlay", "parlay_id", unique=True, postgresql_where=text("parlay_id IS NOT NULL")),
        Index("uq_jobs_sync_run", "sync_run_id", unique=True, postgresql_where=text("sync_run_id IS NOT NULL")),
    )
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    kind: Mapped[str] = mapped_column(String(24), nullable=False)
    dedupe_key: Mapped[str] = mapped_column(String(255), nullable=False)
    watched_game_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("watched_games.id", ondelete="RESTRICT")
    )
    schedule_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("sync_schedules.id", ondelete="RESTRICT")
    )
    sync_run_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("sync_runs.id", ondelete="RESTRICT")
    )
    trade_intent_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("trade_intents.id", ondelete="RESTRICT")
    )
    parlay_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("parlay_requests.id", ondelete="RESTRICT", name="fk_jobs_parlay")
    )
    due_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    lease_owner: Mapped[str | None] = mapped_column(String(128))
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    lease_token: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    attempt_count: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    failure_count: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    last_error_code: Mapped[str | None] = mapped_column(String(80))
    last_error_summary: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class JobRun(Base):
    __tablename__ = "job_runs"
    __table_args__ = (
        UniqueConstraint("job_id", "attempt_no", name="uq_job_attempt"),
        Index("ix_job_runs_job_started", "job_id", text("started_at DESC")),
    )
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    job_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("jobs.id", ondelete="RESTRICT"), nullable=False
    )
    attempt_no: Mapped[int] = mapped_column(Integer, nullable=False)
    lease_token: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    result: Mapped[str] = mapped_column(String(20), nullable=False)
    error_code: Mapped[str | None] = mapped_column(String(80))
    error_summary: Mapped[str | None] = mapped_column(Text)


class WorkerHeartbeat(Base):
    __tablename__ = "worker_heartbeats"
    worker_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    worker_version: Mapped[str | None] = mapped_column(String(80))
    state: Mapped[str] = mapped_column(String(16), nullable=False)


class ResultBindingRequest(Base):
    __tablename__ = "result_binding_requests"
    __table_args__ = (
        UniqueConstraint("game_id", name="uq_result_binding_game"),
        UniqueConstraint("provider", "fixture_id", name="uq_result_binding_fixture"),
        Index("ix_result_binding_state_next", "state", "next_attempt_at"),
        CheckConstraint(
            "provider IN ('api_football','espn_football','balldontlie')",
            name="ck_result_binding_provider",
        ),
        CheckConstraint("state IN ('pending','bound','needs_review')", name="ck_result_binding_state"),
    )
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    game_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("games.id", ondelete="RESTRICT"), nullable=False
    )
    provider: Mapped[str] = mapped_column(String(32), nullable=False)
    state: Mapped[str] = mapped_column(String(20), nullable=False, server_default="pending")
    candidates: Mapped[list] = mapped_column(JSONB, nullable=False, server_default=text("'[]'::jsonb"))
    fixture_id: Mapped[str | None] = mapped_column(String(255))
    last_error_code: Mapped[str | None] = mapped_column(String(80))
    next_attempt_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class FootballOu45Snapshot(Base):
    __tablename__ = "football_ou45_snapshots"
    __table_args__ = (
        UniqueConstraint("game_id", "snapshot_date", "slot_hour", name="uq_football_ou45_game_slot"),
        CheckConstraint("slot_hour IN (19, 20, 21)", name="ck_football_ou45_slot_hour"),
        CheckConstraint("status IN ('recorded','market_missing','source_error')", name="ck_football_ou45_status"),
        Index("ix_football_ou45_date_slot", "snapshot_date", "slot_hour", "captured_at"),
    )
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    game_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("games.id", ondelete="RESTRICT"), nullable=False
    )
    snapshot_date: Mapped[date] = mapped_column(Date, nullable=False)
    slot_hour: Mapped[int] = mapped_column(Integer, nullable=False)
    captured_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    line: Mapped[Decimal] = mapped_column(Numeric(6, 2), nullable=False, server_default="4.5")
    market_question: Mapped[str | None] = mapped_column(Text)
    over_odds: Mapped[Decimal | None] = mapped_column(Numeric(10, 6))
    under_odds: Mapped[Decimal | None] = mapped_column(Numeric(10, 6))
    status: Mapped[str] = mapped_column(String(24), nullable=False)
    error_code: Mapped[str | None] = mapped_column(String(80))


class ExternalOrderSync(Base):
    __tablename__ = "external_order_sync"
    wallet_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    attempted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    succeeded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    error: Mapped[str | None] = mapped_column(String(80))
