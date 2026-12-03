"""Add Wingspan's append-only research forecast store and its later outcome records.

Rows are never edited or deleted: triggers refuse UPDATE and DELETE on both tables (PostgreSQL
and SQLite). Simulated statistical estimates for research; nothing reads them for trading.
"""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "0045_wingspan_forecasts"
down_revision = "0044_email_verification"
branch_labels = None
depends_on = None

_JSON = sa.JSON().with_variant(postgresql.JSONB(), "postgresql")
TABLES = ("wingspan_forecasts", "wingspan_outcomes")


def upgrade() -> None:
    op.create_table(
        "wingspan_forecasts",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("index_code", sa.String(length=16), nullable=False),
        sa.Column("target_session", sa.Date(), nullable=False),
        sa.Column("model_version", sa.String(length=48), nullable=False),
        sa.Column("issued_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("inputs_as_of", sa.Date(), nullable=True),
        sa.Column("data_received_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("dataset_digest", sa.String(length=64), nullable=True),
        sa.Column("spec_digest", sa.String(length=64), nullable=False),
        sa.Column("code_digest", sa.String(length=64), nullable=False),
        sa.Column("status", sa.String(length=12), nullable=False),
        sa.Column("abstention_reason", sa.String(length=64), nullable=True),
        sa.Column("outputs", _JSON, nullable=False),
        sa.UniqueConstraint("index_code", "target_session", "model_version",
                            name="uq_wingspan_forecast"),
        sa.CheckConstraint("status IN ('ISSUED', 'ABSTAINED')",
                           name="ck_wingspan_forecast_status"),
    )
    op.create_index("ix_wingspan_forecasts_target", "wingspan_forecasts", ["target_session"])
    op.create_table(
        "wingspan_outcomes",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("forecast_id", sa.Uuid(), sa.ForeignKey("wingspan_forecasts.id"),
                  nullable=False),
        sa.Column("recorded_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("status", sa.String(length=12), nullable=False),
        sa.Column("outcome", _JSON, nullable=False),
        sa.Column("scores", _JSON, nullable=False),
        sa.UniqueConstraint("forecast_id", name="uq_wingspan_outcome_forecast"),
        sa.CheckConstraint("status IN ('SCORED', 'UNAVAILABLE')",
                           name="ck_wingspan_outcome_status"),
    )
    for statement in append_only_statements(op.get_bind().dialect.name):
        op.execute(statement)


def append_only_statements(dialect: str) -> list[str]:
    """Triggers that refuse UPDATE and DELETE on the Wingspan tables."""
    statements: list[str] = []
    if dialect == "postgresql":
        statements.append(
            "CREATE OR REPLACE FUNCTION wingspan_append_only() RETURNS trigger AS $$ "
            "BEGIN RAISE EXCEPTION 'Wingspan records are append-only'; END; "
            "$$ LANGUAGE plpgsql")
        for table in TABLES:
            statements.append(
                f"CREATE TRIGGER {table}_append_only BEFORE UPDATE OR DELETE ON {table} "
                "FOR EACH ROW EXECUTE FUNCTION wingspan_append_only()")
    elif dialect == "sqlite":
        for table in TABLES:
            for action in ("UPDATE", "DELETE"):
                statements.append(
                    f"CREATE TRIGGER IF NOT EXISTS {table}_no_{action.lower()} BEFORE {action} "
                    f"ON {table} BEGIN SELECT RAISE(ABORT, 'Wingspan records are append-only'); "
                    "END")
    return statements


def downgrade() -> None:
    dialect = op.get_bind().dialect.name
    for table in TABLES:
        if dialect == "postgresql":
            op.execute(f"DROP TRIGGER IF EXISTS {table}_append_only ON {table}")
        elif dialect == "sqlite":
            op.execute(f"DROP TRIGGER IF EXISTS {table}_no_update")
            op.execute(f"DROP TRIGGER IF EXISTS {table}_no_delete")
    if dialect == "postgresql":
        op.execute("DROP FUNCTION IF EXISTS wingspan_append_only()")
    op.drop_table("wingspan_outcomes")
    op.drop_index("ix_wingspan_forecasts_target", table_name="wingspan_forecasts")
    op.drop_table("wingspan_forecasts")
