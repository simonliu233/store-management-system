"""Merge the employee registration and reporting/member branches."""

revision = "0007_store_system"
down_revision = ("0004_staff_registration", "0006_member_reissue")
branch_labels = None
depends_on = None


def upgrade():
    # The preceding branches add independent tables, roles and columns.
    pass


def downgrade():
    raise RuntimeError("Restore the pre-migration database backup for a rollback.")
