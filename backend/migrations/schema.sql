CREATE SCHEMA IF NOT EXISTS datalift;
SET search_path TO datalift, public;

CREATE EXTENSION IF NOT EXISTS citext;
CREATE EXTENSION IF NOT EXISTS pg_trgm;

CREATE OR REPLACE FUNCTION set_updated_at() RETURNS trigger AS $$
BEGIN NEW.updated_at = now(); RETURN NEW; END;
$$ LANGUAGE plpgsql;


CREATE TYPE workspace_role      AS ENUM ('owner','admin','editor','viewer');
CREATE TYPE asset_role          AS ENUM ('reference','background','cutout','real_sample');
CREATE TYPE job_state           AS ENUM ('draft','planning','needs_input','plan_ready',
                                         'preview_running','preview_ready','queued','running',
                                         'awaiting_checkpoint','paused_budget','finalizing',
                                         'completed','failed','cancelled','expired');
CREATE TYPE plan_status         AS ENUM ('proposed','superseded','approved','rejected','expired');
CREATE TYPE stage_type          AS ENUM ('create','edit','composite','vary');
CREATE TYPE run_kind            AS ENUM ('preview','full');
CREATE TYPE stage_run_status    AS ENUM ('pending','running','awaiting_checkpoint','completed',
                                         'completed_partial','failed','cancelled','skipped');
CREATE TYPE shard_status        AS ENUM ('pending','running','succeeded','failed','cancelled');
CREATE TYPE image_origin        AS ENUM ('reference','generated');
CREATE TYPE image_status        AS ENUM ('pending','accepted','rejected','review','superseded');
CREATE TYPE label_type          AS ENUM ('classification','bbox','mask');
CREATE TYPE label_source        AS ENUM ('edit_mask','composite_placement','detector','human');
CREATE TYPE check_outcome       AS ENUM ('pass','warn','fail','skip','error');
CREATE TYPE decision_value      AS ENUM ('accepted','rejected','review');
CREATE TYPE decision_actor      AS ENUM ('system','user');
CREATE TYPE review_reason       AS ENUM ('grey_zone','detector_disagreement','label_low_confidence',
                                         'user_flagged','audit_sample');
CREATE TYPE review_status       AS ENUM ('open','resolved');
CREATE TYPE approval_kind       AS ENUM ('plan','preview','checkpoint','budget_increase');
CREATE TYPE ledger_entry_type   AS ENUM ('grant','purchase','hold','release','debit','refund','adjustment');
CREATE TYPE adapter_kind        AS ENUM ('generator','labeler','embedder','verifier','llm');
CREATE TYPE export_format       AS ENUM ('yolo','coco','imagefolder');
CREATE TYPE export_status       AS ENUM ('pending','running','ready','failed','expired');
CREATE TYPE delivery_status     AS ENUM ('pending','succeeded','failed');
CREATE TYPE quality_level       AS ENUM ('fast','balanced','strict');


CREATE TABLE users (
  id               uuid PRIMARY KEY,
  email            citext NOT NULL,
  email_verified_at timestamptz,
  password_hash    text,                         -- null for OAuth-only accounts (Argon2id)
  display_name     text NOT NULL,
  avatar_url       text,
  locale           text NOT NULL DEFAULT 'en',
  status           text NOT NULL DEFAULT 'active',
  last_login_at    timestamptz,
  created_at       timestamptz NOT NULL DEFAULT now(),
  updated_at       timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT ux_users_email UNIQUE (email),
  CONSTRAINT ck_users_status CHECK (status IN ('active','disabled'))
);

CREATE TABLE oauth_identities (
  id               uuid PRIMARY KEY,
  user_id          uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  provider         text NOT NULL,                -- 'google','github',…
  provider_user_id text NOT NULL,
  created_at       timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT ux_oauth_provider_user UNIQUE (provider, provider_user_id)
);
CREATE INDEX ix_oauth_identities_user ON oauth_identities(user_id);

-- Refresh-token sessions (rotating; reuse of a rotated token revokes the family)
CREATE TABLE sessions (
  id           uuid PRIMARY KEY,
  user_id      uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  family_id    uuid NOT NULL,
  token_hash   bytea NOT NULL,
  replaced_by  uuid REFERENCES sessions(id),
  user_agent   text,
  ip           inet,
  created_at   timestamptz NOT NULL DEFAULT now(),
  expires_at   timestamptz NOT NULL,
  revoked_at   timestamptz,
  CONSTRAINT ux_sessions_token UNIQUE (token_hash)
);
CREATE INDEX ix_sessions_user ON sessions(user_id) WHERE revoked_at IS NULL;
CREATE INDEX ix_sessions_family ON sessions(family_id);

CREATE TABLE workspaces (
  id          uuid PRIMARY KEY,
  name        text NOT NULL,
  slug        citext NOT NULL,
  settings    jsonb NOT NULL DEFAULT '{}'::jsonb,   -- review_enabled, approval_requires_admin, thresholds overrides…
  created_by  uuid NOT NULL REFERENCES users(id),
  created_at  timestamptz NOT NULL DEFAULT now(),
  updated_at  timestamptz NOT NULL DEFAULT now(),
  deleted_at  timestamptz,
  CONSTRAINT ux_workspaces_slug UNIQUE (slug)
);

CREATE TABLE workspace_members (
  workspace_id uuid NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
  user_id      uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  role         workspace_role NOT NULL,
  invited_by   uuid REFERENCES users(id),
  created_at   timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (workspace_id, user_id)
);
CREATE INDEX ix_workspace_members_user ON workspace_members(user_id);

CREATE TABLE workspace_invitations (
  id           uuid PRIMARY KEY,
  workspace_id uuid NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
  email        citext NOT NULL,
  role         workspace_role NOT NULL,
  token_hash   bytea NOT NULL,
  invited_by   uuid NOT NULL REFERENCES users(id),
  expires_at   timestamptz NOT NULL,
  accepted_at  timestamptz,
  created_at   timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT ux_invitation_token UNIQUE (token_hash)
);
CREATE INDEX ix_invitations_workspace_email ON workspace_invitations(workspace_id, email);

CREATE TABLE api_keys (
  id           uuid PRIMARY KEY,
  workspace_id uuid NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
  name         text NOT NULL,
  key_prefix   text NOT NULL,                  -- shown in UI (e.g. dl_live_ab12)
  key_hash     bytea NOT NULL,
  scopes       text[] NOT NULL,
  created_by   uuid NOT NULL REFERENCES users(id),
  last_used_at timestamptz,
  expires_at   timestamptz,
  revoked_at   timestamptz,
  created_at   timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT ux_api_keys_hash UNIQUE (key_hash)
);
CREATE INDEX ix_api_keys_workspace ON api_keys(workspace_id) WHERE revoked_at IS NULL;


CREATE TABLE projects (
  id           uuid PRIMARY KEY,
  workspace_id uuid NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
  name         text NOT NULL,
  description  text,
  created_by   uuid NOT NULL REFERENCES users(id),
  archived_at  timestamptz,
  created_at   timestamptz NOT NULL DEFAULT now(),
  updated_at   timestamptz NOT NULL DEFAULT now(),
  deleted_at   timestamptz
);
CREATE INDEX ix_projects_workspace ON projects(workspace_id) WHERE deleted_at IS NULL;
CREATE INDEX ix_projects_name_trgm ON projects USING gin (name gin_trgm_ops);

CREATE TABLE assets (
  id                uuid PRIMARY KEY,
  workspace_id      uuid NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
  project_id        uuid NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
  role              asset_role NOT NULL DEFAULT 'reference',
  status            text NOT NULL DEFAULT 'uploading',   -- uploading | ready | rejected
  storage_key       text NOT NULL,
  thumb_key         text,
  original_filename text NOT NULL,
  mime_type         text NOT NULL,
  byte_size         bigint NOT NULL,
  width             integer,
  height            integer,
  sha256            bytea,
  phash             bigint,
  exif_stripped     boolean NOT NULL DEFAULT false,
  privacy_flags     jsonb NOT NULL DEFAULT '{}'::jsonb,  -- {"faces":2,"plates":1,"rights_confirmed":true}
  rejection_reason  text,
  created_by        uuid NOT NULL REFERENCES users(id),
  created_at        timestamptz NOT NULL DEFAULT now(),
  deleted_at        timestamptz,
  CONSTRAINT ck_assets_status CHECK (status IN ('uploading','ready','rejected')),
  CONSTRAINT ck_assets_size   CHECK (byte_size > 0)
);
CREATE INDEX ix_assets_project ON assets(project_id) WHERE deleted_at IS NULL;
CREATE INDEX ix_assets_sha ON assets(workspace_id, sha256);


CREATE TABLE jobs (
  id                  uuid PRIMARY KEY,
  workspace_id        uuid NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
  project_id          uuid NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
  created_by          uuid NOT NULL REFERENCES users(id),
  title               text NOT NULL,
  prompt              text NOT NULL,
  state               job_state NOT NULL DEFAULT 'draft',
  state_changed_at    timestamptz NOT NULL DEFAULT now(),
  quality_level       quality_level NOT NULL DEFAULT 'balanced',
  target_count        integer,                              -- accepted target (items or images, per plan)
  current_plan_id     uuid,                                 -- FK added after plans
  approved_plan_id    uuid,                                 -- FK added after plans
  stage_cursor        integer NOT NULL DEFAULT 0,           -- next stage to run
  budget_cap_credits  numeric(14,4),
  credits_held        numeric(14,4) NOT NULL DEFAULT 0,
  credits_spent       numeric(14,4) NOT NULL DEFAULT 0,
  plan_expires_at     timestamptz,
  parent_job_id       uuid REFERENCES jobs(id),             -- follow-up jobs from gap reports
  error               jsonb,                                -- {code, message, stage_index?}
  created_at          timestamptz NOT NULL DEFAULT now(),
  updated_at          timestamptz NOT NULL DEFAULT now(),
  completed_at        timestamptz,
  deleted_at          timestamptz,
  CONSTRAINT ck_jobs_credits CHECK (credits_held >= 0 AND credits_spent >= 0)
);
CREATE INDEX ix_jobs_workspace_state ON jobs(workspace_id, state) WHERE deleted_at IS NULL;
CREATE INDEX ix_jobs_project_created ON jobs(project_id, created_at DESC) WHERE deleted_at IS NULL;
CREATE INDEX ix_jobs_expiry ON jobs(plan_expires_at) WHERE state IN ('plan_ready','preview_ready','needs_input');
CREATE INDEX ix_jobs_title_trgm ON jobs USING gin (title gin_trgm_ops);

CREATE TABLE job_assets (
  job_id    uuid NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
  asset_id  uuid NOT NULL REFERENCES assets(id) ON DELETE RESTRICT,
  role      asset_role NOT NULL,
  PRIMARY KEY (job_id, asset_id)
);
CREATE INDEX ix_job_assets_asset ON job_assets(asset_id);

CREATE TABLE job_classes (
  id          uuid PRIMARY KEY,
  workspace_id uuid NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
  job_id      uuid NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
  name        text NOT NULL,
  kind        text NOT NULL,                                -- 'object' | 'defect'
  description text,
  color       text,                                         -- hex, for UI overlays
  position    smallint NOT NULL DEFAULT 0,                  -- class index used in exports
  CONSTRAINT ux_job_classes_name UNIQUE (job_id, name),
  CONSTRAINT ux_job_classes_pos  UNIQUE (job_id, position),
  CONSTRAINT ck_job_classes_kind CHECK (kind IN ('object','defect'))
);

-- Logical items (e.g., one car) that own multiple views
CREATE TABLE job_items (
  id           uuid PRIMARY KEY,
  workspace_id uuid NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
  job_id       uuid NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
  external_key text,                                        -- user's own id/folder name
  attributes   jsonb NOT NULL DEFAULT '{}'::jsonb,          -- per-view damage assignment, split assignment
  split        text,                                        -- 'train'|'val'|'test' (assigned at export)
  created_at   timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT ck_job_items_split CHECK (split IS NULL OR split IN ('train','val','test'))
);
CREATE INDEX ix_job_items_job ON job_items(job_id);

CREATE TABLE job_state_events (
  id           bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  workspace_id uuid NOT NULL,
  job_id       uuid NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
  from_state   job_state,
  to_state     job_state NOT NULL,
  actor        text NOT NULL,                               -- 'system' | 'user:<uuid>' | 'api_key:<uuid>'
  reason       text,
  payload      jsonb NOT NULL DEFAULT '{}'::jsonb,
  created_at   timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX ix_job_state_events_job ON job_state_events(job_id, id);

CREATE TABLE plans (
  id              uuid PRIMARY KEY,
  workspace_id    uuid NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
  job_id          uuid NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
  version         integer NOT NULL,
  status          plan_status NOT NULL DEFAULT 'proposed',
  schema_version  text NOT NULL DEFAULT '1.0',
  task_spec       jsonb NOT NULL,                           -- backend.md §7.1
  understanding   jsonb NOT NULL,
  feasibility     jsonb NOT NULL,                           -- {rating, score, reasons[]}
  estimates       jsonb NOT NULL,                           -- ranges + confidence + basis
  risks           jsonb NOT NULL DEFAULT '[]'::jsonb,
  questions       jsonb NOT NULL DEFAULT '[]'::jsonb,
  assumptions     jsonb NOT NULL DEFAULT '[]'::jsonb,
  answers         jsonb NOT NULL DEFAULT '{}'::jsonb,       -- user answers keyed by question id
  diff_from_prev  jsonb,
  parent_plan_id  uuid REFERENCES plans(id),
  created_by      text NOT NULL DEFAULT 'planner',          -- 'planner' | 'user:<uuid>'
  expires_at      timestamptz NOT NULL,
  created_at      timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT ux_plans_job_version UNIQUE (job_id, version)
);
CREATE INDEX ix_plans_job ON plans(job_id, version DESC);

ALTER TABLE jobs
  ADD CONSTRAINT fk_jobs_current_plan  FOREIGN KEY (current_plan_id)  REFERENCES plans(id) DEFERRABLE INITIALLY DEFERRED,
  ADD CONSTRAINT fk_jobs_approved_plan FOREIGN KEY (approved_plan_id) REFERENCES plans(id) DEFERRABLE INITIALLY DEFERRED;

CREATE TABLE plan_stages (
  id               uuid PRIMARY KEY,
  workspace_id     uuid NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
  plan_id          uuid NOT NULL REFERENCES plans(id) ON DELETE CASCADE,
  stage_index      integer NOT NULL,
  type             stage_type NOT NULL,
  name             text NOT NULL,
  adapter_id       text NOT NULL,                           -- references adapters.id (soft ref: versions evolve)
  params           jsonb NOT NULL DEFAULT '{}'::jsonb,
  input_from       text NOT NULL DEFAULT 'references',      -- 'references' or stage index as text
  target_outputs   integer NOT NULL,
  checkpoint_after boolean NOT NULL DEFAULT false,
  gates            jsonb NOT NULL DEFAULT '{}'::jsonb,      -- {min_accept_rate}
  CONSTRAINT ux_plan_stages_idx UNIQUE (plan_id, stage_index),
  CONSTRAINT ck_plan_stages_target CHECK (target_outputs > 0)
);

CREATE TABLE plan_approvals (
  id                 uuid PRIMARY KEY,
  workspace_id       uuid NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
  job_id             uuid NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
  plan_id            uuid NOT NULL REFERENCES plans(id) ON DELETE CASCADE,
  kind               approval_kind NOT NULL,
  stage_index        integer,                               -- for checkpoint approvals
  decision           text NOT NULL,                         -- 'approved' | 'rejected'
  decided_by         uuid NOT NULL REFERENCES users(id),
  budget_cap_credits numeric(14,4),
  acknowledged_poor_feasibility boolean NOT NULL DEFAULT false,
  note               text,
  created_at         timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT ck_plan_approvals_decision CHECK (decision IN ('approved','rejected'))
);
CREATE INDEX ix_plan_approvals_job ON plan_approvals(job_id, created_at);

CREATE TABLE planner_calls (
  id                 uuid PRIMARY KEY,
  workspace_id       uuid NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
  job_id             uuid NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
  plan_id            uuid REFERENCES plans(id) ON DELETE SET NULL,
  purpose            text NOT NULL,                         -- plan | revise | feasibility | questions
  provider           text NOT NULL,
  model              text NOT NULL,
  request_hash       bytea NOT NULL,
  prompt_tokens      integer,
  completion_tokens  integer,
  latency_ms         integer,
  cost_usd           numeric(10,6),
  status             text NOT NULL,                         -- ok | invalid_output | error | policy_blocked
  error              text,
  created_at         timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX ix_planner_calls_job ON planner_calls(job_id, created_at);


CREATE TABLE stage_runs (
  id                uuid PRIMARY KEY,
  workspace_id      uuid NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
  job_id            uuid NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
  plan_stage_id     uuid NOT NULL REFERENCES plan_stages(id),
  stage_index       integer NOT NULL,
  run_kind          run_kind NOT NULL,
  status            stage_run_status NOT NULL DEFAULT 'pending',
  target_outputs    integer NOT NULL,
  candidates_planned integer NOT NULL DEFAULT 0,
  candidates_cap    integer NOT NULL DEFAULT 0,
  generated_count   integer NOT NULL DEFAULT 0,
  accepted_count    integer NOT NULL DEFAULT 0,
  rejected_count    integer NOT NULL DEFAULT 0,
  review_count      integer NOT NULL DEFAULT 0,
  credits_spent     numeric(14,4) NOT NULL DEFAULT 0,
  cache_hits        integer NOT NULL DEFAULT 0,
  gate_result       jsonb,                                  -- {passed, accept_rate, threshold}
  error             jsonb,
  started_at        timestamptz,
  finished_at       timestamptz,
  created_at        timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT ux_stage_runs UNIQUE (job_id, stage_index, run_kind)
);
CREATE INDEX ix_stage_runs_job ON stage_runs(job_id, stage_index);

CREATE TABLE shard_tasks (
  id             uuid PRIMARY KEY,
  workspace_id   uuid NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
  stage_run_id   uuid NOT NULL REFERENCES stage_runs(id) ON DELETE CASCADE,
  shard_index    integer NOT NULL,
  status         shard_status NOT NULL DEFAULT 'pending',
  attempts       smallint NOT NULL DEFAULT 0,
  celery_task_id text,
  cache_key      text,                                      -- sha256 hex (backend.md §10.2)
  input_ref      jsonb NOT NULL DEFAULT '{}'::jsonb,        -- image ids / seeds / params digest
  error          jsonb,
  started_at     timestamptz,
  finished_at    timestamptz,
  CONSTRAINT ux_shard_tasks UNIQUE (stage_run_id, shard_index)
);
CREATE INDEX ix_shard_tasks_status ON shard_tasks(stage_run_id, status);
CREATE INDEX ix_shard_tasks_cache ON shard_tasks(cache_key);

CREATE TABLE job_metrics (                                  -- run-monitor time series (retain 90 days)
  ts            timestamptz NOT NULL,
  workspace_id  uuid NOT NULL,
  job_id        uuid NOT NULL,
  metric        text NOT NULL,                              -- generated, accepted, credits_spent, queue_depth…
  value         double precision NOT NULL,
  labels        jsonb NOT NULL DEFAULT '{}'::jsonb,
  PRIMARY KEY (job_id, metric, ts)
) PARTITION BY RANGE (ts);
-- Monthly partitions created by the maintenance job (pg_partman or custom).


CREATE TABLE images (
  id                uuid PRIMARY KEY,
  workspace_id      uuid NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
  job_id            uuid NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
  stage_run_id      uuid REFERENCES stage_runs(id) ON DELETE SET NULL,
  origin            image_origin NOT NULL,
  asset_id          uuid REFERENCES assets(id),             -- set when origin = 'reference'
  parent_image_id   uuid REFERENCES images(id),             -- provenance chain (edit/vary/chain)
  item_id           uuid REFERENCES job_items(id),
  view_name         text,                                   -- 'front','rear','left','right',…
  storage_key       text NOT NULL,
  thumb_key         text,
  mask_key          text,                                   -- edit mask used to produce this image
  width             integer NOT NULL,
  height            integer NOT NULL,
  mime_type         text NOT NULL DEFAULT 'image/png',
  byte_size         bigint NOT NULL,
  sha256            bytea NOT NULL,
  phash             bigint,
  seed              bigint,
  adapter_id        text,
  adapter_version   text,
  prompt            text,
  params            jsonb NOT NULL DEFAULT '{}'::jsonb,
  is_synthetic      boolean NOT NULL DEFAULT true,
  is_preview        boolean NOT NULL DEFAULT false,
  status            image_status NOT NULL DEFAULT 'pending',
  quality_score     real,
  decision_reason   text,
  storage_purged_at timestamptz,                            -- file removed by retention job; row kept
  created_at        timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT ck_images_dims  CHECK (width > 0 AND height > 0),
  CONSTRAINT ck_images_score CHECK (quality_score IS NULL OR (quality_score BETWEEN 0 AND 1)),
  CONSTRAINT ck_images_ref   CHECK ((origin = 'reference') = (asset_id IS NOT NULL)),
  CONSTRAINT ck_images_synth CHECK (origin = 'generated' OR is_synthetic = false)
);
CREATE INDEX ix_images_job_status    ON images(job_id, status, created_at DESC);
CREATE INDEX ix_images_job_score     ON images(job_id, quality_score DESC) WHERE status IN ('accepted','review');
CREATE INDEX ix_images_stage_run     ON images(stage_run_id);
CREATE INDEX ix_images_item          ON images(item_id, view_name);
CREATE INDEX ix_images_parent        ON images(parent_image_id);
CREATE INDEX ix_images_job_sha       ON images(job_id, sha256);
CREATE INDEX ix_images_phash         ON images(job_id, phash);
CREATE INDEX ix_images_purge         ON images(created_at) WHERE status = 'rejected' AND storage_purged_at IS NULL;

CREATE TABLE labels (
  id              uuid PRIMARY KEY,
  workspace_id    uuid NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
  job_id          uuid NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
  image_id        uuid NOT NULL REFERENCES images(id) ON DELETE CASCADE,
  class_id        uuid NOT NULL REFERENCES job_classes(id),
  type            label_type NOT NULL,
  bbox_x          real, bbox_y real, bbox_w real, bbox_h real,    -- normalized 0..1
  mask_key        text,
  mask_area_ratio real,
  confidence      real,
  source          label_source NOT NULL,
  version         integer NOT NULL DEFAULT 1,
  is_current      boolean NOT NULL DEFAULT true,
  created_by      uuid REFERENCES users(id),                      -- set for human edits
  created_at      timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT ck_labels_bbox CHECK (
    type <> 'bbox' OR (
      bbox_x BETWEEN 0 AND 1 AND bbox_y BETWEEN 0 AND 1 AND
      bbox_w > 0 AND bbox_h > 0 AND bbox_x + bbox_w <= 1.0001 AND bbox_y + bbox_h <= 1.0001)),
  CONSTRAINT ck_labels_mask CHECK (type <> 'mask' OR mask_key IS NOT NULL),
  CONSTRAINT ck_labels_conf CHECK (confidence IS NULL OR confidence BETWEEN 0 AND 1)
);
CREATE INDEX ix_labels_image ON labels(image_id) WHERE is_current;
CREATE INDEX ix_labels_job_class ON labels(job_id, class_id) WHERE is_current;

-- Embeddings live in object storage shards (.npy); the DB maps image → shard row.
CREATE TABLE embedding_models (
  id            text PRIMARY KEY,                           -- e.g. 'dinov2_small@1'
  family        text NOT NULL,
  dim           integer NOT NULL,
  text_aligned  boolean NOT NULL DEFAULT false,
  license       text,
  enabled       boolean NOT NULL DEFAULT true,
  created_at    timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE image_embeddings (
  image_id    uuid NOT NULL REFERENCES images(id) ON DELETE CASCADE,
  model_id    text NOT NULL REFERENCES embedding_models(id),
  scope       text NOT NULL,                                -- 'global' | 'crop'
  job_id      uuid NOT NULL,
  workspace_id uuid NOT NULL,
  shard_key   text NOT NULL,
  row_offset  integer NOT NULL,
  created_at  timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (image_id, model_id, scope),
  CONSTRAINT ck_image_embeddings_scope CHECK (scope IN ('global','crop'))
);
CREATE INDEX ix_image_embeddings_job ON image_embeddings(job_id, model_id, scope);

CREATE TABLE verifier_checks (
  id               text PRIMARY KEY,                        -- 'V01'…'V14'
  name             text NOT NULL,
  description      text NOT NULL,
  severity_default text NOT NULL,                           -- 'hard' | 'soft'
  weight_default   real NOT NULL DEFAULT 1.0,
  version          integer NOT NULL DEFAULT 1,
  enabled          boolean NOT NULL DEFAULT true,
  CONSTRAINT ck_verifier_severity CHECK (severity_default IN ('hard','soft'))
);

CREATE TABLE verification_results (
  id             bigint GENERATED ALWAYS AS IDENTITY,
  created_at     timestamptz NOT NULL DEFAULT now(),
  workspace_id   uuid NOT NULL,
  job_id         uuid NOT NULL,
  image_id       uuid NOT NULL,
  check_id       text NOT NULL REFERENCES verifier_checks(id),
  check_version  integer NOT NULL,
  outcome        check_outcome NOT NULL,
  score          real,
  details        jsonb NOT NULL DEFAULT '{}'::jsonb,        -- measured values, thresholds, model ids
  duration_ms    integer,
  PRIMARY KEY (id, created_at),
  CONSTRAINT ck_vr_score CHECK (score IS NULL OR score BETWEEN 0 AND 1)
) PARTITION BY RANGE (created_at);
CREATE INDEX ix_vr_image   ON verification_results(image_id);
CREATE INDEX ix_vr_job_chk ON verification_results(job_id, check_id, outcome);
-- Monthly partitions; no cross-table FK to images because partitioned tables in a high-write path
-- trade strict FK enforcement for insert speed. Integrity is enforced by the application and a nightly orphan check.

CREATE TABLE image_decisions (                              -- append-only decision history
  id            bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  workspace_id  uuid NOT NULL,
  job_id        uuid NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
  image_id      uuid NOT NULL REFERENCES images(id) ON DELETE CASCADE,
  decision      decision_value NOT NULL,
  actor         decision_actor NOT NULL,
  actor_user_id uuid REFERENCES users(id),
  score         real,
  reason        text,
  thresholds    jsonb,                                      -- policy snapshot used for system decisions
  created_at    timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT ck_image_decisions_actor CHECK ((actor = 'user') = (actor_user_id IS NOT NULL))
);
CREATE INDEX ix_image_decisions_image ON image_decisions(image_id, id DESC);
CREATE INDEX ix_image_decisions_job   ON image_decisions(job_id, actor, created_at);


CREATE TABLE review_items (
  id            uuid PRIMARY KEY,
  workspace_id  uuid NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
  job_id        uuid NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
  image_id      uuid NOT NULL REFERENCES images(id) ON DELETE CASCADE,
  reason        review_reason NOT NULL,
  priority      smallint NOT NULL DEFAULT 5,                -- 1 highest
  status        review_status NOT NULL DEFAULT 'open',
  assigned_to   uuid REFERENCES users(id),
  system_decision decision_value,                           -- hidden from reviewer for audit_sample items
  resolution    text,                                       -- 'accepted'|'rejected'|'relabeled'
  resolved_by   uuid REFERENCES users(id),
  resolved_at   timestamptz,
  created_at    timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT ck_review_resolution CHECK (resolution IS NULL OR resolution IN ('accepted','rejected','relabeled'))
);
CREATE UNIQUE INDEX ux_review_open_per_image ON review_items(image_id) WHERE status = 'open';
CREATE INDEX ix_review_queue ON review_items(job_id, priority, created_at) WHERE status = 'open';


CREATE TABLE job_reports (
  id              uuid PRIMARY KEY,
  workspace_id    uuid NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
  job_id          uuid NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
  version         integer NOT NULL,
  summary         jsonb NOT NULL,        -- totals, acceptance rate, spend
  funnel          jsonb NOT NULL,        -- per stage: generated → hard-pass → accepted/review/rejected
  class_balance   jsonb NOT NULL,
  coverage        jsonb NOT NULL,        -- class × variation matrix with counts/targets
  domain_gap      jsonb NOT NULL,        -- Fréchet distance, MMD, model ids
  diversity       jsonb NOT NULL,
  verifier_stats  jsonb NOT NULL,        -- per-check pass rates, top failure reasons
  audit_estimates jsonb,                 -- precision/recall estimates with intervals
  thresholds      jsonb NOT NULL,        -- policy + weights actually used
  created_at      timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT ux_job_reports UNIQUE (job_id, version)
);

CREATE TABLE gap_recommendations (
  id              uuid PRIMARY KEY,
  workspace_id    uuid NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
  job_id          uuid NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
  report_id       uuid NOT NULL REFERENCES job_reports(id) ON DELETE CASCADE,
  class_id        uuid REFERENCES job_classes(id),
  dimension       text NOT NULL,         -- 'lighting' | 'severity' | 'panel' | 'class_balance' | …
  value           text,
  suggested_count integer NOT NULL,
  rationale       text NOT NULL,
  status          text NOT NULL DEFAULT 'open',      -- open | spawned | dismissed
  spawned_job_id  uuid REFERENCES jobs(id),
  created_at      timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT ck_gap_status CHECK (status IN ('open','spawned','dismissed')),
  CONSTRAINT ck_gap_count  CHECK (suggested_count > 0)
);
CREATE INDEX ix_gap_job ON gap_recommendations(job_id, status);

CREATE TABLE exports (
  id            uuid PRIMARY KEY,
  workspace_id  uuid NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
  job_id        uuid NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
  format        export_format NOT NULL,
  config        jsonb NOT NULL,          -- splits, seed, include_review, class order
  status        export_status NOT NULL DEFAULT 'pending',
  storage_key   text,
  byte_size     bigint,
  image_count   integer,
  manifest      jsonb,                   -- provenance + versions (also written into the zip)
  error         text,
  requested_by  uuid NOT NULL REFERENCES users(id),
  created_at    timestamptz NOT NULL DEFAULT now(),
  ready_at      timestamptz,
  expires_at    timestamptz
);
CREATE INDEX ix_exports_job ON exports(job_id, created_at DESC);
CREATE INDEX ix_exports_expiry ON exports(expires_at) WHERE status = 'ready';


CREATE TABLE adapters (
  id            text PRIMARY KEY,                           -- 'procedural_cv','diffusers_inpaint',…
  kind          adapter_kind NOT NULL,
  name          text NOT NULL,
  version       text NOT NULL,
  capabilities  jsonb NOT NULL DEFAULT '{}'::jsonb,         -- modes, label outputs, limits
  cost_model    jsonb NOT NULL DEFAULT '{}'::jsonb,         -- {unit, credits_per_unit, seconds_per_unit}
  config_schema jsonb NOT NULL DEFAULT '{}'::jsonb,         -- JSON Schema for workspace config
  enabled       boolean NOT NULL DEFAULT true,
  created_at    timestamptz NOT NULL DEFAULT now(),
  updated_at    timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE workspace_adapter_configs (
  workspace_id uuid NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
  adapter_id   text NOT NULL REFERENCES adapters(id),
  enabled      boolean NOT NULL DEFAULT true,
  config       jsonb NOT NULL DEFAULT '{}'::jsonb,          -- non-secret settings only
  secret_ref   text,                                        -- pointer into secret manager, never the secret
  updated_at   timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (workspace_id, adapter_id)
);

CREATE TABLE artifact_cache (
  cache_key       text PRIMARY KEY,
  workspace_id    uuid NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,   -- cache never crosses tenants
  stage_type      stage_type NOT NULL,
  adapter_id      text NOT NULL,
  adapter_version text NOT NULL,
  output_ref      jsonb NOT NULL,                           -- object keys + seeds + metadata
  size_bytes      bigint NOT NULL DEFAULT 0,
  hit_count       integer NOT NULL DEFAULT 0,
  created_at      timestamptz NOT NULL DEFAULT now(),
  last_hit_at     timestamptz
);
CREATE INDEX ix_artifact_cache_workspace_lru ON artifact_cache(workspace_id, last_hit_at NULLS FIRST);


CREATE TABLE credit_ledger (                                -- append-only
  id            bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  workspace_id  uuid NOT NULL REFERENCES workspaces(id),
  entry_type    ledger_entry_type NOT NULL,
  amount        numeric(14,4) NOT NULL,                     -- signed: grants/purchases/releases/refunds +, holds/debits −
  balance_after numeric(14,4) NOT NULL,                     -- available balance (excludes held amounts)
  job_id        uuid REFERENCES jobs(id),
  stage_run_id  uuid REFERENCES stage_runs(id),
  shard_task_id uuid REFERENCES shard_tasks(id),
  description   text,
  created_at    timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT ck_ledger_nonzero CHECK (amount <> 0)
);
CREATE INDEX ix_ledger_workspace ON credit_ledger(workspace_id, id DESC);
CREATE INDEX ix_ledger_job ON credit_ledger(job_id);

CREATE OR REPLACE FUNCTION credit_ledger_immutable() RETURNS trigger AS $$
BEGIN RAISE EXCEPTION 'credit_ledger is append-only'; END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER trg_credit_ledger_no_update BEFORE UPDATE OR DELETE ON credit_ledger
  FOR EACH ROW EXECUTE FUNCTION credit_ledger_immutable();


CREATE TABLE webhook_endpoints (
  id            uuid PRIMARY KEY,
  workspace_id  uuid NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
  url           text NOT NULL,
  secret_ref    text NOT NULL,                              -- HMAC secret lives in the secret manager
  events        text[] NOT NULL,
  enabled       boolean NOT NULL DEFAULT true,
  created_by    uuid NOT NULL REFERENCES users(id),
  created_at    timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE webhook_deliveries (
  id               uuid PRIMARY KEY,
  workspace_id     uuid NOT NULL,
  endpoint_id      uuid NOT NULL REFERENCES webhook_endpoints(id) ON DELETE CASCADE,
  event_id         uuid NOT NULL,
  event_type       text NOT NULL,
  payload          jsonb NOT NULL,
  status           delivery_status NOT NULL DEFAULT 'pending',
  attempts         smallint NOT NULL DEFAULT 0,
  next_attempt_at  timestamptz,
  last_status_code integer,
  last_error       text,
  created_at       timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX ix_webhook_due ON webhook_deliveries(next_attempt_at) WHERE status = 'pending';

CREATE TABLE notifications (
  id           uuid PRIMARY KEY,
  workspace_id uuid NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
  user_id      uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  type         text NOT NULL,                               -- plan_ready, checkpoint, completed, failed, export_ready…
  job_id       uuid REFERENCES jobs(id) ON DELETE CASCADE,
  payload      jsonb NOT NULL DEFAULT '{}'::jsonb,
  read_at      timestamptz,
  created_at   timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX ix_notifications_user_unread ON notifications(user_id, created_at DESC) WHERE read_at IS NULL;

CREATE TABLE idempotency_keys (
  workspace_id    uuid NOT NULL,
  key             text NOT NULL,
  endpoint        text NOT NULL,
  request_hash    bytea NOT NULL,
  response_status integer,
  response_body   jsonb,
  created_at      timestamptz NOT NULL DEFAULT now(),
  expires_at      timestamptz NOT NULL,
  PRIMARY KEY (workspace_id, key, endpoint)
);
CREATE INDEX ix_idempotency_expiry ON idempotency_keys(expires_at);

CREATE TABLE audit_log (
  id               bigint GENERATED ALWAYS AS IDENTITY,
  created_at       timestamptz NOT NULL DEFAULT now(),
  workspace_id     uuid,
  actor_user_id    uuid,
  actor_api_key_id uuid,
  action           text NOT NULL,                           -- 'plan.approve','member.role_change','export.create',…
  target_type      text,
  target_id        uuid,
  metadata         jsonb NOT NULL DEFAULT '{}'::jsonb,
  ip               inet,
  PRIMARY KEY (id, created_at)
) PARTITION BY RANGE (created_at);
CREATE INDEX ix_audit_workspace ON audit_log(workspace_id, created_at DESC);

CREATE TABLE calibration_runs (
  id            uuid PRIMARY KEY,
  check_id      text REFERENCES verifier_checks(id),        -- null = overall decision policy
  check_version integer,
  dataset_ref   text NOT NULL,                              -- pointer to the labeled calibration set
  n_samples     integer NOT NULL,
  metrics       jsonb NOT NULL,                             -- AUC, precision/recall at thresholds, correlation with downstream results if supplied
  thresholds    jsonb NOT NULL,                             -- proposed weights and thresholds
  status        text NOT NULL DEFAULT 'draft',              -- draft | active | retired
  created_by    uuid REFERENCES users(id),
  created_at    timestamptz NOT NULL DEFAULT now(),
  activated_at  timestamptz,
  CONSTRAINT ck_calibration_status CHECK (status IN ('draft','active','retired'))
);
CREATE UNIQUE INDEX ux_calibration_one_active ON calibration_runs(COALESCE(check_id,'__policy__')) WHERE status = 'active';

