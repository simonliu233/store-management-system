"""Record effective device counting periods for historical coverage."""
from pathlib import Path

from alembic import op

revision = "0004_counter_history"
down_revision = "0003_operating_reports"
branch_labels = None
depends_on = None


def upgrade():
    path = Path(__file__).resolve().parents[1] / "sql" / "counter_history.sql"
    with op.get_bind().connection.driver_connection.cursor() as cursor:
        cursor.execute(path.read_text(encoding="utf-8"), prepare=False)


def downgrade():
    raise RuntimeError("Restore the pre-migration database backup for a rollback.")
