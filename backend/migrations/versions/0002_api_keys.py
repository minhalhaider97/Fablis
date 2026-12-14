"""Allow scoped API-key authentication without bypassing tenant RLS."""

from alembic import op

revision = "0002_api_keys"
down_revision = "0001_specification"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
      CREATE FUNCTION datalift.resolve_api_key(hash bytea) RETURNS jsonb
      LANGUAGE sql SECURITY DEFINER SET search_path=datalift,public AS $$
        SELECT jsonb_build_object('id',k.id,'workspace_id',k.workspace_id,
          'created_by',k.created_by,'scopes',k.scopes)
        FROM api_keys k JOIN users u ON u.id=k.created_by
        JOIN workspace_members m ON m.user_id=k.created_by AND m.workspace_id=k.workspace_id
        WHERE k.key_hash=hash AND k.revoked_at IS NULL
          AND (k.expires_at IS NULL OR k.expires_at>now()) AND u.status='active'
      $$;
      REVOKE ALL ON FUNCTION datalift.resolve_api_key(bytea) FROM PUBLIC;
      GRANT EXECUTE ON FUNCTION datalift.resolve_api_key(bytea) TO datalift_app;
    """)


def downgrade():
    op.execute("DROP FUNCTION datalift.resolve_api_key(bytea)")
