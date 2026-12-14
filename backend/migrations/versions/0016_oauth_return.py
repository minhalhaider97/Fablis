"""Preserve the requested internal page through optional OAuth login."""

from alembic import op

revision = "0016_oauth_return"
down_revision = "0015_quality_reviews"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("ALTER TABLE datalift.oauth_states ADD COLUMN return_to text NOT NULL DEFAULT '/'")


def downgrade():
    op.execute("ALTER TABLE datalift.oauth_states DROP COLUMN return_to")
