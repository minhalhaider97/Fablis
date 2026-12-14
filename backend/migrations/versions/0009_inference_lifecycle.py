"""Match new planning artifacts to existing workspace/job deletion semantics."""

from alembic import op

revision = "0009_inference_lifecycle"
down_revision = "0008_planning_runtime"
branch_labels = None
depends_on = None


def upgrade():
    for table in ("planning_runs", "inference_records", "reference_observation_cache"):
        op.execute(f"ALTER TABLE datalift.{table} DROP CONSTRAINT {table}_workspace_id_fkey")
        op.execute(f"""ALTER TABLE datalift.{table} ADD CONSTRAINT {table}_workspace_id_fkey
            FOREIGN KEY(workspace_id) REFERENCES datalift.workspaces(id) ON DELETE CASCADE""")
    for table in ("planning_runs", "inference_records"):
        op.execute(f"ALTER TABLE datalift.{table} DROP CONSTRAINT {table}_job_id_fkey")
        op.execute(f"""ALTER TABLE datalift.{table} ADD CONSTRAINT {table}_job_id_fkey
            FOREIGN KEY(job_id) REFERENCES datalift.jobs(id) ON DELETE CASCADE""")
        op.execute(f"ALTER TABLE datalift.{table} DROP CONSTRAINT {table}_plan_id_fkey")
        op.execute(f"""ALTER TABLE datalift.{table} ADD CONSTRAINT {table}_plan_id_fkey
            FOREIGN KEY(plan_id) REFERENCES datalift.plans(id) ON DELETE SET NULL""")
    op.execute("""CREATE INDEX ix_inference_request ON datalift.inference_records
        (workspace_id,job_id,(evidence->>'request_key'))""")


def downgrade():
    op.execute("DROP INDEX datalift.ix_inference_request")
    # Retain safe deletion semantics rather than reintroduce orphan-blocking constraints.
