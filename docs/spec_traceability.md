# Original specification traceability

December4 final deltas supersede historical inventory below: generation caching is now
implemented in the existing artifact_cache with immutable code/model/input pins,
bounded retention, verified bytes, fresh verification and zero processing-credit hits.
Authenticated Redis and workspace plan/compute quotas plus sanitized state-transition
audit writes are implemented. PATCH /me is implemented and tested. Explorer cursor
pagination/reference annotation, measured report coverage/domain/diversity/funnel/audit
rendering and editable export splits/seed are implemented and browser-fixture tested.
Remaining batching, full audit/event/monitoring taxonomy, privacy scanning, full grid/
accessibility/performance and live calibration/recovery certification are still partial.
Authoritative final evidence:322 backend tests passed/2 live skipped; UI7 mocked and1
deployed auth/upload smoke passed. See implementation_status.md and HANDOFF_20261204.md.

Updated December 4, 2026. Sources: [backend specification](../backend.md),
[frontend specification](../frontend.md), and
[quality-first roadmap](../FABLIS_NEW_IMPLEMENTATION_PLAN.md).
The latest test/deployment evidence belongs in [implementation status](implementation_status.md).

This is a source audit. A route, database table or passing fixture does not establish
functional model inference, human quality, original-spec parity or production readiness.
`Implemented` below means executable source exists. `Partial` identifies a remaining
behavior or evidence requirement. `Schema only` means the original table is retained
but is not an implemented runtime subsystem. No GPU quality release is claimed.

## Backend sections

| Original section | Reused implementation and evidence surface | Remaining behavior or gate |
| --- | --- | --- |
| B01 Purpose/scope | Existing dataset request, plan, preview, review and export application. | A real human-reviewed generated dataset remains a live gate. Optional hosted providers are deferred under the roadmap's spend/quality rules. |
| B02 Principles | PostgreSQL lifecycle/credit authority, immutable plan versions, independent verification and explicit approvals. | Full downstream-accuracy guarantees are deliberately unsupported. |
| B03 Architecture | FastAPI platform modules, PostgreSQL/RLS, Redis/Celery outbox, MinIO, Next.js and signed GPU pull worker. | LangGraph wraps planning; it does not replace these authorities. Original push-worker example is superseded by the working signed pull contract. |
| B04 Stack | Backend uv lock, Next.js package lock, Alembic and Compose retained. LangGraph and CPU localization dependencies added where required. | Production hosting, storage policy and operational certification remain separate. |
| B05 Glossary | TaskSpec/classes/items/plans/stages/checks/review/export represented in existing contracts and schema. | Item/view lineage does not prove visual identity. |
| B06 Lifecycle | Domain transition table, `locked_job`, durable state events, approval/checkpoint/budget/cancel/retry APIs. | Failure/retry, stale plan and preview/full separation require regression coverage; see current test evidence. Estimate expiry is enforced on approval; background expiry scheduling is not demonstrated. |
| B07 Contracts | Typed canonical operations, reference roles, regions/masks, hard criteria, counts, per-class allocations and provenance; compatible optional additions. | Unsupported identity/geometry requirements must remain explicit blockers or review limitations, not implicit model guarantees. |
| B08 Planner | Actual multimodal reference analysis, strict outputs, bounded corrections, LangGraph routing, conservative local tools, SDXL prompt compiler and deterministic estimates. | Held-out semantic routing precision and paid-call reduction remain unmeasured. Semantic auto-routing stays disabled. |
| B09 Adapters | Registry separates operations, inputs, runtime availability and quality releases. Existing SDXL operations retained; IP-Adapter/ControlNet opt-in; CPU photometric/composite paths; DINO/CLIP and detector/SAM adapters. | Current checkpoint/model/license review and live per-operation validation are required. Hosted image APIs and optional experimental embedding families are not substitutes for completed adapters. |
| B10 Execution | Persisted stage runs and deterministic per-candidate remote task IDs, signed leases, bounded retries/refinement, cumulative cap/ledger reconciliation, preview and checkpoint gates. | Original `shard_tasks` batching and `artifact_cache` zero-generation-credit cache are not implemented merely because their tables exist. Current per-candidate idempotency and inference-response caching are distinct features. |
| B11 Verification | Cheap decode/hash gates; S01 semantic/safety evidence; actual DINO/CLIP; pixel-preservation checks; spatial geometry, independent detector support, real crop checks and human label versions. V01–V14 entries retain errors/skips/reasons. | Specialist/domain calibration, population-level reference distributions and false-accept/false-reject evidence need human-held-out data. No automatic acceptance calibration is certified. Not every historical check has duration/model evidence. |
| B12 Gaps | Reports derive deterministic class shortfalls; gap-spawn reuses clone/template revision with new approval. | Variation/view deficiencies can be reported, but identity-critical missing-view replacement is not automatically solved. |
| B13 Export | Final current-plan/full-stage eligible images only; hard evidence gate; lineage/item/hash grouped splits; YOLO, COCO RLE and single-label ImageFolder; provenance manifest. | Standard COCO-reader and mask round-trips are fixture evidence. A live generated, human-reviewed archive remains required. |
| B14 REST | Existing modular APIs and generated OpenAPI client; management additions extend current services. Endpoint group details below. | Original paths/methods and currently implemented alternatives are not all identical. A complete API compatibility suite is still needed. |
| B15 SSE | Authenticated job/workspace streams, Redis event IDs, heartbeat comments, Last-Event-ID continuation and outbox publication. UI also polls. | All event types listed in the original spec are not demonstrated end-to-end. Reconnect/load testing and event completeness are separate from route presence. |
| B16 Security | Hashed passwords/tokens, rotating browser sessions, CSRF, role checks, RLS, scoped presigned objects, signed worker requests, immutable completed bytes, optional OAuth PKCE/nonce/signature validation. | Real privacy face/text scanning, broad API rate limits, audit-log coverage and production penetration review are not established by these controls. |
| B17 Workers | Celery late acknowledgement/outbox, retained queues, GPU pull leases/heartbeats, bounded cache maintenance. | Original shard batching and large-load scheduling/throughput targets are unvalidated. |
| B18 Storage | Tenant-prefixed images/masks/thumbnails/exports and revision-bound NumPy embedding shards; create-only backup/restore and read-only orphan audit. | Preview/export object retention deletion and multipart lifecycle policy are not demonstrated. Audit candidates are not permission or proof for deletion. |
| B19 Monitoring | Query-free request IDs/route logs, graph/inference records, job metrics, tenant operations and authenticated Prometheus snapshots. | This is partial instrumentation, not the complete original histogram/counter set, OpenTelemetry deployment, alerting system or scheduled golden-set calibration. |
| B20 Configuration | Existing Settings/public config with explicit feature flags, provider prices/budgets and production development-secret checks. | External secrets manager, SMTP/provider OAuth credentials and production origins must be configured by the operator. |
| B21 Testing | Unit/compiler/graph/security tests, opt-in PostgreSQL/MinIO contracts, offline network guard, browser tests and artifact-reader fixtures. | Mocked transport/model outputs are not inference validation; authoritative counts and any failures are in implementation_status.md. |
| B22 Deployment | Local Compose services and dependency readiness; migration, backup and recovery tools. GPU relay/tunnel retained. | New migrations/images need recorded deployment checks. Real restore RTO/RPO, TLS/HA, load and commercial production readiness remain uncertified. |
| B23 Repository layout | Existing `backend/` and `frontend/` retained; platform services extended. | Original sample directory names are descriptive; no working service is replaced just for matching a proposed layout. |
| B24 Non-functional targets | Streaming report reads and bounded comparison windows reduce individual memory use. | No 50k-image scalability, p95 latency, cost or availability claim follows from small fixtures. Increasing-load measurements require a separately authorized workload. |
| B25 Limits/decisions | Quality/availability and unsupported model features are surfaced; current ADRs document deviations. | Human acceptance thresholds, commercial rights and enabled operations remain explicit release decisions. |

## Endpoint groups and compatibility

All application paths below use `/api/v1`. The generated OpenAPI schema is the
current request contract; this table does not replace behavior tests.

| Original endpoint group | Current implementation | Exact compatibility / pending detail |
| --- | --- | --- |
| Authentication/account | `platform/auth.py`, `oauth.py`: register/login/refresh/logout/email/password/OAuth/providers; `/me` read. | Optional OAuth needs credentials and real callbacks; mocked identity tests only establish contracts. Profile updates need their own handler/evidence. |
| Workspace CRUD | List/create/read/update plus owner soft-delete in `admin.py`. | Deletion preserves objects/history, refuses active compute/holds and revokes scoped credentials. Concurrent create/approval/deletion serialization requires integration evidence. |
| Members/invitations | Existing member list/role change retained; email-bound expiring invitations and member removal added. | Last-owner and cross-tenant behavior require database tests. Invitation mail uses current SMTP service; no external delivery certification. |
| API keys/credits | Existing scoped key creation/revocation, balances, holds and append-only ledger. | Generation-artifact cache accounting is not implemented by inference-cache accounting. |
| Webhooks | Existing HTTPS validation, derived HMAC signing, durable outbox delivery/retries; additions for PATCH, explicit test and bounded delivery log. | Test API queues a synthetic test event using the existing delivery service; it does not synchronously send from the API. External destination delivery needs an authorized controlled destination. |
| Notifications/config | Public limits; per-user list/read; read-all scoped to workspace and current user. | Original notification/event taxonomy is only partially produced. |
| Projects/assets | Existing project CRUD, presigned uploads, checksum/format/dimension validation, EXIF stripping, thumbnails and soft deletion; asset/mask geometry read APIs. | EXIF stripping and rights confirmation are not face/text privacy inference. |
| Jobs/plans | Existing create/list/detail/history/revise/answer/approve/preview/checkpoint/budget/cancel/retry/clone APIs; preview refinement/inference evidence added. | Plan detail currently uses `/plans/{plan_id}`; original `/jobs/{jid}/plans/{version}` detail alias is not implied. |
| Images/labels/review | Paginated image list/facets, evidence detail, current classes, actual labels/masks, versioned human corrections, re-evaluation, decisions and review queue. | Human label editor uses `PUT /images/{iid}/labels`. Do not advertise missing bulk/keyboard/undo behavior from the original design. |
| Report/gaps/export | Existing report/gaps/spawn; export create/status and signed download URL. | ImageFolder rejects spatial/multi-label data; review inclusion cannot waive hard checks. Prior-export listing/retention UI is partial. |
| Events/metrics/health | Job/workspace SSE, job metrics, tenant operations/Prometheus, `/healthz` and dependency `/readyz`. | Metrics snapshots are real but partial; readiness alone does not warm every optional model. |
| GPU control | Existing workspace worker management and one-use enrollment; signed claim/heartbeat/upload authorization/completion. | Working infrastructure retained. New notebook source must be imported explicitly; a fresh enrollment code is not a connected/loaded worker. |

## Database requirements

The base schema is `backend/migrations/schema.sql`; migrations add compatible
runtime fields and RLS artifacts. RLS, foreign keys and financial history are retained.
Table existence is explicitly separated from actual runtime use.

| Tables | Runtime owner / use | Status or limitation |
| --- | --- | --- |
| `users`, `oauth_identities`, `sessions`, `auth_tokens`, `oauth_states` | Auth/OAuth browser identity, verified tokens and PKCE challenges. | Implemented; live external OAuth unverified. |
| `workspaces`, `workspace_members`, `workspace_invitations`, `api_keys` | Existing membership/RLS helpers plus admin lifecycle. | Implemented source; role/isolation/deletion regressions require current DB evidence. |
| `projects`, `assets`, `job_assets` | Project assets, sanitized objects and attached reference identities. | Implemented. Privacy inference remains distinct from sanitization. |
| `jobs`, `job_classes`, `job_items`, `job_state_events` | Canonical counts/classes/negatives, item lineage, states and spend. | Implemented. Item IDs do not certify same-object images. |
| `plans`, `plan_stages`, `plan_approvals`, `planner_calls` | Immutable versions, explicit stages/approvals and original planner audit. | Implemented; approval/retry and revised-plan identity are tested contracts, not visual quality. |
| `stage_runs`, `gpu_tasks`, `gpu_workers`, `gpu_request_nonces`, `task_outbox` | Existing CPU stage execution and per-candidate signed remote work, durable dispatch and nonce/lease safety. | Implemented. This is the actual dispatch journal. |
| `shard_tasks` | Original schema retained. | Schema only; not a completed batched execution implementation. |
| `job_metrics` | Actual stage candidate counters emitted during execution; run-monitor reads. | Partial metric catalog and retention/load validation. |
| `images`, `labels`, `image_decisions`, `review_items` | Stored candidates, real class/box/mask evidence, label versions and review history. | Implemented. Spatial model quality still needs real reviewed runs. |
| `embedding_models`, `image_embeddings` | Versioned normalized DINO vectors with real NumPy shard keys/offsets. | Implemented and bounded; no large-population distribution/scalability certification. |
| `verifier_checks`, `verification_results` | Existing V01–V14 catalog, current/historical evidence and measured durations where instrumented. | Implemented with honest unavailable checks; calibrated thresholds are pending. |
| `job_reports`, `gap_recommendations` | Current final-stage counts, verified coverage/diversity support, deterministic follow-up recommendations. | Implemented; nearest-cosine summaries are not Fréchet/MMD population metrics. |
| `exports` | Reader-valid ZIP artifacts, formats, manifest, status and signed downloads. | Fixture-validated; live generated archive remains a gate. |
| `adapters`, `workspace_adapter_configs` | Reused model/operation configuration and feature flags. | Implemented. Global enablement, tenant enablement, runtime and quality release are separate. |
| `artifact_cache` | Tenant-scoped pinned generation cache using existing schema. | Actual lookup/write/hash validation,24h/256-entry bounds and zero-credit reuse tested; verification remains mandatory. |
| `credit_ledger` | Append-only grants/holds/releases/debits; job reservation/spend reconciliation. | Implemented; don't delete ledger-backed fixtures/history to make tests easier. |
| `webhook_endpoints`, `webhook_deliveries`, `notifications` | Existing signed delivery journal and per-user notifications. | Implemented with partial taxonomy/operational delivery validation. |
| `idempotency_keys` | Tenant/job-create request replay protection. | Implemented at its current endpoint; not blanket idempotency for every mutation. |
| `audit_log`, `calibration_runs` | Sanitized state transitions now write audit_log; calibration schema retained. | Full security-event coverage and activated calibrated policies remain incomplete. |
| `planning_runs`, `inference_records`, `reference_observation_cache` | Graph traces, durable call/token/cost reservations and validated reference/response reuse. | Implemented with scoped keys and expired-payload maintenance; unknown usage/cost is preserved. |
| `quality_reviews` | Expiring human-reviewed artifact cohorts tied to current model/code signature; reviewed-plan memory. | Enables only the documented manual-review release scope. No auto-acceptance or unseen-domain guarantee. |

## Frontend sections and screens

| Original section | Existing surface | Status / remaining detail |
| --- | --- | --- |
| F01 Experience goals | Existing workspace app links request → plan → preview/run → review/report/export. | Real datasets/human quality remain the product gate. |
| F02 Stack | Next.js/React, shared typed API, TanStack queries, form/schema validation. | Do not rewrite the app for dependency/layout consistency. |
| F03 Design direction | Retained light-table colors, panels, stage cards, status text, responsive CSS. | Contrast, zoom, motion and manual accessibility certification remain unmeasured. |
| F04 Information architecture | Workspace/project screens and dataset tabs retain current routes. | Legacy routes coexist; route existence is not screen parity. |
| F05 Shell | Workspace switcher, navigation, credits, project/job search, status and sign-out. | Native modal focus behavior is added; notification completeness requires more event coverage. |
| F06.1 Dashboard | Attention/running/recent datasets and project creation. | Live large-workspace performance and full original thumbnails/examples are not certified. |
| F06.2 Composer | Prompt/options, optional references, existing asset picker, upload validation, draft persistence and rights confirmation. | Drag/drop/progress precision and privacy scan are not implied by file upload success. |
| F06.3 Plan | Actual strategy/criteria/reference mode, history, feasibility limitations, spend, source/ROI/mask editing, revision and approval. | Original polished diff/edit chips/latency presentation are partial; no fake planning steps. |
| F06.4 Preview | Actual sample grid/evidence, conditioned source/mask overlays, human decisions and bounded refinement action. | Pixel slider/contact-sheet controls and real human quality remain separate. |
| F06.5 Run monitor | Actual job/stage counters, polling/SSE state, budget/checkpoint/cancel controls. | Complete metric chart set, queue/ETA measurements and large-job behavior require further work. |
| F06.6 Explorer | Lazy thumbnail grid, status filtering, evidence dialog and actual annotation overlays/editor. | Full filter/bulk selection, virtualized large grid, cursor navigation and keyboard grid behavior are partial. |
| F06.7 Review | Existing queue endpoint and image decision/editor UI; blinded artifact audit tool. | A complete original focus queue with A/R/E/U/J/K, undo and blinded audit-flow UI is not established. |
| F06.8 Report | Current summary, balance/check table and deterministic gap follow-up. Backend also provides structured evidence. | Full funnel/coverage/domain/diversity/audit visualizations need explicit rendering; no fabricated metrics. |
| F06.9 Export | Format selection, review flag, generation status and signed ZIP download. | API split config is richer than current fixed-ratio UI; prior exports/expiry management are partial. |
| F06.10 Settings | Existing workspace, members/invitations, keys, adapters, GPU, webhook and usage surfaces; human quality-review panel. | New management APIs need corresponding controls where absent; production secret-manager and delivery certification remain separate. |
| F06.11 Auth | Register/login/verify/reset/invite; configured-provider OAuth entry points. | OAuth credentials and real provider callbacks are operator dependencies. |
| F07 Data/state | Shared API utilities/generated types, query invalidation and per-project draft storage. | Mutation concurrency/cache invalidation and large-result pagination need continued tests. |
| F08 SSE | Real EventSource with reconnect/error state plus polling; server IDs/heartbeats. | All original event-specific invalidations and reconnect stress behavior are not proven. |
| F09 Forms | Typed requests and server-authoritative validation; explicit user errors. | Complete cross-field accessibility/error audits remain. |
| F10 Accessibility | Semantic labels/status text, focus styles and native modal focus containment/escape. | No WCAG 2.2 AA certification: axe suite, keyboard grids and manual screen-reader/zoom flows remain required. |
| F11 Performance | Optimized builds, thumbnails/lazy loading and bounded reads. | Lighthouse/RUM, full virtualization, shell byte budget and 50k-image UX unmeasured. |
| F12 States | Explicit empty/loading/error/offline/retry states in current screens. | Screen-by-screen negative-state browser suite remains partial. |
| F13 Responsive | Existing desktop/tablet/mobile media rules retained. | Touch targets, 200% zoom and assistive-device walkthroughs require evidence. |
| F14 Security | Same-origin API path, HTTP-only auth cookies/CSRF and backend authorization; no model/provider secrets in client. | Production CSP/dependency/security audit remains separate. |
| F15 Telemetry | Current app/runtime data available without inventing activity. | Original product analytics event instrumentation is not implemented as a complete subsystem. |
| F16 Testing | Existing workflow/planning-audit plus focused mocked intelligence UI tests. | Mocked UI contracts are not live backend/model quality. Latest executions belong in status. |
| F17 Repository | Current frontend folder, shared component/services and generated OpenAPI retained. | Proposed directory names are not a reason to refactor working components. |
| F18 Configuration | Existing API/public config, frontend environment/build setup and local Compose. | Production origin, telemetry consent/deployment choices remain operator work. |
| F19 Definition of done | Current source/test/status matrix records screen coverage. | A screen is not complete merely because it builds; missing behavior and live/manual gates above still apply. |
| F20 Open decisions | Original choices remain explicit; roadmap supersedes mandatory-reference assumptions. | Product rights/thresholds, identity-critical capabilities and production release remain decisions, not inferred approvals. |

## Remaining work by dependency

Independent implementation can continue with API compatibility gaps, generation
artifact caching/credit semantics, original batching where justified, security audit
writes, rate limiting, event completeness, advanced report/coverage UI and remaining
accessibility/pagination/export controls. These are not blocked by an offline notebook.
Existing correct components should be extended only for the specific missing behavior.

Actual inference/model warmup, positive/negative controls, reproducibility, inpaint
preservation/memory/lease measurements and a live preview-to-export dataset require
the compatible worker and explicit resource authorization. Human-held-out routing,
specialist/annotation thresholds and false-accept calibration require actual labeled
data and review; schema/fixtures cannot supply them. External OAuth/SMTP/controlled
webhook destinations require credentials/operational setup. Larger-load/RTO/RPO and
commercial production certification require representative workloads, reviewed rights
and operating evidence. None of these dependencies authorizes provider or GPU spend.
