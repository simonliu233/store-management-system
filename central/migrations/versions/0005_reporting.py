"""Preserve coverage revisions and the cash visibility boundary at closing."""
from alembic import op

revision = "0005_reporting"
down_revision = "0004_counter_history"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("ALTER TABLE footfall_coverage_minute ADD COLUMN revision integer NOT NULL DEFAULT 1 CHECK (revision > 0)")
    op.execute("ALTER TABLE footfall_coverage_minute DROP CONSTRAINT footfall_coverage_minute_pkey, "
               "ADD PRIMARY KEY (device_id, minute_start_utc, revision)")
    op.execute("GRANT SELECT (revision) ON footfall_coverage_minute TO ft_summary_worker")
    # A later refund updates the order row, so xmin cannot identify its original insertion.
    for table in ("orders", "refunds"):
        op.execute(f"ALTER TABLE {table} ADD COLUMN booked_xid xid8")
        op.execute(f"ALTER TABLE {table} ALTER COLUMN booked_xid SET DEFAULT pg_current_xact_id()")
    op.execute("ALTER TABLE operating_reports ADD COLUMN cash_snapshot pg_snapshot")
    op.execute("ALTER TABLE operating_reports ALTER COLUMN cash_snapshot SET DEFAULT pg_current_snapshot()")


def downgrade():
    # PostgreSQL will refuse this operation if a minute already has multiple versions.
    op.execute("ALTER TABLE footfall_coverage_minute DROP CONSTRAINT footfall_coverage_minute_pkey, "
               "ADD PRIMARY KEY (device_id, minute_start_utc)")
    op.drop_column("footfall_coverage_minute", "revision")
    op.drop_column("operating_reports", "cash_snapshot")
    op.drop_column("refunds", "booked_xid")
    op.drop_column("orders", "booked_xid")
