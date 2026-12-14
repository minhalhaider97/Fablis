"""Explicit negative category metadata; preserve all existing positive labels."""

from alembic import op

revision = "0014_negative_examples"
down_revision = "0013_oauth_state"
branch_labels = None
depends_on = None


def upgrade():
    op.execute(
        "ALTER TABLE datalift.job_classes ADD COLUMN is_negative boolean NOT NULL DEFAULT false"
    )


def downgrade():
    op.execute("ALTER TABLE datalift.job_classes DROP COLUMN is_negative")
