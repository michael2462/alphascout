"""Bar ingestion manifest.

Revision ID: 0002
Revises: 0001
Create Date: 2026-10-16
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TSZ = sa.DateTime(timezone=True)


def upgrade() -> None:
    op.create_table(
        "bar_ingestions",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("created_at", TSZ, server_default=sa.func.now(), nullable=False),
        sa.Column("completed_at", TSZ),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("provider", sa.String(30), nullable=False),
        sa.Column("feed", sa.String(10), nullable=False),
        sa.Column("timeframe_minutes", sa.Integer(), nullable=False),
        sa.Column("adjustment", sa.String(20), nullable=False),
        sa.Column("symbols", postgresql.JSONB(), nullable=False),
        sa.Column("range_start", TSZ, nullable=False),
        sa.Column("range_end", TSZ, nullable=False),
        sa.Column("bars_written", sa.Integer(), server_default="0", nullable=False),
        sa.Column("bars_rejected", sa.Integer(), server_default="0", nullable=False),
        sa.Column("expected_bars", sa.Integer(), server_default="0", nullable=False),
        sa.Column("missing_bars", sa.Integer(), server_default="0", nullable=False),
        sa.Column("quality", postgresql.JSONB(), server_default="{}", nullable=False),
        sa.Column("error", sa.Text()),
        sa.PrimaryKeyConstraint("id", name="pk_bar_ingestions"),
        sa.CheckConstraint(
            "status IN ('running','succeeded','failed')", name="ck_bar_ingestions_status"
        ),
    )
    op.create_index("ix_bar_ingestions_created_at", "bar_ingestions", ["created_at"])


def downgrade() -> None:
    op.drop_index("ix_bar_ingestions_created_at", table_name="bar_ingestions")
    op.drop_table("bar_ingestions")
