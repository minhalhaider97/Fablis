"""Workspace-scoped remote generation leases and current class membership."""

from alembic import op

revision = "0004_gpu_workers"
down_revision = "0003_outbox"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
      ALTER TABLE datalift.job_classes ADD COLUMN active boolean NOT NULL DEFAULT true;
      ALTER TABLE datalift.job_classes DROP CONSTRAINT ux_job_classes_pos;
      CREATE UNIQUE INDEX ux_job_classes_pos ON datalift.job_classes(job_id,position)
        WHERE active;
      CREATE TABLE datalift.gpu_workers (
        id uuid PRIMARY KEY,
        workspace_id uuid NOT NULL REFERENCES datalift.workspaces(id) ON DELETE CASCADE,
        name text NOT NULL,
        provider text NOT NULL CHECK(provider IN ('kaggle','local','runpod')),
        token_hash bytea NOT NULL,
        models jsonb NOT NULL,
        expires_at timestamptz NOT NULL,
        last_seen_at timestamptz,
        revoked_at timestamptz,
        created_at timestamptz NOT NULL DEFAULT now()
      );
      CREATE TABLE datalift.gpu_tasks (
        id uuid PRIMARY KEY,
        workspace_id uuid NOT NULL REFERENCES datalift.workspaces(id) ON DELETE CASCADE,
        job_id uuid NOT NULL REFERENCES datalift.jobs(id) ON DELETE CASCADE,
        stage_run_id uuid NOT NULL REFERENCES datalift.stage_runs(id) ON DELETE CASCADE,
        provider text NOT NULL,
        model text NOT NULL,
        request jsonb NOT NULL,
        status text NOT NULL DEFAULT 'queued'
          CHECK(status IN ('queued','leased','completed','failed')),
        worker_id uuid REFERENCES datalift.gpu_workers(id),
        lease_id uuid,
        lease_expires_at timestamptz,
        attempts integer NOT NULL DEFAULT 0,
        output_key text,
        error text,
        created_at timestamptz NOT NULL DEFAULT now(),
        completed_at timestamptz
      );
      CREATE INDEX ix_gpu_claim ON datalift.gpu_tasks(workspace_id,provider,status,created_at);
      CREATE TABLE datalift.gpu_request_nonces (
        workspace_id uuid NOT NULL REFERENCES datalift.workspaces(id) ON DELETE CASCADE,
        worker_id uuid NOT NULL REFERENCES datalift.gpu_workers(id) ON DELETE CASCADE,
        nonce uuid NOT NULL,
        created_at timestamptz NOT NULL DEFAULT now(),
        PRIMARY KEY(worker_id,nonce)
      );
      ALTER TABLE datalift.gpu_workers ENABLE ROW LEVEL SECURITY;
      ALTER TABLE datalift.gpu_tasks ENABLE ROW LEVEL SECURITY;
      ALTER TABLE datalift.gpu_request_nonces ENABLE ROW LEVEL SECURITY;
      CREATE POLICY tenant ON datalift.gpu_workers
        USING(workspace_id = nullif(current_setting('app.workspace_id',true),'')::uuid)
        WITH CHECK(workspace_id = nullif(current_setting('app.workspace_id',true),'')::uuid);
      CREATE POLICY tenant ON datalift.gpu_tasks
        USING(workspace_id = nullif(current_setting('app.workspace_id',true),'')::uuid)
        WITH CHECK(workspace_id = nullif(current_setting('app.workspace_id',true),'')::uuid);
      CREATE POLICY tenant ON datalift.gpu_request_nonces
        USING(workspace_id = nullif(current_setting('app.workspace_id',true),'')::uuid)
        WITH CHECK(workspace_id = nullif(current_setting('app.workspace_id',true),'')::uuid);
      GRANT SELECT,INSERT,UPDATE,DELETE ON datalift.gpu_workers,datalift.gpu_tasks,
        datalift.gpu_request_nonces TO datalift_app;
    """)


def downgrade():
    # Retired classes may still own historical labels; do not erase them on rollback.
    op.execute("""
      DO $$ BEGIN
        IF EXISTS(SELECT 1 FROM datalift.job_classes WHERE NOT active) THEN
          RAISE EXCEPTION 'Cannot downgrade while retired classes retain history';
        END IF;
      END $$;
      DROP TABLE datalift.gpu_request_nonces,datalift.gpu_tasks,datalift.gpu_workers;
      DROP INDEX datalift.ux_job_classes_pos;
      ALTER TABLE datalift.job_classes DROP COLUMN active;
      ALTER TABLE datalift.job_classes ADD CONSTRAINT ux_job_classes_pos UNIQUE(job_id,position);
    """)
