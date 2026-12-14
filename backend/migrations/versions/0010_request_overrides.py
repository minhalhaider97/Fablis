"""Preserve explicit request options when cloning and retrying jobs."""

from alembic import op

revision = "0010_request_overrides"
down_revision = "0009_inference_lifecycle"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""ALTER TABLE datalift.jobs ADD COLUMN request_overrides jsonb NOT NULL
        DEFAULT '{}'::jsonb CHECK (jsonb_typeof(request_overrides)='object')""")
    op.execute("ALTER TABLE datalift.jobs ADD COLUMN resume_preview boolean NOT NULL DEFAULT false")
    op.execute("""UPDATE datalift.jobs j SET request_overrides=coalesce((
        SELECT o.payload->'overrides' FROM datalift.task_outbox o
        WHERE o.job_id=j.id AND o.task_name='plan' AND jsonb_typeof(o.payload->'overrides')='object'
        ORDER BY o.created_at,o.id LIMIT 1),'{}'::jsonb)""")


def downgrade():
    op.execute("ALTER TABLE datalift.jobs DROP COLUMN resume_preview")
    op.execute("ALTER TABLE datalift.jobs DROP COLUMN request_overrides")
