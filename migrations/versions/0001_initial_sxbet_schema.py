"""initial clean SX Bet OBv3 schema

Revision ID: 0001_initial_sxbet
Revises:
Create Date: 2026-12-29
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0001_initial_sxbet"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "admin_users",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("singleton", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("username", sa.String(100), nullable=False),
        sa.Column("password_hash", sa.Text(), nullable=False),
        sa.Column("disabled", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("singleton", name="ck_admin_singleton_true"),
        sa.UniqueConstraint("singleton", name="uq_admin_singleton"),
        sa.UniqueConstraint("username", name="uq_admin_username"),
    )

    op.create_table(
        "admin_sessions",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("admin_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("admin_users.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("token_hash", sa.String(128), nullable=False),
        sa.Column("csrf_secret_hash", sa.String(128), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint("token_hash", name="uq_session_token_hash"),
    )
    op.create_index("ix_admin_sessions_admin_expiry", "admin_sessions", ["admin_id", "expires_at"])

    op.create_table(
        "auth_rate_limits",
        sa.Column("bucket_key", sa.String(128), primary_key=True),
        sa.Column("window_start", sa.DateTime(timezone=True), nullable=False),
        sa.Column("attempt_count", sa.Integer(), nullable=False),
        sa.Column("blocked_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("attempt_count >= 0", name="ck_auth_attempt_count"),
    )
    op.create_index("ix_auth_rate_limits_updated_at", "auth_rate_limits", ["updated_at"])

    op.create_table(
        "audit_events",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("actor_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("admin_users.id", ondelete="RESTRICT"), nullable=True),
        sa.Column("action", sa.String(100), nullable=False),
        sa.Column("entity_type", sa.String(80), nullable=True),
        sa.Column("entity_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("correlation_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("details", postgresql.JSONB(), nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_audit_events_created_at", "audit_events", [sa.text("created_at DESC")])
    op.create_index("ix_audit_events_entity", "audit_events", ["entity_type", "entity_id", sa.text("created_at DESC")])

    op.create_table(
        "teams",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("sport", sa.String(16), nullable=False),
        sa.Column("source_name", sa.Text(), nullable=False),
        sa.Column("name_zh", sa.Text(), nullable=True),
        sa.Column("translation_status", sa.String(16), nullable=False, server_default="missing"),
        sa.Column("logo_url", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("sport IN ('football','nba')", name="ck_teams_sport"),
        sa.CheckConstraint(
            "translation_status IN ('verified','missing') AND (translation_status != 'verified' OR (name_zh IS NOT NULL AND length(trim(name_zh)) > 0))",
            name="ck_teams_translation",
        ),
    )

    op.create_table(
        "team_source_ids",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("team_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("teams.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("provider", sa.String(32), nullable=False),
        sa.Column("external_id", sa.String(255), nullable=False),
        sa.UniqueConstraint("provider", "external_id", name="uq_team_source"),
    )
    op.create_index("ix_team_source_team", "team_source_ids", ["team_id"])

    op.create_table(
        "team_aliases",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("team_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("teams.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("alias", sa.Text(), nullable=False),
        sa.Column("normalized_alias", sa.Text(), nullable=False),
        sa.Column("language", sa.String(16), nullable=False),
        sa.Column("verified", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.UniqueConstraint("team_id", "normalized_alias", "language", name="uq_team_alias"),
    )
    op.create_index("ix_team_alias_normalized", "team_aliases", ["normalized_alias"])

    op.create_table(
        "leagues",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("provider", sa.String(32), nullable=False),
        sa.Column("external_id", sa.String(255), nullable=False),
        sa.Column("sport", sa.String(16), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("name_zh", sa.Text(), nullable=True),
        sa.Column("logo_url", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("provider", "external_id", name="uq_league_source"),
        sa.CheckConstraint("sport IN ('football','nba')", name="ck_leagues_sport"),
    )

    op.create_table(
        "sync_schedules",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("provider", sa.String(32), nullable=False),
        sa.Column("sport", sa.String(16), nullable=False),
        sa.Column("utc_time", sa.Time(), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("provider", "sport", "utc_time", name="uq_sync_schedule"),
    )

    op.create_table(
        "schedule_revisions",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("revision", sa.Integer(), nullable=False, server_default="1"),
        sa.CheckConstraint("id = 1", name="ck_schedule_revision_singleton"),
    )
    op.execute("INSERT INTO schedule_revisions (id, revision) VALUES (1, 1) ON CONFLICT DO NOTHING")

    op.create_table(
        "sync_runs",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("provider", sa.String(32), nullable=False),
        sa.Column("sport", sa.String(16), nullable=False),
        sa.Column("trigger_type", sa.String(16), nullable=False),
        sa.Column("scheduled_for", sa.DateTime(timezone=True), nullable=False),
        sa.Column("schedule_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("sync_schedules.id", ondelete="RESTRICT"), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("window_start", sa.DateTime(timezone=True), nullable=True),
        sa.Column("window_end", sa.DateTime(timezone=True), nullable=True),
        sa.Column("pages_fetched", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("items_received", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("items_upserted", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("error_code", sa.String(80), nullable=True),
        sa.Column("error_summary", sa.Text(), nullable=True),
    )
    op.create_index("ix_sync_runs_provider_started", "sync_runs", ["provider", sa.text("started_at DESC")])
    op.create_index(
        "uq_sync_schedule_occurrence",
        "sync_runs",
        ["schedule_id", "scheduled_for"],
        unique=True,
        postgresql_where=sa.text("schedule_id IS NOT NULL"),
    )

    op.create_table(
        "games",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("provider", sa.String(32), nullable=False),
        sa.Column("external_id", sa.String(255), nullable=False),
        sa.Column("sport", sa.String(16), nullable=False),
        sa.Column("league_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("leagues.id", ondelete="RESTRICT"), nullable=True),
        sa.Column("home_team_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("teams.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("away_team_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("teams.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("starts_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("status", sa.String(24), nullable=False),
        sa.Column("provider_status", sa.String(100), nullable=True),
        sa.Column("market_available", sa.Boolean(), nullable=True),
        sa.Column("home_score", sa.Integer(), nullable=True),
        sa.Column("away_score", sa.Integer(), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("source_updated_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_synced_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("provider", "external_id", name="uq_game_source"),
        sa.CheckConstraint("sport IN ('football','nba')", name="ck_games_sport"),
        sa.CheckConstraint("home_team_id <> away_team_id", name="ck_games_distinct_teams"),
        sa.CheckConstraint(
            "(home_score IS NULL OR home_score >= 0) AND (away_score IS NULL OR away_score >= 0)",
            name="ck_games_scores",
        ),
    )
    op.create_index("ix_games_sport_starts", "games", ["sport", "starts_at", "id"])
    op.create_index("ix_games_status_starts", "games", ["status", "starts_at"])

    op.create_table(
        "game_revisions",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("game_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("games.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("observed_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("provider_status", sa.String(100), nullable=True),
        sa.Column("old_starts_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("new_starts_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("old_status", sa.String(24), nullable=True),
        sa.Column("new_status", sa.String(24), nullable=True),
        sa.Column("home_score", sa.Integer(), nullable=True),
        sa.Column("away_score", sa.Integer(), nullable=True),
        sa.Column("source_run_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("sync_runs.id", ondelete="RESTRICT"), nullable=True),
        sa.Column("change_reason", sa.String(80), nullable=False),
    )
    op.create_index("ix_game_revisions_game_observed", "game_revisions", ["game_id", sa.text("observed_at DESC")])

    op.create_table(
        "watched_games",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("game_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("games.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("state", sa.String(20), nullable=False),
        sa.Column("watched_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("first_due_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_checked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("game_id", name="uq_watched_game"),
        sa.CheckConstraint("state IN ('active','completed','paused')", name="ck_watched_state"),
    )

    op.create_table(
        "sx_events",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("sport_x_event_id", sa.String(255), nullable=False),
        sa.Column("sport", sa.String(16), nullable=False),
        sa.Column("sport_id", sa.Integer(), nullable=False),
        sa.Column("league_id", sa.Integer(), nullable=True),
        sa.Column("league_label", sa.Text(), nullable=True),
        sa.Column("starts_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("home_name", sa.Text(), nullable=False),
        sa.Column("away_name", sa.Text(), nullable=False),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("sport_x_event_id", name="uq_sx_event_source"),
        sa.CheckConstraint("sport IN ('football','nba')", name="ck_sx_event_sport"),
    )
    op.create_index("ix_sx_events_sport_starts", "sx_events", ["sport", "starts_at"])

    op.create_table(
        "sx_markets",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("market_hash", sa.String(66), nullable=False),
        sa.Column("sx_event_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("sx_events.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("market_type", sa.Integer(), nullable=False),
        sa.Column("market_category", sa.String(24), nullable=False),
        sa.Column("line", sa.Numeric(12, 4), nullable=True),
        sa.Column("outcome_one_name", sa.Text(), nullable=False),
        sa.Column("outcome_two_name", sa.Text(), nullable=False),
        sa.Column("question", sa.Text(), nullable=False),
        sa.Column("status", sa.String(24), nullable=False),
        sa.Column("live_enabled", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("base_token", sa.String(42), nullable=False),
        sa.Column("fingerprint", sa.String(64), nullable=False),
        sa.Column("last_verified_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("market_hash", name="uq_sx_market_hash"),
        sa.CheckConstraint("market_hash ~ '^0x[0-9a-f]{64}$'", name="ck_sx_market_hash"),
        sa.CheckConstraint("base_token ~ '^0x[0-9a-f]{40}$'", name="ck_sx_market_base_token"),
        sa.CheckConstraint("market_category IN ('1x2','moneyline','spreads','totals','dnb','other')", name="ck_sx_market_category"),
    )
    op.create_index("ix_sx_markets_event", "sx_markets", ["sx_event_id"])
    op.create_index("ix_sx_markets_status", "sx_markets", ["status"])

    op.create_table(
        "sx_outcomes",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("market_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("sx_markets.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("outcome_index", sa.Integer(), nullable=False),
        sa.Column("is_outcome_one", sa.Boolean(), nullable=False),
        sa.Column("label", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("market_id", "outcome_index", name="uq_sx_outcome_index"),
        sa.CheckConstraint("outcome_index IN (0, 1)", name="ck_sx_outcome_index"),
    )

    op.create_table(
        "market_links",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("game_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("games.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("market_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("sx_markets.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("state", sa.String(16), nullable=False),
        sa.Column("match_method", sa.String(24), nullable=False),
        sa.Column("evidence", postgresql.JSONB(), nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("confirmed_by", postgresql.UUID(as_uuid=True), sa.ForeignKey("admin_users.id", ondelete="RESTRICT"), nullable=True),
        sa.Column("confirmed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("game_id", "market_id", name="uq_market_link_game_market"),
        sa.CheckConstraint("state IN ('candidate','confirmed','rejected','stale')", name="ck_market_link_state"),
    )
    op.create_index("ix_market_links_market_state", "market_links", ["market_id", "state"])
    op.create_index("ix_market_links_game_state", "market_links", ["game_id", "state"])
    op.create_index(
        "uq_market_confirmed_market",
        "market_links",
        ["market_id"],
        unique=True,
        postgresql_where=sa.text("state = 'confirmed'"),
    )

    op.create_table(
        "market_refreshes",
        sa.Column("game_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("games.id", ondelete="RESTRICT"), primary_key=True),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("error_code", sa.String(80), nullable=True),
    )

    op.create_table(
        "football_display_settings",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("competition_ids", postgresql.JSONB(none_as_null=True), nullable=True),
        sa.CheckConstraint("id = 1", name="ck_football_display_singleton"),
    )

    op.create_table(
        "trade_limit_settings",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("order_limit_percent", sa.Numeric(), nullable=True),
        sa.Column("order_limit_floor_usd", sa.Numeric(), nullable=False),
        sa.Column("max_daily_usd", sa.Numeric(), nullable=True),
        sa.Column("max_morning_usd", sa.Numeric(), nullable=True),
        sa.Column("max_afternoon_usd", sa.Numeric(), nullable=True),
        sa.CheckConstraint("id = 1", name="ck_trade_limit_settings_singleton"),
    )

    op.create_table(
        "email_notification_settings",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("recipient_email", sa.String(320), nullable=True),
        sa.Column("smtp_host", sa.String(255), nullable=True),
        sa.Column("smtp_port", sa.Integer(), nullable=False, server_default="465"),
        sa.Column("smtp_security", sa.String(16), nullable=False, server_default="ssl"),
        sa.Column("smtp_username", sa.String(320), nullable=True),
        sa.Column("smtp_password_enc", sa.Text(), nullable=True),
        sa.Column("from_email", sa.String(320), nullable=True),
        sa.Column("from_name", sa.String(120), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("id = 1", name="ck_email_notification_singleton"),
        sa.CheckConstraint("smtp_security IN ('ssl','starttls','none')", name="ck_email_notification_security"),
    )

    op.create_table(
        "trade_budget_reservations",
        sa.Column("order_id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("wallet_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("day", sa.Date(), nullable=False),
        sa.Column("period", sa.String(2), nullable=False, server_default="pm"),
        sa.Column("amount", sa.Numeric(), nullable=False),
        sa.CheckConstraint("amount > 0", name="ck_trade_budget_positive"),
        sa.CheckConstraint("period IN ('am','pm')", name="ck_trade_budget_period"),
    )
    op.create_index("ix_trade_budget_wallet_day_period", "trade_budget_reservations", ["wallet_id", "day", "period"])

    op.create_table(
        "trade_intents",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("wallet_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("wallet_address", sa.String(42), nullable=False),
        sa.Column("client_request_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("request_fingerprint", sa.String(64), nullable=False),
        sa.Column("game_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("games.id", ondelete="RESTRICT"), nullable=True),
        sa.Column("market_link_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("market_links.id", ondelete="RESTRICT"), nullable=True),
        sa.Column("outcome_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("sx_outcomes.id", ondelete="RESTRICT"), nullable=True),
        sa.Column("market_hash", sa.String(66), nullable=False),
        sa.Column("is_outcome_one", sa.Boolean(), nullable=False),
        sa.Column("order_mode", sa.String(12), nullable=False),
        sa.Column("time_in_force", sa.String(8), nullable=False),
        sa.Column("base_token", sa.String(42), nullable=False),
        sa.Column("base_token_symbol", sa.String(16), nullable=False, server_default="USDC"),
        sa.Column("base_token_decimals", sa.Integer(), nullable=False, server_default="6"),
        sa.Column("percentage_odds", sa.Numeric(38, 0), nullable=False),
        sa.Column("implied_prob", sa.Numeric(18, 12), nullable=False),
        sa.Column("decimal_odds", sa.Numeric(18, 8), nullable=False),
        sa.Column("stake_amount", sa.Numeric(38, 18), nullable=False),
        sa.Column("filled_stake", sa.Numeric(38, 18), nullable=True),
        sa.Column("expected_payout", sa.Numeric(38, 18), nullable=False),
        sa.Column("salt", sa.String(80), nullable=False),
        sa.Column("expiry", sa.Integer(), nullable=False),
        sa.Column("state", sa.String(24), nullable=False),
        sa.Column("settlement_outcome", sa.String(16), nullable=True),
        sa.Column("external_order_id", sa.String(255), nullable=True),
        sa.Column("cancel_state", sa.String(24), nullable=True),
        sa.Column("error_code", sa.String(80), nullable=True),
        sa.Column("retry_after_seconds", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("wallet_id", "client_request_id", name="uq_trade_wallet_request"),
        sa.UniqueConstraint("external_order_id", name="uq_trade_external_order"),
        sa.CheckConstraint(
            "state IN ('submitting','pending','partially_filled','filled','rejected','cancelled','expired','unknown')",
            name="ck_trade_state",
        ),
        sa.CheckConstraint("order_mode IN ('maker','taker')", name="ck_trade_order_mode"),
        sa.CheckConstraint("time_in_force IN ('GTC','IOC','FOK')", name="ck_trade_tif"),
        sa.CheckConstraint("market_hash ~ '^0x[0-9a-f]{64}$'", name="ck_trade_market_hash"),
        sa.CheckConstraint("base_token ~ '^0x[0-9a-f]{40}$'", name="ck_trade_base_token"),
        sa.CheckConstraint("percentage_odds > 0 AND percentage_odds < 100000000000000000000", name="ck_trade_percentage_odds"),
        sa.CheckConstraint("implied_prob > 0 AND implied_prob < 1 AND decimal_odds > 1", name="ck_trade_odds_bounds"),
        sa.CheckConstraint(
            "stake_amount > 0 AND (filled_stake IS NULL OR (filled_stake >= 0 AND filled_stake <= stake_amount))",
            name="ck_trade_stakes",
        ),
        sa.CheckConstraint(
            "settlement_outcome IS NULL OR settlement_outcome IN ('won','lost','push','void')",
            name="ck_trade_settlement_outcome",
        ),
    )
    op.create_index(
        "uq_trade_unresolved_fingerprint",
        "trade_intents",
        ["wallet_id", "request_fingerprint"],
        unique=True,
        postgresql_where=sa.text("state IN ('submitting','pending','partially_filled','unknown')"),
    )
    op.create_index("ix_trade_intents_game_id", "trade_intents", ["game_id"])
    op.create_index("ix_trade_created", "trade_intents", ["created_at", "id"])

    op.create_table(
        "trade_submissions",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("intent_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("trade_intents.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("state", sa.String(24), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("error_code", sa.String(80), nullable=True),
        sa.UniqueConstraint("intent_id", name="uq_trade_submission_intent"),
    )

    op.create_table(
        "trade_state_events",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("intent_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("trade_intents.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("state", sa.String(24), nullable=False),
        sa.Column("code", sa.String(80), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_trade_state_intent", "trade_state_events", ["intent_id", "created_at"])

    op.create_table(
        "trade_fills",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("intent_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("trade_intents.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("external_fill_id", sa.String(255), nullable=False),
        sa.Column("role", sa.String(12), nullable=False),
        sa.Column("stake", sa.Numeric(38, 18), nullable=False),
        sa.Column("percentage_odds", sa.Numeric(38, 0), nullable=False),
        sa.Column("implied_prob", sa.Numeric(18, 12), nullable=False),
        sa.Column("payout", sa.Numeric(38, 18), nullable=False),
        sa.Column("status", sa.String(40), nullable=False),
        sa.Column("tx_hash", sa.String(255), nullable=True),
        sa.Column("matched_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("observed_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("intent_id", "external_fill_id", name="uq_trade_fill_external"),
        sa.CheckConstraint("stake > 0 AND implied_prob > 0 AND implied_prob < 1", name="ck_trade_fill_amounts"),
        sa.CheckConstraint("role IN ('maker','taker')", name="ck_trade_fill_role"),
    )
    op.create_index("ix_trade_fills_intent_time", "trade_fills", ["intent_id", "matched_at"])

    op.create_table(
        "parlay_requests",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("wallet_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("wallet_address", sa.String(42), nullable=False),
        sa.Column("client_request_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("fingerprint", sa.String(64), nullable=False),
        sa.Column("base_token", sa.String(42), nullable=False),
        sa.Column("base_token_symbol", sa.String(16), nullable=False, server_default="USDC"),
        sa.Column("base_token_decimals", sa.Integer(), nullable=False, server_default="6"),
        sa.Column("stake_amount", sa.Numeric(38, 18), nullable=False),
        sa.Column("state", sa.String(24), nullable=False),
        sa.Column("parlay_market_hash", sa.String(66), nullable=True),
        sa.Column("external_order_id", sa.String(255), nullable=True),
        sa.Column("quoted_percentage_odds", sa.Numeric(38, 0), nullable=True),
        sa.Column("quoted_decimal_odds", sa.Numeric(18, 8), nullable=True),
        sa.Column("expected_payout", sa.Numeric(38, 18), nullable=True),
        sa.Column("quote_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("settlement_outcome", sa.String(16), nullable=True),
        sa.Column("error_code", sa.String(80), nullable=True),
        sa.Column("tx_hash", sa.String(255), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("wallet_id", "client_request_id", name="uq_parlay_wallet_request"),
        sa.UniqueConstraint("parlay_market_hash", name="uq_parlay_market_hash"),
        sa.CheckConstraint(
            "state IN ('requesting','quoted','accepting','executing','confirmed','expired','rejected','failed','unknown')",
            name="ck_parlay_state",
        ),
        sa.CheckConstraint("base_token ~ '^0x[0-9a-f]{40}$'", name="ck_parlay_base_token"),
        sa.CheckConstraint("stake_amount > 0", name="ck_parlay_stake"),
        sa.CheckConstraint(
            "settlement_outcome IS NULL OR settlement_outcome IN ('won','lost','push','void')",
            name="ck_parlay_settlement_outcome",
        ),
    )
    op.create_index(
        "uq_parlay_unresolved",
        "parlay_requests",
        ["wallet_id", "fingerprint"],
        unique=True,
        postgresql_where=sa.text("state IN ('requesting','quoted','accepting','executing','unknown')"),
    )
    op.create_index("ix_parlay_requests_created_id", "parlay_requests", ["created_at", "id"])
    op.create_index("ix_parlay_requests_state_created", "parlay_requests", ["state", "created_at", "id"])

    op.create_table(
        "parlay_legs",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("parlay_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("parlay_requests.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("game_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("games.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("market_link_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("market_links.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("outcome_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("sx_outcomes.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("market_hash", sa.String(66), nullable=False),
        sa.Column("is_outcome_one", sa.Boolean(), nullable=False),
        sa.Column("reference_decimal_odds", sa.Numeric(18, 8), nullable=True),
        sa.UniqueConstraint("parlay_id", "market_hash", name="uq_parlay_leg_market"),
    )
    op.create_index("ix_parlay_legs_game_id", "parlay_legs", ["game_id"])

    op.create_table(
        "parlay_fills",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("parlay_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("parlay_requests.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("stake", sa.Numeric(38, 18), nullable=False),
        sa.Column("percentage_odds", sa.Numeric(38, 0), nullable=False),
        sa.Column("decimal_odds", sa.Numeric(18, 8), nullable=False),
        sa.Column("expected_payout", sa.Numeric(38, 18), nullable=False),
        sa.Column("state", sa.String(16), nullable=False),
        sa.Column("tx_hash", sa.String(255), nullable=True),
        sa.Column("observed_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("confirmed_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint("parlay_id", name="uq_parlay_fill_parlay"),
        sa.CheckConstraint("state IN ('pending','confirmed','void')", name="ck_parlay_fill_state"),
        sa.CheckConstraint("stake > 0 AND expected_payout > 0", name="ck_parlay_fill_amounts"),
    )

    op.create_table(
        "parlay_events",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("parlay_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("parlay_requests.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("state", sa.String(24), nullable=False),
        sa.Column("code", sa.String(80), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_parlay_events_parlay_time", "parlay_events", ["parlay_id", "created_at"])

    op.create_table(
        "jobs",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("kind", sa.String(24), nullable=False),
        sa.Column("dedupe_key", sa.String(255), nullable=False),
        sa.Column("watched_game_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("watched_games.id", ondelete="RESTRICT"), nullable=True),
        sa.Column("schedule_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("sync_schedules.id", ondelete="RESTRICT"), nullable=True),
        sa.Column("sync_run_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("sync_runs.id", ondelete="RESTRICT"), nullable=True),
        sa.Column("trade_intent_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("trade_intents.id", ondelete="RESTRICT"), nullable=True),
        sa.Column("parlay_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("parlay_requests.id", ondelete="RESTRICT", name="fk_jobs_parlay"), nullable=True),
        sa.Column("due_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("lease_owner", sa.String(128), nullable=True),
        sa.Column("lease_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("lease_token", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("attempt_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("failure_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("last_error_code", sa.String(80), nullable=True),
        sa.Column("last_error_summary", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("dedupe_key", name="uq_jobs_dedupe"),
        sa.CheckConstraint("kind IN ('sync','result_poll','trade_reconcile','parlay_reconcile','cleanup','ou45_snapshot')", name="ck_jobs_kind"),
        sa.CheckConstraint("status IN ('pending','leased','done','cancelled','failed')", name="ck_jobs_status"),
        sa.CheckConstraint(
            "(status = 'leased' AND lease_owner IS NOT NULL AND lease_until IS NOT NULL AND lease_token IS NOT NULL) "
            "OR (status <> 'leased' AND lease_owner IS NULL AND lease_until IS NULL AND lease_token IS NULL)",
            name="ck_jobs_lease",
        ),
        sa.CheckConstraint(
            "(kind = 'result_poll' AND watched_game_id IS NOT NULL AND sync_run_id IS NULL AND trade_intent_id IS NULL AND parlay_id IS NULL) OR "
            "(kind = 'sync' AND watched_game_id IS NULL AND sync_run_id IS NOT NULL AND trade_intent_id IS NULL AND parlay_id IS NULL) OR "
            "(kind = 'trade_reconcile' AND trade_intent_id IS NOT NULL AND watched_game_id IS NULL AND sync_run_id IS NULL AND parlay_id IS NULL) OR "
            "(kind = 'parlay_reconcile' AND parlay_id IS NOT NULL AND watched_game_id IS NULL AND sync_run_id IS NULL AND trade_intent_id IS NULL) OR "
            "(kind = 'cleanup' AND watched_game_id IS NULL AND sync_run_id IS NULL AND trade_intent_id IS NULL AND parlay_id IS NULL AND schedule_id IS NULL) OR "
            "(kind = 'ou45_snapshot' AND watched_game_id IS NULL AND sync_run_id IS NULL AND trade_intent_id IS NULL AND parlay_id IS NULL AND schedule_id IS NULL)",
            name="ck_jobs_target",
        ),
    )
    op.create_index("ix_jobs_pending_due", "jobs", ["due_at", "id"], postgresql_where=sa.text("status = 'pending'"))
    op.create_index("ix_jobs_leased_until", "jobs", ["lease_until", "id"], postgresql_where=sa.text("status = 'leased'"))
    op.create_index("ix_jobs_due_id", "jobs", ["due_at", "id"])
    op.create_index("ix_jobs_watched", "jobs", ["watched_game_id"])
    op.create_index("uq_jobs_trade_intent", "jobs", ["trade_intent_id"], unique=True, postgresql_where=sa.text("trade_intent_id IS NOT NULL"))
    op.create_index("uq_jobs_parlay", "jobs", ["parlay_id"], unique=True, postgresql_where=sa.text("parlay_id IS NOT NULL"))
    op.create_index("uq_jobs_sync_run", "jobs", ["sync_run_id"], unique=True, postgresql_where=sa.text("sync_run_id IS NOT NULL"))

    op.create_table(
        "job_runs",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("job_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("jobs.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("attempt_no", sa.Integer(), nullable=False),
        sa.Column("lease_token", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("result", sa.String(20), nullable=False),
        sa.Column("error_code", sa.String(80), nullable=True),
        sa.Column("error_summary", sa.Text(), nullable=True),
        sa.UniqueConstraint("job_id", "attempt_no", name="uq_job_attempt"),
    )
    op.create_index("ix_job_runs_job_started", "job_runs", ["job_id", sa.text("started_at DESC")])

    op.create_table(
        "worker_heartbeats",
        sa.Column("worker_id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("worker_version", sa.String(80), nullable=True),
        sa.Column("state", sa.String(16), nullable=False),
    )

    op.create_table(
        "result_binding_requests",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("game_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("games.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("provider", sa.String(32), nullable=False),
        sa.Column("state", sa.String(20), nullable=False, server_default="pending"),
        sa.Column("candidates", postgresql.JSONB(), nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("fixture_id", sa.String(255), nullable=True),
        sa.Column("last_error_code", sa.String(80), nullable=True),
        sa.Column("next_attempt_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("game_id", name="uq_result_binding_game"),
        sa.UniqueConstraint("provider", "fixture_id", name="uq_result_binding_fixture"),
        sa.CheckConstraint("provider IN ('api_football','espn_football','balldontlie')", name="ck_result_binding_provider"),
        sa.CheckConstraint("state IN ('pending','bound','needs_review')", name="ck_result_binding_state"),
    )
    op.create_index("ix_result_binding_state_next", "result_binding_requests", ["state", "next_attempt_at"])

    op.create_table(
        "football_ou45_snapshots",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("game_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("games.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("snapshot_date", sa.Date(), nullable=False),
        sa.Column("slot_hour", sa.Integer(), nullable=False),
        sa.Column("captured_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("line", sa.Numeric(6, 2), nullable=False, server_default="4.5"),
        sa.Column("market_question", sa.Text(), nullable=True),
        sa.Column("over_odds", sa.Numeric(10, 6), nullable=True),
        sa.Column("under_odds", sa.Numeric(10, 6), nullable=True),
        sa.Column("status", sa.String(24), nullable=False),
        sa.Column("error_code", sa.String(80), nullable=True),
        sa.UniqueConstraint("game_id", "snapshot_date", "slot_hour", name="uq_football_ou45_game_slot"),
        sa.CheckConstraint("slot_hour IN (19, 20, 21)", name="ck_football_ou45_slot_hour"),
        sa.CheckConstraint("status IN ('recorded','market_missing','source_error')", name="ck_football_ou45_status"),
    )
    op.create_index("ix_football_ou45_date_slot", "football_ou45_snapshots", ["snapshot_date", "slot_hour", "captured_at"])

    op.create_table(
        "external_order_sync",
        sa.Column("wallet_id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("attempted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("succeeded_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("error", sa.String(80), nullable=True),
    )


def downgrade() -> None:
    for table in (
        "external_order_sync",
        "football_ou45_snapshots",
        "result_binding_requests",
        "worker_heartbeats",
        "job_runs",
        "jobs",
        "parlay_events",
        "parlay_fills",
        "parlay_legs",
        "parlay_requests",
        "trade_fills",
        "trade_state_events",
        "trade_submissions",
        "trade_intents",
        "trade_budget_reservations",
        "email_notification_settings",
        "trade_limit_settings",
        "football_display_settings",
        "market_refreshes",
        "market_links",
        "sx_outcomes",
        "sx_markets",
        "sx_events",
        "watched_games",
        "game_revisions",
        "games",
        "sync_runs",
        "schedule_revisions",
        "sync_schedules",
        "leagues",
        "team_aliases",
        "team_source_ids",
        "teams",
        "audit_events",
        "auth_rate_limits",
        "admin_sessions",
        "admin_users",
    ):
        op.drop_table(table)
