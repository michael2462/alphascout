"""Backtest runs (immutable once finished) and the insert-only quote snapshot cache.

Revision ID: 0004
Revises: 0003
Create Date: 2026-10-16
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0004"
down_revision: str | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TSZ = sa.DateTime(timezone=True)


def upgrade() -> None:
    op.create_table(
        "quote_snapshots",
        sa.Column("provider", sa.String(30), nullable=False),
        sa.Column("feed", sa.String(10), nullable=False),
        sa.Column("symbol", sa.String(16), nullable=False),
        sa.Column("at", TSZ, nullable=False),
        sa.Column("max_age_s", sa.Integer(), nullable=False),
        sa.Column("quote_ts", TSZ),
        sa.Column("bid", sa.Float()),
        sa.Column("ask", sa.Float()),
        sa.Column("status", sa.String(10), nullable=False),
        sa.Column("fetched_at", TSZ, nullable=False),
        sa.PrimaryKeyConstraint(
            "provider", "feed", "symbol", "at", "max_age_s", name="pk_quote_snapshots"
        ),
        sa.CheckConstraint("status IN ('ok','none')", name="ck_quote_snapshots_status"),
    )
    op.execute(
        """
        CREATE FUNCTION quote_snapshots_insert_only() RETURNS trigger AS $$
        BEGIN
            RAISE EXCEPTION 'quote_snapshots is insert-only: % is not allowed', TG_OP;
        END;
        $$ LANGUAGE plpgsql;
        """
    )
    op.execute(
        "CREATE TRIGGER quote_snapshots_no_update_delete BEFORE UPDATE OR DELETE "
        "ON quote_snapshots FOR EACH ROW EXECUTE FUNCTION quote_snapshots_insert_only();"
    )

    op.create_table(
        "backtest_runs",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("created_at", TSZ, server_default=sa.func.now(), nullable=False),
        sa.Column("completed_at", TSZ),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("kind", sa.String(20), nullable=False),
        sa.Column("name", sa.String(100), nullable=False),
        sa.Column("universe_name", sa.String(64), nullable=False),
        sa.Column("universe_hash", sa.String(64), nullable=False),
        sa.Column("registry_hash", sa.String(64), nullable=False),
        sa.Column("config_hash", sa.String(64), nullable=False),
        sa.Column("git_sha", sa.String(40), nullable=False),
        sa.Column("git_dirty", sa.Boolean(), nullable=False),
        sa.Column("code_hash", sa.String(64), nullable=False),
        sa.Column("range_start", sa.Date(), nullable=False),
        sa.Column("range_end", sa.Date(), nullable=False),
        sa.Column("data_provenance", postgresql.JSONB(), nullable=False),
        sa.Column("metrics", postgresql.JSONB(), server_default="{}", nullable=False),
        sa.Column("artifacts", postgresql.JSONB(), server_default="{}", nullable=False),
        sa.Column("results_hash", sa.String(64)),
        sa.Column("warning", sa.Text(), nullable=False),
        sa.Column("error", sa.Text()),
        sa.PrimaryKeyConstraint("id", name="pk_backtest_runs"),
        sa.CheckConstraint(
            "status IN ('running','succeeded','failed')", name="ck_backtest_runs_status"
        ),
        sa.CheckConstraint("kind IN ('dev','walkforward')", name="ck_backtest_runs_kind"),
    )
    op.create_index("ix_backtest_runs_created_at", "backtest_runs", ["created_at"])
    # A run may be updated only while running; afterwards it is immutable and never deleted.
    op.execute(
        """
        CREATE FUNCTION backtest_runs_immutable() RETURNS trigger AS $$
        BEGIN
            IF TG_OP = 'DELETE' THEN
                RAISE EXCEPTION 'backtest_runs rows cannot be deleted';
            END IF;
            IF OLD.status <> 'running' THEN
                RAISE EXCEPTION 'backtest run % is finished and immutable', OLD.id;
            END IF;
            RETURN NEW;
        END;
        $$ LANGUAGE plpgsql;
        """
    )
    op.execute(
        "CREATE TRIGGER backtest_runs_guard BEFORE UPDATE OR DELETE ON backtest_runs "
        "FOR EACH ROW EXECUTE FUNCTION backtest_runs_immutable();"
    )


def downgrade() -> None:
    op.execute("DROP TRIGGER IF EXISTS backtest_runs_guard ON backtest_runs")
    op.drop_index("ix_backtest_runs_created_at", table_name="backtest_runs")
    op.drop_table("backtest_runs")
    op.execute("DROP FUNCTION IF EXISTS backtest_runs_immutable()")
    op.execute("DROP TRIGGER IF EXISTS quote_snapshots_no_update_delete ON quote_snapshots")
    op.drop_table("quote_snapshots")
    op.execute("DROP FUNCTION IF EXISTS quote_snapshots_insert_only()")
