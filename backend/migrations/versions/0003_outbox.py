"""Serialize outbox consumers and deduplicate webhook event delivery."""

from alembic import op

revision = "0003_outbox"
down_revision = "0002_api_keys"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
      CREATE OR REPLACE FUNCTION datalift.unpublished_tasks() RETURNS SETOF datalift.task_outbox
      LANGUAGE sql SECURITY DEFINER SET search_path=datalift,public AS $$
        SELECT * FROM task_outbox WHERE published_at IS NULL ORDER BY created_at
          LIMIT 100 FOR UPDATE SKIP LOCKED
      $$;
      CREATE UNIQUE INDEX ux_webhook_event ON datalift.webhook_deliveries(endpoint_id,event_id);
    """)


def downgrade():
    op.execute("DROP INDEX datalift.ux_webhook_event")
