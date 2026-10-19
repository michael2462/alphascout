"""Research gate (M4): news and filings caches, bundles, Claude calls, gates; gated runs.

Every research table is insert-only (a trigger rejects UPDATE and DELETE), so inputs, bundles,
paid calls and verdicts can never be rewritten after the fact.

Revision ID: 0005
Revises: 0004
Create Date: 2026-10-17
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0005"
down_revision: str | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TSZ = sa.DateTime(timezone=True)
JSONB = postgresql.JSONB()
INSERT_ONLY = (
    "news_items",
    "news_windows",
    "sec_ticker_maps",
    "sec_filings",
    "sec_fetches",
    "research_bundles",
    "research_calls",
    "research_gates",
)


def upgrade() -> None:
    op.create_table(
        "news_items",
        sa.Column("provider", sa.String(30), nullable=False),
        sa.Column("id", sa.BigInteger(), nullable=False),
        sa.Column("updated_at", TSZ, nullable=False),
        sa.Column("created_at", TSZ, nullable=False),
        sa.Column("headline", sa.Text(), nullable=False),
        sa.Column("summary", sa.Text(), nullable=False),
        sa.Column("author", sa.Text(), nullable=False),
        sa.Column("source", sa.String(60), nullable=False),
        sa.Column("symbols", JSONB, nullable=False),
        sa.Column("url", sa.Text(), nullable=False),
        sa.Column("content_sha256", sa.String(64), nullable=False),
        sa.Column("raw", JSONB, nullable=False),
        sa.Column("fetched_at", TSZ, nullable=False),
        sa.PrimaryKeyConstraint("provider", "id", "updated_at", name="pk_news_items"),
    )
    op.create_index("ix_news_items_created_at", "news_items", ["created_at"])
    op.create_index("ix_news_items_symbols", "news_items", ["symbols"], postgresql_using="gin")
    op.create_table(
        "news_windows",
        sa.Column("provider", sa.String(30), nullable=False),
        sa.Column("symbol", sa.String(16), nullable=False),
        sa.Column("start_at", TSZ, nullable=False),
        sa.Column("end_at", TSZ, nullable=False),
        sa.Column("item_count", sa.Integer(), nullable=False),
        sa.Column("fetched_at", TSZ, nullable=False),
        sa.PrimaryKeyConstraint("provider", "symbol", "start_at", "end_at", name="pk_news_windows"),
    )
    op.create_table(
        "sec_ticker_maps",
        sa.Column("sha256", sa.String(64), nullable=False),
        sa.Column("fetched_at", TSZ, nullable=False),
        sa.Column("payload", JSONB, nullable=False),
        sa.PrimaryKeyConstraint("sha256", name="pk_sec_ticker_maps"),
    )
    op.create_table(
        "sec_filings",
        sa.Column("cik", sa.Integer(), nullable=False),
        sa.Column("accession", sa.String(25), nullable=False),
        sa.Column("form", sa.String(20), nullable=False),
        sa.Column("items", sa.Text(), nullable=False),
        sa.Column("filing_date", sa.Date(), nullable=False),
        sa.Column("acceptance_raw", sa.String(40), nullable=False),
        sa.Column("acceptance_at", TSZ, nullable=False),
        sa.Column("fetched_at", TSZ, nullable=False),
        sa.PrimaryKeyConstraint("cik", "accession", name="pk_sec_filings"),
    )
    op.create_index("ix_sec_filings_cik_acceptance", "sec_filings", ["cik", "acceptance_at"])
    op.create_table(
        "sec_fetches",
        sa.Column("cik", sa.Integer(), nullable=False),
        sa.Column("fetched_at", TSZ, nullable=False),
        sa.Column("filings", sa.Integer(), nullable=False),
        sa.Column("covered_from", sa.Date()),
        sa.PrimaryKeyConstraint("cik", "fetched_at", name="pk_sec_fetches"),
    )
    op.create_table(
        "research_bundles",
        sa.Column("symbol", sa.String(16), nullable=False),
        sa.Column("session", sa.Date(), nullable=False),
        sa.Column("spec", sa.String(40), nullable=False),
        sa.Column("mode", sa.String(12), nullable=False),
        sa.Column("cutoff_at", TSZ, nullable=False),
        sa.Column("bundle_hash", sa.String(64), nullable=False),
        sa.Column("payload", JSONB, nullable=False),
        sa.Column("sources", JSONB, nullable=False),
        sa.Column("mask_hash", sa.String(64), nullable=False),
        sa.Column("research_items", sa.Integer(), nullable=False),
        sa.Column("created_at", TSZ, server_default=sa.func.now(), nullable=False),
        sa.PrimaryKeyConstraint("symbol", "session", "spec", name="pk_research_bundles"),
        sa.CheckConstraint("mode IN ('historical','prospective')", name="ck_research_bundles_mode"),
    )
    op.create_index("ix_research_bundles_hash", "research_bundles", ["bundle_hash"])
    op.create_table(
        "research_calls",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("created_at", TSZ, server_default=sa.func.now(), nullable=False),
        sa.Column("purpose", sa.String(12), nullable=False),
        sa.Column("bundle_hash", sa.String(64), nullable=False),
        sa.Column("config_hash", sa.String(64), nullable=False),
        sa.Column("model_requested", sa.String(64), nullable=False),
        sa.Column("model_served", sa.String(64)),
        sa.Column("request_id", sa.String(80)),
        sa.Column("mode", sa.String(8), nullable=False),
        sa.Column("batch_id", sa.String(80)),
        sa.Column("status", sa.String(10), nullable=False),
        sa.Column("stop_reason", sa.String(30)),
        sa.Column("input_tokens", sa.Integer(), nullable=False),
        sa.Column("output_tokens", sa.Integer(), nullable=False),
        sa.Column("cache_read_tokens", sa.Integer(), nullable=False),
        sa.Column("cache_write_tokens", sa.Integer(), nullable=False),
        sa.Column("cost_usd", sa.Numeric(18, 6), nullable=False),
        sa.Column("price_version", sa.String(40), nullable=False),
        sa.Column("latency_ms", sa.Integer()),
        sa.Column("budget_scope", sa.String(60), nullable=False),
        sa.Column("error", sa.Text()),
        sa.Column("request", JSONB, nullable=False),
        sa.Column("response", JSONB),
        sa.PrimaryKeyConstraint("id", name="pk_research_calls"),
        sa.CheckConstraint(
            "purpose IN ('verify','gate','probe','stability')", name="ck_research_calls_purpose"
        ),
        sa.CheckConstraint("mode IN ('sync','batch')", name="ck_research_calls_mode"),
        sa.CheckConstraint("status IN ('ok','error')", name="ck_research_calls_status"),
    )
    op.create_index(
        "ix_research_calls_key", "research_calls", ["bundle_hash", "config_hash", "purpose"]
    )
    op.create_index("ix_research_calls_scope", "research_calls", ["budget_scope"])
    op.create_table(
        "research_gates",
        sa.Column("symbol", sa.String(16), nullable=False),
        sa.Column("session", sa.Date(), nullable=False),
        sa.Column("config_hash", sa.String(64), nullable=False),
        sa.Column("mode", sa.String(12), nullable=False),
        sa.Column("contaminated", sa.Boolean(), nullable=False),
        sa.Column("gate", sa.String(20), nullable=False),
        sa.Column("reason", sa.String(60), nullable=False),
        sa.Column("bundle_hash", sa.String(64), nullable=False),
        sa.Column("call_id", sa.BigInteger()),
        sa.Column("metadata", JSONB, nullable=False),
        sa.Column("created_at", TSZ, server_default=sa.func.now(), nullable=False),
        sa.PrimaryKeyConstraint("symbol", "session", "config_hash", name="pk_research_gates"),
        sa.ForeignKeyConstraint(
            ["call_id"], ["research_calls.id"], name="fk_research_gates_call_id_research_calls"
        ),
        sa.CheckConstraint(
            "gate IN ('pass','reject','insufficient_data')", name="ck_research_gates_gate"
        ),
        sa.CheckConstraint("mode IN ('historical','prospective')", name="ck_research_gates_mode"),
        # Historical verdicts are always contaminated (model knowledge); prospective never.
        sa.CheckConstraint(
            "(mode = 'historical') = contaminated", name="ck_research_gates_contaminated"
        ),
    )
    for t in INSERT_ONLY:
        op.execute(
            f"""
            CREATE FUNCTION {t}_insert_only() RETURNS trigger AS $$
            BEGIN
                RAISE EXCEPTION '{t} is insert-only: % is not allowed', TG_OP;
            END;
            $$ LANGUAGE plpgsql;
            """
        )
        op.execute(
            f"CREATE TRIGGER {t}_no_update_delete BEFORE UPDATE OR DELETE ON {t} "
            f"FOR EACH ROW EXECUTE FUNCTION {t}_insert_only();"
        )

    # Gated (Strategy B) runs live next to A's runs. Adding columns is DDL: existing finished
    # rows are not updated (their immutability trigger is untouched).
    op.add_column(
        "backtest_runs",
        sa.Column("contaminated", sa.Boolean(), server_default=sa.false(), nullable=False),
    )
    op.add_column("backtest_runs", sa.Column("research_config_hash", sa.String(64)))
    op.add_column("backtest_runs", sa.Column("reference_run_id", sa.BigInteger()))
    op.drop_constraint("ck_backtest_runs_kind", "backtest_runs", type_="check")
    op.create_check_constraint(
        "ck_backtest_runs_kind", "backtest_runs", "kind IN ('dev','walkforward','gated')"
    )


def downgrade() -> None:
    op.drop_constraint("ck_backtest_runs_kind", "backtest_runs", type_="check")
    op.create_check_constraint(
        "ck_backtest_runs_kind", "backtest_runs", "kind IN ('dev','walkforward')"
    )
    op.drop_column("backtest_runs", "reference_run_id")
    op.drop_column("backtest_runs", "research_config_hash")
    op.drop_column("backtest_runs", "contaminated")
    for t in reversed(INSERT_ONLY):
        op.execute(f"DROP TRIGGER IF EXISTS {t}_no_update_delete ON {t}")
    op.drop_table("research_gates")
    op.drop_index("ix_research_calls_scope", table_name="research_calls")
    op.drop_index("ix_research_calls_key", table_name="research_calls")
    op.drop_table("research_calls")
    op.drop_index("ix_research_bundles_hash", table_name="research_bundles")
    op.drop_table("research_bundles")
    op.drop_table("sec_fetches")
    op.drop_index("ix_sec_filings_cik_acceptance", table_name="sec_filings")
    op.drop_table("sec_filings")
    op.drop_table("sec_ticker_maps")
    op.drop_table("news_windows")
    op.drop_index("ix_news_items_symbols", table_name="news_items")
    op.drop_index("ix_news_items_created_at", table_name="news_items")
    op.drop_table("news_items")
    for t in INSERT_ONLY:
        op.execute(f"DROP FUNCTION IF EXISTS {t}_insert_only()")
