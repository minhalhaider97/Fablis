"""Bound expired inference/reference/OAuth payload retention without deleting usage evidence."""

from alembic import op

revision = "0017_cache_retention"
down_revision = "0016_oauth_return"
branch_labels = None
depends_on = None


def upgrade():
    op.execute(
        "CREATE INDEX ix_reference_expiry ON datalift.reference_observation_cache(expires_at)"
    )
    op.execute("""CREATE INDEX ix_inference_payload_expiry ON datalift.inference_records(created_at)
        WHERE evidence ? 'response' OR evidence ? 'cache_response'""")
    op.execute("""CREATE FUNCTION datalift.prune_expired_caches() RETURNS integer
        LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,datalift AS $$
        DECLARE affected integer := 0; count_rows integer;
        BEGIN
          WITH expired AS (SELECT ctid FROM datalift.reference_observation_cache
            WHERE expires_at < now() ORDER BY expires_at LIMIT 1000 FOR UPDATE SKIP LOCKED)
          DELETE FROM datalift.reference_observation_cache WHERE ctid IN (SELECT ctid FROM expired);
          GET DIAGNOSTICS count_rows = ROW_COUNT; affected := affected + count_rows;
          WITH expired AS (SELECT id FROM datalift.inference_records
            WHERE created_at < now()-interval '24 hours'
              AND (evidence ? 'response' OR evidence ? 'cache_response')
            ORDER BY created_at LIMIT 1000 FOR UPDATE SKIP LOCKED)
          UPDATE datalift.inference_records SET evidence=evidence-'response'-'cache_response'
            WHERE id IN (SELECT id FROM expired);
          GET DIAGNOSTICS count_rows = ROW_COUNT; affected := affected + count_rows;
          WITH expired AS (SELECT token_hash FROM datalift.oauth_states
            WHERE expires_at < now() ORDER BY expires_at LIMIT 1000 FOR UPDATE SKIP LOCKED)
          DELETE FROM datalift.oauth_states WHERE token_hash IN (SELECT token_hash FROM expired);
          GET DIAGNOSTICS count_rows = ROW_COUNT; RETURN affected + count_rows;
        END $$""")
    op.execute("REVOKE ALL ON FUNCTION datalift.prune_expired_caches() FROM PUBLIC")
    op.execute("GRANT EXECUTE ON FUNCTION datalift.prune_expired_caches() TO datalift_app")


def downgrade():
    op.execute("DROP FUNCTION datalift.prune_expired_caches()")
    op.execute("DROP INDEX datalift.ix_inference_payload_expiry")
    op.execute("DROP INDEX datalift.ix_reference_expiry")
