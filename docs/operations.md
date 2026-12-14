# Local operations and validation boundaries

The backend, worker and frontend reuse the existing Compose stack. Keep the GPU
relay/tunnel and enrollment files unchanged when deploying ordinary application fixes.
Apply migrations before starting code that uses the new tables. Back up application
data before a production migration; scratch checks do not certify a production restore.

`GET /healthz` is liveness. `GET /readyz` checks PostgreSQL schema access, Redis and
the object bucket and returns 503 when a core dependency fails. GPU/model readiness
is separate: planning can work while a notebook is offline. An administrator can read
`GET /api/v1/workspaces/{wid}/operations` for tenant-scoped queue, job, inference,
worker and verifier measurements. Unknown inference costs remain unknown.

## Model features

December4 deployment is at0017; final isolated suite322 passed/2 live skipped and
deployed browser smoke1 passed. Worker preparation now embeds the exact source hash;
refresh the stopped notebook when worker code changes. Unknown old implementations
remain compatible for unpinned generation but cannot grant current quality releases.

Limits: `FABLIS_API_REQUESTS_PER_USER_PER_MINUTE=600`,
`FABLIS_UPLOAD_REQUESTS_PER_USER_PER_MINUTE=120`,
`FABLIS_PLAN_CREATIONS_PER_WORKSPACE_PER_HOUR=20`,
`FABLIS_MAX_CONCURRENT_COMPUTE_JOBS=5`. Responses include429/Retry-After. GPU control
traffic is excluded from browser/user limits. Plan quota counts durable outbox requests.
Cache index is bounded24h/256 entries per tenant; immutable input/model/code/policy
keys and byte checks are mandatory. Hits charge zero processing credits; verification
and review still apply. Index cleanup never deletes user objects.

`GET /workspaces/{wid}/metrics/prometheus` is a protected tenant snapshot. Logs omit
query values. `uv run python tools/storage_audit.py --workspace-id UUID` only reports
old unreferenced candidates and never deletes. Private synthetic recovery artifacts:
`.local/backups/object-audit-20261204`; pre-migration app DB: `pre0017-20261204`.
Neither establishes population quality, full recovery time or object consistency.

- Existing t2i/img2img/inpaint worker operations remain compatible with protocol 2.
- Backend `FABLIS_GPU_ADVANCED_ENABLED=true` enables discovery of advanced worker
  operations. The notebook independently opts in with `FABLIS_ENABLE_IP_ADAPTER`
  and/or `FABLIS_ENABLE_CONTROLNET`. ControlNet requires OpenCV in the notebook.
  These flags are false by default. No notebook was started for these changes.
- Root Compose `FABLIS_LOCALIZATION_ENABLED=true` enables the CPU annotation API.
  `FABLIS_INDEPENDENT_DETECTOR=true` additionally opts into OWLv2. An administrator
  must explicitly warm models using `/workspaces/{wid}/annotations/warmup` with
  `acknowledge_experimental=true`. Downloads consume CPU RAM/disk and can be slow.
- Grounding DINO assigns classes/boxes; SAM predicts masks from those boxes. OWLv2
  is a distinct optional comparison model. Missing comparison is review, not agreement.
- New workers pin immutable base/auxiliary repository revisions and report them.
  Old workers remain usable for existing unpinned operations. A task pinned by a
  quality review cannot be claimed/completed using a different declared revision.

Experimental full runs require current, expiring human quality-review records plus a
reviewed current preview. `POST /workspaces/{wid}/quality-reviews` requires complete
finished cohorts, at least 30 reviewed artifacts, original checksums, current pipeline
and model versions, explicit rubric/threshold/license declarations, and passing hard
evidence for positive judgments. Spatial releases also compare historical detector
labels against current human-corrected geometry/masks. These releases permit manual
review workflows; they do not calibrate auto-acceptance or certify unseen domains.
Deleting a review revokes it. Model/compiler/check changes invalidate its signature.

`GET /jobs/{jid}/audit-sample` samples actual attempts, including rejected images.
Blinded mode hides system decisions. Download the artifacts before completing an
independent review. `uv run python tools/evaluate_quality.py REVIEW.json --artifacts
ARTIFACT_DIRECTORY --output NEW_REPORT.json` checks actual hashes and reports sample
uncertainty; it never invokes inference or publishes a quality release automatically.

## Backup and isolated restore

Run from `backend`, with Docker available:

```powershell
uv run python tools/backup.py backup --database fablis --directory D:/Projects/Fablis/.local/backups/NEW_NAME --include-objects
uv run python tools/backup.py restore --database fablis_restore_NEW_NAME --directory D:/Projects/Fablis/.local/backups/NEW_NAME --bucket fablis-restore-NEW-NAME
```

Use lowercase database/bucket names. Backup directories must be new and inside
`.local/backups`. Restores create a **new** database and, for object backups, a **new**
bucket; the tool refuses an existing target and never drops application data. It checks
dump/object hashes before restore and verifies restored object bytes. Quiesce writers,
outbox dispatch and cleanup for cross-service consistency. Keep backups private and
encrypted according to the deployment's storage policy; do not publish them.

Schema-only scratch backup and restore have been exercised. Full application data,
object consistency, credentials/RLS, recovery time and disaster recovery still require
a separate representative recovery drill. Restored scratch resources are retained for
inspection; no automatic recursive deletion is performed.

## Optional sign-in and invitations

OAuth remains disabled unless both `FABLIS_OAUTH_GOOGLE_CLIENT_ID`/`CLIENT_SECRET`
or `FABLIS_OAUTH_GITHUB_CLIENT_ID`/`CLIENT_SECRET` are configured server-side. Use the
matching `/api/v1/auth/oauth/{provider}/callback` URL on the configured application
origin. State, PKCE, nonce, signature/audience/issuer and verified email are checked.
Provider access tokens are not stored. A verified existing account can be reused;
unverified or inactive local accounts are not silently merged. Live provider callbacks
have not been exercised. Configure access logging to redact OAuth callback query values.

Invitations reuse the existing workspace schema. Only admins/owners invite; ownership
uses the existing member-role flow. Tokens are hashed, email-bound, expiring and
single use. Existing members retain their role on invitation acceptance. The UI uses
the development mail inbox; SMTP delivery outside development needs deployment setup.

Staging/production rejects development JWT/storage/database credentials, insecure
cookies/origins and the development GPU relay. No production certification is implied.
