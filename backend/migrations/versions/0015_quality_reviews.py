"""Tenant-scoped, expiring human quality reviews for experimental operations."""

from alembic import op

revision = "0015_quality_reviews"
down_revision = "0014_negative_examples"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""CREATE TABLE datalift.quality_reviews (
        id uuid PRIMARY KEY, workspace_id uuid NOT NULL REFERENCES datalift.workspaces(id) ON DELETE CASCADE,
        adapter_id text NOT NULL REFERENCES datalift.adapters(id), label_type datalift.label_type NOT NULL,
        signature text NOT NULL, report jsonb NOT NULL, reviewed_by uuid NOT NULL REFERENCES datalift.users(id),
        expires_at timestamptz NOT NULL, revoked_at timestamptz,
        created_at timestamptz NOT NULL DEFAULT now()
    )""")
    op.execute("ALTER TABLE datalift.quality_reviews ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE datalift.quality_reviews FORCE ROW LEVEL SECURITY")
    op.execute("""CREATE POLICY tenant_isolation ON datalift.quality_reviews
        USING (workspace_id=nullif(current_setting('app.workspace_id',true),'')::uuid)
        WITH CHECK (workspace_id=nullif(current_setting('app.workspace_id',true),'')::uuid)""")
    op.execute("GRANT SELECT,INSERT,UPDATE ON datalift.quality_reviews TO datalift_app")
    op.execute(
        "CREATE INDEX ix_quality_review ON datalift.quality_reviews(workspace_id,adapter_id,signature)"
    )


def downgrade():
    op.execute("DROP TABLE datalift.quality_reviews")
