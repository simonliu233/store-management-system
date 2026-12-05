"""Create the central schema and grant scoped runtime roles."""
import os
from pathlib import Path

from alembic import op
from psycopg import sql

revision = "0001_multistore"
down_revision = None
branch_labels = None
depends_on = None


def upgrade():
    password = os.environ["FT_DB_RUNTIME_PASSWORD"]
    if len(password) < 24:
        raise ValueError("FT_DB_RUNTIME_PASSWORD must contain at least 24 characters.")
    connection = op.get_bind()
    sql_dir = Path(__file__).resolve().parents[1] / "sql"
    with connection.connection.driver_connection.cursor() as cursor:
        for name in ("identity", "operations", "roles", "policies", "writes"):
            cursor.execute((sql_dir / f"{name}.sql").read_text(encoding="utf-8"), prepare=False)
        cursor.execute("SELECT rolcanlogin FROM pg_roles WHERE rolname = 'ft_api'")
        if not cursor.fetchone()[0]:
            cursor.execute(sql.SQL("ALTER ROLE ft_api LOGIN PASSWORD {}").format(sql.Literal(password)))


def downgrade():
    # Destroying these tables also destroys the operational audit history.
    raise RuntimeError("Restore the pre-migration database backup for a rollback.")
