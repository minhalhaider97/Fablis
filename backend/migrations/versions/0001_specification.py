"""Create the schema defined by database.md, tenant policies, partitions, and registry."""

import os
from pathlib import Path

from alembic import op
from psycopg import sql

revision = "0001_specification"
down_revision = None
branch_labels = None
depends_on = None


def upgrade():
    connection = op.get_bind().connection.driver_connection
    role_exists = connection.execute(
        "SELECT 1 FROM pg_roles WHERE rolname='datalift_app'"
    ).fetchone()
    connection.execute(
        Path(__file__).parents[1].joinpath("schema.sql").read_text(encoding="utf-8"),
        prepare=False,
    )
    connection.execute(
        """
        DO $$ BEGIN
          IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'datalift_app') THEN
            CREATE ROLE datalift_app LOGIN NOBYPASSRLS NOSUPERUSER;
          END IF;
        END $$;
        ALTER TABLE job_assets ADD COLUMN workspace_id uuid NOT NULL REFERENCES workspaces(id);
        CREATE TABLE auth_tokens (
          id uuid PRIMARY KEY, user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
          purpose text NOT NULL CHECK (purpose IN ('verify_email','reset_password')),
          token_hash bytea NOT NULL UNIQUE, expires_at timestamptz NOT NULL,
          used_at timestamptz, created_at timestamptz NOT NULL DEFAULT now()
        );
        CREATE TABLE task_outbox (
          id uuid PRIMARY KEY, workspace_id uuid NOT NULL REFERENCES workspaces(id),
          job_id uuid REFERENCES jobs(id), task_name text NOT NULL,
          payload jsonb NOT NULL, published_at timestamptz,
          created_at timestamptz NOT NULL DEFAULT now()
        );
        CREATE INDEX ix_outbox_unpublished ON task_outbox(created_at)
          WHERE published_at IS NULL;
        ALTER TABLE labels DROP CONSTRAINT ck_labels_bbox;
        ALTER TABLE labels ADD CONSTRAINT ck_labels_bbox CHECK (
          type <> 'bbox' OR (bbox_x IS NOT NULL AND bbox_y IS NOT NULL
          AND bbox_w IS NOT NULL AND bbox_h IS NOT NULL
          AND bbox_x BETWEEN 0 AND 1 AND bbox_y BETWEEN 0 AND 1
          AND bbox_w > 0 AND bbox_h > 0
          AND bbox_x + bbox_w <= 1.0001 AND bbox_y + bbox_h <= 1.0001));
    """,
        prepare=False,
    )
    if not role_exists:
        connection.execute(
            sql.SQL("ALTER ROLE datalift_app PASSWORD {}").format(
                sql.Literal(os.environ.get("DATABASE_APP_PASSWORD", "fablis_dev_app"))
            )
        )
    connection.execute(
        """
        DO $$
        DECLARE t record; partition_name text; start_date date; end_date date; n integer;
        BEGIN
          FOR t IN SELECT c.relname FROM pg_class c JOIN pg_namespace ns ON ns.oid=c.relnamespace
            WHERE ns.nspname='datalift' AND c.relkind='p'
          LOOP
            FOR n IN -1..3 LOOP
              start_date := date_trunc('month',current_date)::date + make_interval(months=>n);
              end_date := start_date + interval '1 month';
              partition_name := t.relname || '_' || to_char(start_date,'YYYY_MM');
              EXECUTE format('CREATE TABLE %I PARTITION OF %I FOR VALUES FROM (%L) TO (%L)',
                partition_name, t.relname, start_date, end_date);
            END LOOP;
            EXECUTE format('CREATE TABLE %I PARTITION OF %I DEFAULT',
              t.relname || '_default',t.relname);
          END LOOP;
          FOR t IN SELECT table_name FROM information_schema.columns
            WHERE table_schema='datalift' AND column_name='workspace_id'
              AND table_name NOT LIKE '%_default'
              AND table_name !~ '_[0-9]{4}_[0-9]{2}$'
          LOOP
            EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY',t.table_name);
            EXECUTE format('ALTER TABLE %I FORCE ROW LEVEL SECURITY',t.table_name);
            EXECUTE format('CREATE POLICY tenant_isolation ON %I USING
              (workspace_id = NULLIF(current_setting(''app.workspace_id'',true),'''')::uuid)
              WITH CHECK
              (workspace_id = NULLIF(current_setting(''app.workspace_id'',true),'''')::uuid)',
              t.table_name);
          END LOOP;
          FOR t IN SELECT table_name FROM information_schema.columns
            WHERE table_schema='datalift' AND column_name='updated_at'
          LOOP
            EXECUTE format('CREATE TRIGGER maintain_updated_at BEFORE UPDATE ON %I
              FOR EACH ROW EXECUTE FUNCTION set_updated_at()',t.table_name);
          END LOOP;
        END $$;
        ALTER TABLE workspaces ENABLE ROW LEVEL SECURITY;
        ALTER TABLE workspaces FORCE ROW LEVEL SECURITY;
        CREATE POLICY tenant_isolation ON workspaces USING
          (id = NULLIF(current_setting('app.workspace_id',true),'')::uuid)
          WITH CHECK (id = NULLIF(current_setting('app.workspace_id',true),'')::uuid);

        CREATE FUNCTION my_memberships() RETURNS TABLE (
          workspace_id uuid, user_id uuid, role workspace_role, slug citext, name text
        ) LANGUAGE sql SECURITY DEFINER SET search_path=datalift,public AS $$
          SELECT m.workspace_id,m.user_id,m.role,w.slug,w.name
          FROM workspace_members m JOIN workspaces w ON w.id=m.workspace_id
          WHERE m.user_id=NULLIF(current_setting('app.user_id',true),'')::uuid
            AND w.deleted_at IS NULL
        $$;
        REVOKE ALL ON FUNCTION my_memberships() FROM PUBLIC;
        CREATE FUNCTION resource_workspace(resource_type text, resource_id uuid) RETURNS uuid
        LANGUAGE plpgsql SECURITY DEFINER SET search_path=datalift,public AS $$
        DECLARE result uuid;
        BEGIN
          IF resource_type <> ALL(ARRAY['projects','assets','jobs','plans','images',
            'review_items','exports','gap_recommendations']) THEN RETURN NULL; END IF;
          EXECUTE format('SELECT r.workspace_id FROM %I r JOIN workspace_members m
            ON m.workspace_id=r.workspace_id WHERE r.id=$1 AND m.user_id=$2',resource_type)
            INTO result USING resource_id,
              NULLIF(current_setting('app.user_id',true),'')::uuid;
          RETURN result;
        END $$;
        REVOKE ALL ON FUNCTION resource_workspace(text,uuid) FROM PUBLIC;
        GRANT USAGE ON SCHEMA datalift TO datalift_app;
        GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA datalift TO datalift_app;
        GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA datalift TO datalift_app;
        GRANT EXECUTE ON FUNCTION my_memberships() TO datalift_app;
        GRANT EXECUTE ON FUNCTION resource_workspace(text,uuid) TO datalift_app;
        CREATE FUNCTION unpublished_tasks() RETURNS SETOF task_outbox
        LANGUAGE sql SECURITY DEFINER SET search_path=datalift,public AS $$
          SELECT * FROM task_outbox WHERE published_at IS NULL ORDER BY created_at LIMIT 100
        $$;
        REVOKE ALL ON FUNCTION unpublished_tasks() FROM PUBLIC;
        GRANT EXECUTE ON FUNCTION unpublished_tasks() TO datalift_app;
    """,
        prepare=False,
    )
    # Direct access to child partitions must also obey tenant isolation.
    connection.execute(
        """
        DO $$ DECLARE t record; BEGIN
          FOR t IN SELECT c.relname FROM pg_inherits i JOIN pg_class c ON c.oid=i.inhrelid
            JOIN pg_namespace ns ON ns.oid=c.relnamespace
            WHERE ns.nspname='datalift' AND c.relkind='r'
          LOOP EXECUTE format('REVOKE ALL ON %I FROM datalift_app',t.relname); END LOOP;
        END $$;
    """,
        prepare=False,
    )
    names = [
        ("V01", "Format integrity", "hard"),
        ("V02", "Exact duplicate", "hard"),
        ("V03", "Near duplicate", "soft"),
        ("V04", "Outside-mask unchanged", "hard"),
        ("V05", "Edit strength", "soft"),
        ("V06", "Crop class match", "soft"),
        ("V07", "Detector agreement", "soft"),
        ("V08", "Box plausibility", "soft"),
        ("V09", "Global domain gap", "soft"),
        ("V10", "Crop domain gap", "soft"),
        ("V11", "Diversity/coverage", "soft"),
        ("V12", "Label geometry", "hard"),
        ("V13", "Provenance consistency", "hard"),
        ("V14", "Content safety", "hard"),
    ]
    for check, name, severity in names:
        connection.execute(
            "INSERT INTO verifier_checks(id,name,description,severity_default) "
            "VALUES (%s,%s,%s,%s)",
            (check, name, name, severity),
        )
    adapters = [
        ("procedural_cv", "generator", '{"modes":["edit","composite","vary"]}', True),
        ("diffusers_inpaint", "generator", '{"modes":["edit"]}', False),
        ("diffusers_t2i", "generator", '{"modes":["create"]}', False),
        ("api_image_edit", "generator", '{"modes":["create","edit"]}', False),
        ("open_vocab_detector", "labeler", '{"outputs":["bbox"]}', False),
        ("segmenter", "labeler", '{"outputs":["mask"]}', False),
        ("crosscheck_detector", "labeler", '{"outputs":["bbox","classification"]}', False),
        ("dinov2_small", "embedder", '{"scope":["global","crop"]}', False),
        ("clip_b32", "embedder", '{"scope":["global","crop"],"text_aligned":true}', False),
    ]
    for identifier, kind, capabilities, enabled in adapters:
        connection.execute(
            """INSERT INTO adapters(id,kind,name,version,capabilities,cost_model,enabled)
               VALUES (%s,%s,%s,'1',%s::jsonb,
               '{"credits_per_unit":1,"seconds_per_unit":2,"accept_rate":0.65}',%s)""",
            (identifier, kind, identifier.replace("_", " "), capabilities, enabled),
        )
    connection.execute("""
        INSERT INTO embedding_models(id,family,dim,text_aligned,enabled)
        VALUES ('dinov2_small@1','dinov2',384,false,false),
               ('clip_b32@1','clip',512,true,false);
    """)


def downgrade():
    op.execute("DROP SCHEMA datalift CASCADE")
