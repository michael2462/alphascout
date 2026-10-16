"""Frozen universes, market-data freshness probes, universe hash on bar ingestions.

Revision ID: 0003
Revises: 0002
Create Date: 2026-10-16
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0003"
down_revision: str | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TSZ = sa.DateTime(timezone=True)


def upgrade() -> None:
    op.create_table(
        "universes",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("created_at", TSZ, server_default=sa.func.now(), nullable=False),
        sa.Column("name", sa.String(64), nullable=False),
        sa.Column("kind", sa.String(20), nullable=False),
        sa.Column("label", sa.Text(), nullable=False),
        sa.Column("generated_at", TSZ, nullable=False),
        sa.Column("as_of_session", sa.Date(), nullable=False),
        sa.Column("rules", postgresql.JSONB(), nullable=False),
        sa.Column("members", postgresql.JSONB(), nullable=False),
        sa.Column("symbol_count", sa.Integer(), nullable=False),
        sa.Column("symbols_hash", sa.String(64), nullable=False),
        sa.Column("content_hash", sa.String(64), nullable=False),
        sa.Column("funnel", postgresql.JSONB(), nullable=False),
        sa.Column("excluded", postgresql.JSONB(), nullable=False),
        sa.Column("inputs", postgresql.JSONB(), nullable=False),
        sa.Column("warning", sa.Text(), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_universes"),
        sa.UniqueConstraint("name", name="uq_universes_name"),
        sa.UniqueConstraint("content_hash", name="uq_universes_content_hash"),
        sa.CheckConstraint("kind IN ('development')", name="ck_universes_kind"),
    )
    # Frozen: a universe can never be edited or removed once persisted.
    op.execute(
        """
        CREATE FUNCTION universes_frozen() RETURNS trigger AS $$
        BEGIN
            RAISE EXCEPTION 'universes are frozen: % is not allowed', TG_OP;
        END;
        $$ LANGUAGE plpgsql;
        """
    )
    op.execute(
        "CREATE TRIGGER universes_no_update_delete BEFORE UPDATE OR DELETE ON universes "
        "FOR EACH ROW EXECUTE FUNCTION universes_frozen();"
    )
    op.execute(
        "CREATE TRIGGER universes_no_truncate BEFORE TRUNCATE ON universes "
        "FOR EACH STATEMENT EXECUTE FUNCTION universes_frozen();"
    )

    op.create_table(
        "market_data_freshness",
        sa.Column("provider", sa.String(30), nullable=False),
        sa.Column("feed", sa.String(10), nullable=False),
        sa.Column("symbol", sa.String(16), nullable=False),
        sa.Column("timeframe_minutes", sa.Integer(), nullable=False),
        sa.Column("latest_bar_start", TSZ),
        sa.Column("received_at", TSZ),
        sa.Column("checked_at", TSZ, nullable=False),
        sa.Column("error", sa.Text()),
        sa.PrimaryKeyConstraint(
            "provider", "feed", "symbol", "timeframe_minutes", name="pk_market_data_freshness"
        ),
    )

    op.add_column("bar_ingestions", sa.Column("universe_hash", sa.String(64)))


def downgrade() -> None:
    op.drop_column("bar_ingestions", "universe_hash")
    op.drop_table("market_data_freshness")
    op.execute("DROP TRIGGER IF EXISTS universes_no_truncate ON universes")
    op.execute("DROP TRIGGER IF EXISTS universes_no_update_delete ON universes")
    op.drop_table("universes")
    op.execute("DROP FUNCTION IF EXISTS universes_frozen()")
