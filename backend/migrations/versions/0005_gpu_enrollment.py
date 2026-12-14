"""Single-use notebook enrollment without storing live worker tokens in notebook source."""

from alembic import op

revision = "0005_gpu_enrollment"
down_revision = "0004_gpu_workers"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("ALTER TABLE datalift.gpu_workers ADD COLUMN enrollment_hash bytea")


def downgrade():
    op.execute("ALTER TABLE datalift.gpu_workers DROP COLUMN enrollment_hash")
