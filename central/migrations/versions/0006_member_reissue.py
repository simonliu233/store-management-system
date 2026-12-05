"""Allow a verified store manager to rotate a member code with a replay-safe receipt."""
from pathlib import Path

from alembic import op

revision = "0006_member_reissue"
down_revision = "0005_reporting"
branch_labels = None
depends_on = None


def upgrade():
    path = Path(__file__).resolve().parents[1] / "sql" / "member_reissue.sql"
    with op.get_bind().connection.driver_connection.cursor() as cursor:
        cursor.execute(path.read_text(encoding="utf-8"), prepare=False)


def downgrade():
    op.execute("DROP FUNCTION ft_reissue_member_code(uuid,text,text,text,text[])")
    op.drop_table("member_code_reissues")
