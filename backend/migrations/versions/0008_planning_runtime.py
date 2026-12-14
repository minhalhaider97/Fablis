"""Tenant-scoped graph traces, inference accounting and reference observations."""

from alembic import op

revision = "0008_planning_runtime"
down_revision = "0007_intelligence"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
      CREATE TABLE datalift.planning_runs (
        id uuid PRIMARY KEY, workspace_id uuid NOT NULL REFERENCES datalift.workspaces(id),
        job_id uuid NOT NULL REFERENCES datalift.jobs(id), plan_id uuid REFERENCES datalift.plans(id),
        route text NOT NULL, request_hash text NOT NULL, trace jsonb NOT NULL DEFAULT '[]',
        status text NOT NULL, created_at timestamptz NOT NULL DEFAULT now()
      );
      CREATE TABLE datalift.inference_records (
        id uuid PRIMARY KEY, workspace_id uuid NOT NULL REFERENCES datalift.workspaces(id),
        job_id uuid NOT NULL REFERENCES datalift.jobs(id), plan_id uuid REFERENCES datalift.plans(id),
        purpose text NOT NULL, evidence jsonb NOT NULL,
        created_at timestamptz NOT NULL DEFAULT now()
      );
      CREATE TABLE datalift.reference_observation_cache (
        workspace_id uuid NOT NULL REFERENCES datalift.workspaces(id),
        image_hash text NOT NULL, model text NOT NULL, schema_version text NOT NULL,
        observation jsonb NOT NULL, expires_at timestamptz NOT NULL,
        created_at timestamptz NOT NULL DEFAULT now(),
        PRIMARY KEY(workspace_id,image_hash,model,schema_version)
      );
    """)
    for table in ("planning_runs", "inference_records", "reference_observation_cache"):
        op.execute(f"ALTER TABLE datalift.{table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE datalift.{table} FORCE ROW LEVEL SECURITY")
        op.execute(f"""CREATE POLICY tenant_isolation ON datalift.{table}
          USING (workspace_id = nullif(current_setting('app.workspace_id',true),'')::uuid)
          WITH CHECK (workspace_id = nullif(current_setting('app.workspace_id',true),'')::uuid)""")
        op.execute(f"GRANT SELECT,INSERT,UPDATE,DELETE ON datalift.{table} TO datalift_app")
    op.execute("CREATE INDEX ix_inference_job ON datalift.inference_records(workspace_id,job_id)")
    op.execute("CREATE INDEX ix_planning_job ON datalift.planning_runs(workspace_id,job_id)")


def downgrade():
    op.execute("DROP TABLE datalift.reference_observation_cache")
    op.execute("DROP TABLE datalift.inference_records")
    op.execute("DROP TABLE datalift.planning_runs")
