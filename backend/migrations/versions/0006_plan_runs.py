"""A revised plan gets independent preview and full stage runs."""

from alembic import op

revision = "0006_plan_runs"
down_revision = "0005_gpu_enrollment"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""ALTER TABLE datalift.stage_runs DROP CONSTRAINT ux_stage_runs;
        ALTER TABLE datalift.stage_runs ADD CONSTRAINT ux_stage_runs
        UNIQUE(plan_stage_id,run_kind)""")


def downgrade():
    op.execute("""ALTER TABLE datalift.stage_runs DROP CONSTRAINT ux_stage_runs;
        ALTER TABLE datalift.stage_runs ADD CONSTRAINT ux_stage_runs
        UNIQUE(job_id,stage_index,run_kind)""")
