"""Add immutable operating summaries, attendance and approved merchandise returns."""
from pathlib import Path

from alembic import op

revision = "0003_operating_reports"
down_revision = "0002_approved_values"
branch_labels = None
depends_on = None


def upgrade():
    path = Path(__file__).resolve().parents[1] / "sql" / "operating_reports.sql"
    with op.get_bind().connection.driver_connection.cursor() as cursor:
        cursor.execute(path.read_text(encoding="utf-8"), prepare=False)


def downgrade():
    raise RuntimeError("Restore the pre-migration database backup for a rollback.")
