"""Add staff enrollment with a fixed position and single-use invitations."""
from pathlib import Path

from alembic import op

revision = "0004_staff_registration"
down_revision = "0003_operating_reports"
branch_labels = None
depends_on = None


def upgrade():
    sql_path = Path(__file__).resolve().parents[1] / "sql" / "staff_registration.sql"
    with op.get_bind().connection.driver_connection.cursor() as cursor:
        cursor.execute(sql_path.read_text(encoding="utf-8"), prepare=False)


def downgrade():
    raise RuntimeError("Restore the pre-migration database backup for a rollback.")
