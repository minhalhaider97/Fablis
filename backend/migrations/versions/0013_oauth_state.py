"""Short-lived browser-bound OAuth PKCE challenges, never provider access tokens."""

from alembic import op

revision = "0013_oauth_state"
down_revision = "0012_composite_adapter"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""CREATE TABLE datalift.oauth_states (
        token_hash bytea PRIMARY KEY, provider text NOT NULL CHECK(provider IN ('google','github')),
        verifier text NOT NULL, nonce_hash bytea NOT NULL,
        expires_at timestamptz NOT NULL, created_at timestamptz NOT NULL DEFAULT now()
    )""")
    op.execute("GRANT SELECT,INSERT,DELETE ON datalift.oauth_states TO datalift_app")
    op.execute("CREATE INDEX ix_oauth_state_expiry ON datalift.oauth_states(expires_at)")


def downgrade():
    op.execute("DROP TABLE datalift.oauth_states")
