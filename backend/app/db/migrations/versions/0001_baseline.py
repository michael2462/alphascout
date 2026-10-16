"""Phase 1 baseline: events (append-only), bot_state, commands, config_snapshots.

Revision ID: 0001
Revises:
Create Date: 2026-10-16
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0001"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TSZ = sa.DateTime(timezone=True)


def upgrade() -> None:
    op.create_table(
        "events",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("ts", TSZ, server_default=sa.func.now(), nullable=False),
        sa.Column("type", sa.String(100), nullable=False),
        sa.Column("severity", sa.String(10), nullable=False),
        sa.Column("source", sa.String(50), nullable=False),
        sa.Column("symbol", sa.String(16)),
        sa.Column("trade_intent_id", sa.String(64)),
        sa.Column("order_id", sa.String(64)),
        sa.Column("experiment_id", sa.String(64)),
        sa.Column("message", sa.Text()),
        sa.Column("payload", postgresql.JSONB(), server_default="{}", nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_events"),
        sa.CheckConstraint(
            "severity IN ('debug','info','warning','error','critical')",
            name="ck_events_severity",
        ),
    )
    op.create_index("ix_events_ts", "events", ["ts"])
    op.create_index("ix_events_type_ts", "events", ["type", "ts"])
    op.create_index("ix_events_symbol_ts", "events", ["symbol", "ts"])
    op.create_index("ix_events_trade_intent_id", "events", ["trade_intent_id"])
    op.create_index("ix_events_order_id", "events", ["order_id"])
    op.create_index("ix_events_experiment_id", "events", ["experiment_id"])
    op.execute(
        """
        CREATE FUNCTION events_append_only() RETURNS trigger AS $$
        BEGIN
            RAISE EXCEPTION 'events is append-only: % is not allowed', TG_OP;
        END;
        $$ LANGUAGE plpgsql;
        """
    )
    op.execute(
        "CREATE TRIGGER events_no_update_delete BEFORE UPDATE OR DELETE ON events "
        "FOR EACH ROW EXECUTE FUNCTION events_append_only();"
    )
    op.execute(
        "CREATE TRIGGER events_no_truncate BEFORE TRUNCATE ON events "
        "FOR EACH STATEMENT EXECUTE FUNCTION events_append_only();"
    )

    op.create_table(
        "bot_state",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("paused", sa.Boolean(), server_default="false", nullable=False),
        sa.Column("new_entries_blocked", sa.Boolean(), server_default="false", nullable=False),
        sa.Column("reason", sa.Text()),
        sa.Column("updated_at", TSZ, server_default=sa.func.now(), nullable=False),
        sa.Column("engine_instance_id", sa.String(64)),
        sa.Column("engine_heartbeat_at", TSZ),
        sa.Column("next_job_name", sa.String(100)),
        sa.Column("next_job_at", TSZ),
        sa.PrimaryKeyConstraint("id", name="pk_bot_state"),
        sa.CheckConstraint("id = 1", name="ck_bot_state_singleton"),
    )

    op.create_table(
        "commands",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("created_at", TSZ, server_default=sa.func.now(), nullable=False),
        sa.Column("type", sa.String(40), nullable=False),
        sa.Column("requested_by", sa.String(100), nullable=False),
        sa.Column("reason", sa.Text()),
        sa.Column("status", sa.String(20), server_default="pending", nullable=False),
        sa.Column("processed_at", TSZ),
        sa.Column("result", sa.Text()),
        sa.PrimaryKeyConstraint("id", name="pk_commands"),
        sa.CheckConstraint(
            "type IN ('pause','resume','stop_new_trades','allow_new_trades')",
            name="ck_commands_type",
        ),
        sa.CheckConstraint("status IN ('pending','applied','rejected')", name="ck_commands_status"),
    )
    op.create_index("ix_commands_status_id", "commands", ["status", "id"])

    op.create_table(
        "config_snapshots",
        sa.Column("hash", sa.String(64), nullable=False),
        sa.Column("created_at", TSZ, server_default=sa.func.now(), nullable=False),
        sa.Column("kind", sa.String(50), nullable=False),
        sa.Column("git_sha", sa.String(40)),
        sa.Column("payload", postgresql.JSONB(), nullable=False),
        sa.PrimaryKeyConstraint("hash", name="pk_config_snapshots"),
    )


def downgrade() -> None:
    op.drop_table("config_snapshots")
    op.drop_index("ix_commands_status_id", table_name="commands")
    op.drop_table("commands")
    op.drop_table("bot_state")
    op.execute("DROP TRIGGER IF EXISTS events_no_truncate ON events")
    op.execute("DROP TRIGGER IF EXISTS events_no_update_delete ON events")
    op.drop_table("events")
    op.execute("DROP FUNCTION IF EXISTS events_append_only()")
