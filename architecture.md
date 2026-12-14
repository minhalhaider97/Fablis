# DataLift Project Architecture

**Status:** Implementation architecture
**Derived from:** backend.md and frontend.md
**Scope:** DataLift v1 image-dataset generation, inspection, review, reporting, and export

## 1. Architecture summary

DataLift is a multi-tenant platform that turns a natural-language dataset request and reference images into a verified, labeled, exportable computer-vision dataset.

The system is split into five major runtime layers:

1. **Web application:** a Next.js application for planning, approval, monitoring, review, reporting, and export.
2. **API and domain services:** a stateless FastAPI service that owns authentication, authorization, validation, state transitions, contracts, and orchestration.
3. **Asynchronous processing:** Celery worker pools for planning, generation, labeling, verification, finalization, exports, and maintenance.
4. **Data services:** PostgreSQL as the system of record, Redis for queues/events/locks/cache, and private S3-compatible storage for large artifacts.
5. **External compute and integrations:** provider-neutral planner LLMs, remote GPU workers, hosted image APIs, webhooks, OAuth providers, and observability services.

The central architectural rule is that the browser never controls execution directly. It requests an allowed transition; the API validates the current job state, tenant, role, plan version, credits, and budget before persisting the transition and scheduling work.

~~~mermaid
flowchart LR
    User[Browser user] --> Web[Next.js web application]
    Client[API client] --> API[FastAPI REST API]
    Web -->|same-origin /api/v1| API
    API --> PG[(PostgreSQL)]
    API --> Redis[(Redis)]
    API --> S3[(Private object storage)]
    API --> Queue[Celery queues]
    Queue --> Planner[Planner workers]
    Queue --> Generate[Generation workers]
    Queue --> Verify[Label and verification workers]
    Queue --> Finalize[Finalize and export workers]
    Planner --> LLM[Planner LLM provider]
    Generate --> GPU[Remote GPU workers / image APIs]
    Planner --> PG
    Generate --> PG
    Verify --> PG
    Finalize --> PG
    Generate --> S3
    Verify --> S3
    Finalize --> S3
    Redis -->|SSE streams| API
    API -->|signed webhooks| Integrations[Customer integrations]
~~~

## 2. Architectural goals and invariants

### 2.1 Goals

- Require explicit approval before expensive full generation.
- Make every long-running operation resumable, idempotent, and observable.
- Preserve complete image, label, decision, adapter, and plan provenance.
- Judge output relative to user references using independent verification models.
- Isolate workspaces in the application, database, and object keyspace.
- Keep generation, labeling, embedding, verification, and planning providers replaceable.
- Give the frontend typed, stable REST and event contracts.
- Scale API traffic and each workload class independently.
- Show honest ranges, server-derived progress, and evidence behind every decision.

### 2.2 Non-negotiable invariants

- A full run cannot start without an approval record for the current, unexpired plan version.
- Only the API/domain layer may authorize a job state transition.
- Later stages consume accepted outputs only; rejected images never advance.
- A generator does not grade its own output, and the cross-check labeler differs from the primary labeler.
- Every generated image is marked synthetic and retains its parent and execution provenance.
- Credit entries are append-only; shard retries must not double-debit.
- Every tenant-owned database row carries workspace_id and is protected by PostgreSQL row-level security.
- Image bytes, masks, embeddings, reports, and archives live in object storage; the database stores metadata and object keys.
- API mutations are idempotent where retries are likely.
- Human label edits and decisions are versioned rather than overwritten.

## 3. System boundaries

### 3.1 In scope

- Classification, bounding-box, and mask datasets.
- Workspaces, members, projects, reusable assets, jobs, plans, and approvals.
- Preview and multi-stage create/edit/composite/vary pipelines.
- Automated labeling, verification, human review, reports, gaps, and follow-up jobs.
- YOLO, COCO, and image-folder exports.
- Credit holds, debits, releases, and budget caps.
- Browser sessions, scoped API keys, webhooks, and OAuth.

### 3.2 Outside the v1 boundary

- Payment collection and conversion of money into credits.
- Training computer-vision models or predicting downstream model accuracy.
- Text, audio, tabular, 3D, and video datasets.
- Deep polygon/mask editing in the browser.
- Email notification delivery.

These exclusions should remain explicit service boundaries. For example, a future billing service may write credit purchases through an administrative ledger contract, but payment-provider concepts should not enter pipeline execution.

## 4. Runtime containers and responsibilities

| Container | Primary responsibility | State |
|---|---|---|
| Next.js web | Routes, server-rendered first paint, interactive workflows, local UI state, typed API access, SSE consumption | No authoritative domain state |
| FastAPI API | Auth, RBAC, validation, state machine, idempotency, presigned URLs, REST, SSE, webhook orchestration | Stateless between requests |
| Planner workers | Prompt/reference analysis, structured plan creation and revision | Persist results in PostgreSQL |
| Generation workers | CPU generation/compositing or remote GPU/API dispatch | Shard state in PostgreSQL; artifacts in S3 |
| Label workers | Primary auto-labeling and optional segmentation | Labels and versions in PostgreSQL |
| Verification workers | Embeddings, ordered checks, scoring, decisions, review routing | Results in PostgreSQL; embeddings in S3 |
| Finalize workers | Selection, balancing, reports, gaps, indexes, notifications | PostgreSQL and S3 |
| Export workers | Deterministic dataset splits, manifests, archives | PostgreSQL and S3 |
| Maintenance workers | Expiry, retention, cache eviction, webhook retries, audit and calibration tasks | All stores as required |
| PostgreSQL | Authoritative transactional state and audit history | Durable |
| Redis | Celery broker, Redis Streams, rate limits, locks, short-lived cache | Reconstructable/ephemeral |
| S3-compatible storage | Original assets, images, masks, thumbnails, embeddings, reports, exports | Durable with lifecycle rules |
| Remote GPU service | Provider-specific GPU generation behind a narrow contract; Kaggle is the development provider | External, ephemeral execution state |

## 5. Domain decomposition

The backend should be organized by domain services, with API routers and worker tasks acting as thin entry points.

### 5.1 Identity and access

Owns users, sessions, rotating refresh-token families, email verification, OAuth identities, API keys, and authentication audit events.

- Browser credentials are HttpOnly, Secure, SameSite=Lax cookies.
- Access tokens are short lived; opaque refresh tokens rotate on every use.
- API keys are hashed, scoped, revocable, and shown only once.
- CSRF protection is required for cookie-authenticated mutations.

### 5.2 Workspace and membership

Owns tenant membership, roles, workspace settings, adapter enablement, approval thresholds, notifications, and webhook configuration.

Roles are viewer, editor, admin, and owner. The API enforces capability checks; role-aware UI is only a usability aid.

### 5.3 Projects and assets

Projects group jobs and reusable references. Assets use a two-step direct-upload flow:

1. API validates metadata and issues a short-lived presigned PUT URL.
2. Browser uploads directly to object storage.
3. Browser confirms completion.
4. A server process validates magic bytes, dimensions, decompression safety, strips EXIF/GPS, creates a thumbnail, and performs privacy scanning.

An asset is not usable until server validation succeeds. Privacy flags require rights acknowledgement before approval.

### 5.4 Jobs and plans

A job is the aggregate root for the workflow. It owns:

- Current lifecycle state and state-event history.
- Structured task specification.
- Immutable, versioned plans and plan diffs.
- Questions, assumptions, risks, feasibility, and estimates.
- Approval, preview, checkpoint, budget, retry, stop, cancellation, and clone operations.
- Stage runs, counters, spend, reports, gaps, and exports.

Plan versions are never edited in place. A revision creates a new version, and approvals reference an exact version.

### 5.5 Pipeline execution

Owns stage ordering, shard creation, task dispatch, cache reuse, retry policy, budget enforcement, gates, checkpoints, and finalization.

The pipeline service coordinates work; adapter implementations perform provider-specific operations. Celery task functions should load the aggregate, acquire the appropriate lock, call a domain service, persist the result, and publish events.

### 5.6 Verification and decisions

Owns the V01–V14 check catalog, quality-level check selection, threshold/weight versions, scoring, automatic decisions, audit sampling, and calibration.

Check results are evidence records. A decision is a separate versioned record produced by the system or a person. This distinction allows recalibration without losing what was measured.

### 5.7 Review

Owns prioritized review items and resolution. Reasons include grey zone, detector disagreement, low label confidence, user flag, and blind audit sample.

Human edits create new label versions with source=human. Audit samples hide the automatic verdict from the reviewer.

### 5.8 Reporting and gaps

Owns acceptance funnels, class balance, coverage, domain-gap and diversity metrics, verifier audit estimates, and gap recommendations.

A gap follow-up creates a child job with a prefilled task specification and the parent’s accepted images as inputs. It still follows normal planning and approval.

### 5.9 Exports

Owns deterministic item-grouped train/validation/test splits, format-specific packaging, manifest generation, synthetic provenance, archive expiry, and download status.

### 5.10 Credits

Owns balance checks and an append-only ledger of holds, debits, and releases. It does not own payment processing.

## 6. Job state machine

The state machine is a domain contract shared by the API, workers, generated frontend types, labels, routing rules, and tests.

~~~mermaid
stateDiagram-v2
    [*] --> draft
    draft --> planning
    planning --> needs_input
    needs_input --> planning
    planning --> plan_ready
    planning --> failed
    plan_ready --> planning: revise
    plan_ready --> preview_running: preview
    preview_running --> preview_ready
    preview_running --> failed
    preview_running --> paused_budget
    preview_ready --> planning: revise
    preview_ready --> queued: approve
    plan_ready --> queued: approve
    queued --> running
    running --> awaiting_checkpoint
    awaiting_checkpoint --> running: continue
    awaiting_checkpoint --> finalizing: stop and keep
    running --> paused_budget
    paused_budget --> running: raise cap
    paused_budget --> finalizing: stop and keep
    running --> finalizing
    running --> failed
    failed --> queued: retry
    finalizing --> completed
    finalizing --> failed
    draft --> cancelled
    plan_ready --> cancelled
    preview_ready --> cancelled
    running --> cancelled
    awaiting_checkpoint --> cancelled
    paused_budget --> cancelled
    plan_ready --> expired
    preview_ready --> expired
    needs_input --> expired
~~~

Every successful transition must:

1. Lock or compare the current aggregate version.
2. Validate the transition, actor role, plan version, and preconditions.
3. Persist the new state and a job_state_events record in one transaction.
4. Record any approval, ledger, or scheduling intent required by the transition.
5. Publish a resumable event after commit.

Invalid transitions return 409 invalid_state_transition. Mutable resources use ETags/If-Match where concurrent edits are possible.

## 7. End-to-end workflows

### 7.1 Request, upload, and planning

1. The composer loads public limits from GET /config.
2. The user uploads references directly to S3 using API-issued presigned URLs.
3. The backend validates each completed upload and exposes its ready/privacy status.
4. POST /projects/{pid}/jobs stores the prompt and ready asset IDs, creates the job, and moves it to planning.
5. A planner worker safety-screens the request, calls a vision-capable provider through the LLM interface, and validates structured output against Pydantic models.
6. The estimator replaces any model-proposed cost/time values with code-derived ranges based on adapter cost models and comparable history.
7. The service maps feasibility factors through a versioned rubric.
8. The job moves to needs_input or plan_ready, and the frontend receives the event through SSE.

### 7.2 Approval and execution

1. The user may revise the plan, producing another immutable version, or request a small end-to-end preview.
2. Approval references the current plan version and includes the budget cap and any required poor-feasibility acknowledgement.
3. The API verifies expiry, open blocking questions, permissions, enabled adapters, credit balance, and the current version.
4. The credit service creates a hold and the job moves to queued.
5. A worker starts the job, changes it to running, and executes stages sequentially.
6. Checkpoint or failed-gate states require an explicit continue, stop-and-keep, or cancel decision.
7. Finalization computes dataset-level results, releases unused credit holds, and moves the job to completed.

### 7.3 Per-stage and per-shard execution

For each stage:

1. Resolve inputs from references or accepted images from the preceding stage.
2. Estimate the candidate count from target output, expected acceptance rate, over-generation factor, cap, and remaining budget.
3. Create unique shard_tasks rows, normally 16 images for CPU adapters or 8 for GPU adapters.
4. For each shard, run:
   generate → auto-label → embed → verify → decide → persist → debit → publish progress.
5. Stop when the accepted target, candidate cap, or budget cap is reached.
6. Evaluate the stage’s minimum acceptance-rate gate.
7. Continue, pause at a checkpoint, pause on budget, or fail according to the result.

Later stages receive parent labels and masks and retain parent_image_id links.

### 7.4 Review

1. Verification routes grey-zone, disagreement, low-confidence, user-flagged, and sampled items into the queue.
2. The frontend preloads a small number of items and applies accept/reject/edit optimistically.
3. The API resolves the item transactionally, writes a label version if edited, and records a human decision.
4. Failed mutations roll back client cache state.
5. Blind audit outcomes feed verifier quality estimates and future calibration proposals.

### 7.5 Report, gap, and export

1. Finalization computes per-stage funnels, class balance, coverage cells, domain gap, diversity, failure reasons, and audit estimates.
2. Under-filled requested cells become actionable gap recommendations.
3. A user may spawn a normally governed follow-up job from a gap.
4. Export workers select accepted images, optionally include review images, group all views of an item into one split, stratify where possible, and use a stored seed.
5. The archive contains the selected format and manifest.json with hashes, provenance, adapter/verifier versions, thresholds, synthetic marker, job ID, and report summary.

## 8. Frontend architecture

### 8.1 Rendering model

- Next.js App Router provides route layouts, server components, streaming, error boundaries, and intercepted drawer routes.
- Server components fetch the first view with forwarded session cookies and hydrate TanStack Query.
- Client components own forms, mutations, image interaction, keyboard controls, virtual lists, charts, and event streams.
- Heavy components such as charts, label editors, command palette, and before/after comparison are dynamically imported.
- The browser reaches FastAPI through same-origin /api/v1 routing. Production ingress should route directly to FastAPI and disable buffering for SSE.

### 8.2 State ownership

| State | Owner |
|---|---|
| Jobs, plans, stages, images, reports, credits | Backend; cached by TanStack Query |
| Filters, sort, selected image, grid/item view | URL search parameters via nuqs |
| Selection, open panels, shortcuts | Zustand or local component state |
| Form values and validation | React Hook Form + Zod |
| Composer recovery draft | Per-project local storage; contains no auth tokens |
| Theme | Cookie so SSR and client match |
| Session credentials | HttpOnly cookies; never JavaScript storage |

Query keys should remain domain structured, for example job/{jid}, job/{jid}/stages, plan/{jid}/{version}, and images/{jid}/{filters}. Generated OpenAPI types are the only API response types.

### 8.3 Route architecture

- (auth): login, registration, recovery, verification, and invitations without the application shell.
- (app)/w/[slug]: workspace dashboard and projects.
- projects/[pid]/new: request composer and upload flow.
- jobs/[jid]: shared job header and lifecycle stepper.
- plan, preview, run, images, review, report, export: state-specific job workspaces.
- @drawer/(.)images/[imageId]: deep-linkable intercepted image detail.
- settings: general, members, API keys, webhooks, adapters, and usage.

The default job tab is derived from server state. A route is never evidence that an operation is allowed; the API remains authoritative.

### 8.4 Real-time client

useJobStream opens EventSource only for a mounted, non-terminal job. It updates precise query-cache entries rather than invalidating everything.

- State, stage, checkpoint, and budget events update cached aggregates.
- Progress events are applied at most twice per second.
- New image events update a live strip but do not reorder the active Explorer; the user receives a refresh pill.
- After repeated reconnect failures, the client polls the job every five seconds and displays a connection banner.
- Workspace events update the dashboard and notifications only.
- Meaningful lifecycle changes use polite live-region announcements; counter ticks do not.

### 8.5 UI performance and accessibility

- Virtualize image grids and use fixed thumbnail dimensions.
- Use cursor pagination and prefetch the next page/review items.
- Keep filters shareable in the URL and obtain facet counts from the API.
- Preserve keyboard completion for planning, grids, drawers, review, and dialogs.
- Use icon, text, and color together for status.
- Provide table alternatives for charts and a real table for the coverage matrix.
- Meet WCAG 2.2 AA, reduced-motion preferences, 200% zoom, and mobile approval/checkpoint flows.

## 9. Backend internal architecture

The backend dependency direction should be:

    API routers / Celery tasks
              ↓
        application services
              ↓
     domain models and policies
              ↓
    repository and adapter ports
              ↓
    SQLAlchemy, Redis, S3, providers

Domain modules must not import FastAPI, Celery, SQLAlchemy models, or provider SDKs. This keeps state-machine, estimator, scoring, and policy tests fast and deterministic.

### 9.1 API layer

- Routers, dependency injection, request validation, auth context, RBAC, idempotency middleware, ETags, error mapping, presigned URL endpoints, SSE, and operational probes.
- RFC 9457 application/problem+json errors with stable codes.
- Cursor pagination with a maximum page size of 200.
- OpenAPI 3.1 generation as the frontend contract.

### 9.2 Application services

- Planner, estimator, pipeline, verification, scoring, review, gaps, exports, credits, webhooks, notifications, and asset processing.
- Transaction boundaries and orchestration live here.
- Services accept domain values and ports rather than framework requests.

### 9.3 Domain layer

- Pydantic contracts for task specs, plans, jobs, images, reports, adapter inputs/results, events, and error values.
- Pure state-transition, estimate, gate, score, split, and permission policies.
- Mandatory schema_version fields keep historical jobs readable.

### 9.4 Persistence layer

- SQLAlchemy async models and repositories.
- Alembic migrations using expand/backfill/switch/drop changes.
- Explicit transaction helpers set SET LOCAL app.workspace_id for row-level security.
- Outbox-style event records or equivalent after-commit publication should prevent database/event divergence.

### 9.5 Adapter layer

Generator, labeler, embedder, verifier, and planner providers implement strict protocols and a shared conformance suite. Registry records hold capability and cost metadata; workspace records control enablement and refer to externally stored secrets.

Remote GPU calls use short-lived presigned input/output URLs plus bearer and HMAC authentication. Time skew is limited, provider credentials never reach the worker, and rate limits honor Retry-After.

### 9.6 Swappable GPU provider layer

GPU execution is a separate concern from image-generation behavior. A generator such as diffusers_generator builds and validates a provider-neutral generation request; a GPU provider decides where and how that request runs.

    app/adapters/
      generators/
        diffusers_generator.py
        procedural_generator.py
      gpu_providers/
        base.py
        kaggle_provider.py
        runpod_provider.py
        local_provider.py

base.py defines the provider contract and shared data models:

- submit or enqueue a generation request and return a provider job ID.
- report queued, running, succeeded, failed, expired, or cancelled status.
- expose progress, health, capabilities, device count, and concurrency.
- return classified transient or permanent errors.
- cancel work where the provider supports cancellation.
- never receive permanent S3 or FABLIS credentials; use worker credentials and presigned object URLs.

diffusers_generator.py owns model, scheduler, prompt, seed, image, mask, and output semantics. It delegates execution through the configured provider. procedural_generator.py remains CPU-native and does not depend on a GPU provider.

The initial provider selection is:

| Environment | Provider | Intended use |
|---|---|---|
| Personal development | Kaggle, up to the GPUs available to the active notebook session | Interactive implementation and debugging |
| Model experiments | Kaggle | Prompt, model, scheduler, and memory experiments |
| Quality benchmarking | Kaggle | Non-customer benchmark and golden-set runs |
| Commercial MVP | Hosted image API or RunPod provider | Customer-facing workloads |
| Production scale | Managed serverless or dedicated GPU provider | Reliable, autoscaled workloads |

Provider selection is configuration-driven, for example GPU_PROVIDER=kaggle, runpod, or local. Provider-specific settings remain inside the selected provider module and secret manager; application services depend only on the base contract.

#### Kaggle provider operating model

Kaggle is an ephemeral development worker, not an always-on service:

1. A developer starts a Kaggle GPU notebook and, when useful, connects VS Code to its experimental Jupyter Server for interactive development.
2. The notebook starts the FABLIS Kaggle worker process and authenticates with a short-lived development worker token.
3. Because the notebook is not assumed to expose stable inbound HTTPS, the worker makes outbound requests to claim a leased job from a development-only internal endpoint.
4. The worker downloads model inputs through short-lived presigned GET URLs, runs the selected Diffusers pipeline, and uploads results through presigned PUT URLs.
5. The worker posts progress and the terminal result using the job ID and idempotency key.
6. The backend verifies the lease and result, then continues normal labeling and verification on the generate_remote queue.

Each claim has a renewable lease and heartbeat. If a notebook stops, loses its GPU, reaches a quota, or expires, the lease expires and the shard becomes retryable. The existing unique shard key and deterministic output keys prevent a late Kaggle result or retry from producing duplicate images or credit entries.

The pull-worker contract is internal to FABLIS and is not exposed to browser or public API-key clients. Paths below are relative to /api/v1:

| Method and path | Purpose |
|---|---|
| POST /internal/gpu/workers/register | Register the ephemeral session, provider, GPUs, supported models, and concurrency |
| POST /internal/gpu/jobs/claim | Long-poll for one compatible queued shard and receive its lease plus presigned inputs/outputs |
| POST /internal/gpu/jobs/{id}/heartbeat | Renew the lease and report real progress |
| POST /internal/gpu/jobs/{id}/complete | Submit hashes and output metadata; repeated identical completion is idempotent |
| POST /internal/gpu/jobs/{id}/fail | Return a classified transient or permanent error |

These endpoints require a development worker identity, a short-lived token, timestamped request signatures, and a server-side allowlist for provider=kaggle. They must be disabled in production. A claimed job contains no workspace secrets or permanent storage credentials.

Suggested development configuration:

| Setting | Value or purpose |
|---|---|
| GPU_PROVIDER | kaggle |
| GPU_WORKER_MODE | pull |
| GPU_JOB_LEASE_SECONDS | Lease long enough for one inference batch; renewable by heartbeat |
| GPU_WORKER_TOKEN | Short-lived secret injected through Kaggle Secrets, never committed |
| GPU_ALLOWED_MODELS | Explicit model/checkpoint allowlist |
| GPU_MAX_BATCH_SIZE | Session-specific safe batch size discovered during warm-up |

Model weights should be attached as a Kaggle dataset/model artifact or downloaded into the notebook cache at startup. The worker should run a warm-up inference and health report before it is marked ready. Notebook-local model caches are treated as disposable; all durable outputs and metadata remain in FABLIS object storage and PostgreSQL.

Kaggle jobs must use synthetic, benchmark, or otherwise permitted development data. Based on the project constraint supplied for this architecture, Kaggle must not serve paying customers or operate as the commercial inference backend. Before use, re-check the current Kaggle terms, GPU quotas, accelerator availability, session duration, network rules, and Jupyter/VS Code functionality because these are external and can change.

#### Current implementation — December 2, 2026

The development pull transport lives in `backend/app/platform/gpu.py` and the
standalone `backend/gpu_worker.py`. Administrators provision/revoke workers through
`/api/v1/workspaces/{wid}/gpu-workers`. Worker routes are `/api/v1/internal/gpu/claim`,
`/tasks/{id}/heartbeat`, and `/tasks/{id}/complete`. PostgreSQL stores identities,
replay nonces, deterministic candidate tasks, renewable leases and results with RLS.

The optional GPU-only HTTPS relay exposes those routes and scoped output uploads.
Uploads require an active-lease proof in addition to the storage signature.
Completion validates and freezes bytes under a server-owned key and commits the
execution-resume outbox entry in the same transaction. Celery does not wait on GPU
inference. Revised plans have independent stage runs and preserve historical labels.

Manual notebooks can use Kaggle Secrets. The CLI launcher uses a one-use enrollment
code valid for 30 minutes, exchanged for a runtime-only worker token. The Kaggle API
token stays local in the root `.env`. These endpoints are disabled outside dev/test.

The original worker supports SDXL text-to-image, one candidate at a time with CPU
offload. The compatible v2 worker adds image-to-image and explicit-mask inpainting,
advertised through its claim manifest. CPU DINOv2/CLIP verification runs separately.
Detection, automatic segmentation, full shard batching, warmup benchmarking and
commercial provider provisioning remain pending.
A submitted/queued notebook does not verify real GPU inference. See `docs/kaggle.md`
and `HANDOFF.md` for operational commands and verified connection state.

### 9.7 Planning intelligence and independent quality control

The root-cause analysis preceding this redesign is [PLANNING_AUDIT.md](PLANNING_AUDIT.md).
The previous system accepted schema-valid prose without enforcing a connection
between visual requirements and executable model inputs. This section supersedes
that behavior; availability is a deployment constraint, not evidence of visual quality.

```mermaid
flowchart TD
    A[User intent, references, counts and constraints] --> B[Multimodal reference observations]
    B --> C[Visual requirements and negative controls]
    C --> D[Capability-aware strategy and stage graph]
    D --> E[Model-specific prompt and parameter compiler]
    E --> F[Versioned plan, limitations, estimates and approval]
    F --> G[Existing durable GPU transport]
    G --> H[Independent semantic, domain and edit verification]
    H --> I{Requirements supported?}
    I -->|Yes| J[Review or calibrated acceptance policy]
    I -->|No, valid evidence and limits remain| K[Bounded prompt repair]
    K --> E
    I -->|Structural failure or exhausted limits| L[Preview feedback and proposed new plan]
    L --> F
```

#### Visual evidence and task requirements

`planning_intelligence.py` defines reference observations, normalized regions,
class-scoped visual requirements, strategy, and refinement contracts. The planner
must produce a structured observation for every reference UUID. Observations
separate visible attributes, viewpoint, lighting, background and uncertainty.
Requested attributes must not be reported as observed without visual support.

Each requirement has an ID, observable criterion, concise positive caption,
counterfactual negative caption, hard/preferred status, global/local scope, optional
reference IDs and class scope. Empty class scope means a global requirement;
class-specific criteria apply only to samples assigned that target class. A dataset
with several classes does not require every class to appear in every image.

Reference usage is explicit:

| Mode | Required execution | Limitation |
|---|---|---|
| Descriptive | Grounded traits compiled into a visual prompt | No reference pixels; no identity guarantee |
| Image-conditioned | Actual source pixels delivered to an img2img/inpaint worker | Strength controls changes; identity may drift |
| Identity preservation | Explicit preservation requirements and suitable constrained operations | SDXL alone cannot promise exact identity |

The first reference images enter Groq multimodal inference; additional batches are
associated with explicit UUIDs. Structured observations are persisted in the plan's
understanding. This is not a claim that model observations are infallible: uncertain
details remain uncertain and are checked independently on generated outputs.

#### Capability selection and compilation

The registry combines registered modes, online worker operations, workspace
settings and model profiles. Profiles describe supported operations, parameter
bounds, prompt budget and known failure modes. An online SDXL text worker is not
treated as an inpainting, identity or segmentation system. Unknown models have no
compiler and must not silently inherit another model's behavior.

Stages identify their active requirement IDs. Earlier stages may establish a scene
or object; later stages may condition, edit or vary it. Intermediate verification
judges that stage's requirements; final outputs are judged against all requirements
applicable to their class. High risks link to actual stage indices or require a
human checkpoint. Missing operations and missing masks are blockers, not marketing
claims disguised as mitigation text.

`compile_generation()` is deterministic and model-specific. It places hard visual
criteria first, adds supported descriptive reference traits, constructs negative
controls, validates steps/guidance/dimensions/strength and records its compiler
version. Required clauses cannot be silently truncated. Optional prose is dropped
before required criteria. Loaded CLIP tokenizers validate SDXL prompt budgets;
the v2 worker checks the actual pipeline tokenizers too.

Generation stores the actual compiled prompt and effective parameters, target
class, model, seed and feedback round in provenance. Planned guidance/steps are
not overwritten by fixed backend defaults. Class assignments are deterministic
across candidate seeds. Compiler output and measurement evidence are retained so
quality regressions can be traced to actual requests.

#### Reference-conditioned and localized execution

The existing enrollment, authentication, HMAC/nonces, leases, output upload proofs,
completion outbox and deterministic task IDs are unchanged. Worker protocol v1
defaults to `text_to_image`. A v2 claim explicitly advertises `image_to_image` and/or
`inpaint`; tasks are filtered by those operations. An old worker never receives a
task that requires unsupported image inputs.

Conditioned tasks contain actual source/mask pixels in the authorized claim
response, with no permanent storage credentials. Inputs are prepared at supported
dimensions while preserving aspect ratio through padding. Inpainting requires a
same-size mask asset or an explicitly confirmed normalized edit region. An LLM
proposing coordinates does not itself establish user confirmation. Automatic
segmentation/localization is a future adapter, not an assumed capability.

The v2 SDXL implementation shares pipeline weights for text-to-image, image-to-image
and inpainting, processing one task at a time with CPU offload. Inpainting composites
the original pixels outside the mask. Independent backend V04/V05 measurements
check preservation and nontrivial edit strength; a generator's own assertion is not
accepted as verification.

The running Kaggle session is not upgraded, restarted or re-enrolled automatically.
The operator imports the updated notebook when ready. Capability discovery keeps
the existing text-only session usable while new operations remain honestly blocked.

#### Independent verification

`backend/verifier/` is an isolated uv project and Docker service with CPU-only
PyTorch, DINOv2-small and CLIP ViT-B/32. Weights persist in a separate model-cache
volume. The API and Celery workers call it over the internal Docker network.
Readiness reports actual loaded checkpoints/revisions and CPU execution. Neither
the API nor the remote diffusion worker pretends an unloaded embedder exists.

| Check | Evidence | What it does not establish |
|---|---|---|
| V09 | DINOv2 generated-to-reference cosine distances and reference-neighbor baseline | Presence of a subtle local attribute |
| S01 | Independent multimodal requirement verdicts plus CLIP positive/negative comparisons | Calibrated success probability |
| V04 | Measured changes outside the explicit edit mask | Semantic correctness inside the mask |
| V05 | Measured change within the edit mask | Correct class or desired appearance |
| V14 | Content safety verdict | Satisfaction of dataset requirements |

The semantic judge can return `class_name=null`; it must not select a class simply
because it is the only option. Each visual criterion needs a verdict and visible
evidence. Low-confidence labels are not persisted as authoritative detections.
Model disagreement, missing inference, insufficient reference samples and
uncalibrated thresholds remain review/warning/error states. Without sufficient
reference samples, V09 reports measured similarity with a warning rather than
claiming a reliable distributional test. Valid images do not become accepted merely
because they are attractive, safe, or similar to the reference's background.

Re-evaluation appends new versioned check evidence. The image view shows the latest
check per ID; history remains available. Old placeholder failures and decisions are
not overwritten or retrospectively described as passing model inference.

#### Feasibility, estimates and bounded refinement

Capability fit is separate from predicted output quality. Unavailable operations
produce blockers; localized requirements, identity limitations and missing
verification reduce confidence. Scores remain explicitly uncalibrated and cannot
be inflated to 95% by accumulating LLM-positive factors. The UI labels the result
as capability fit and marks legacy rubric plans unvalidated.

The estimator and executor share candidate caps. Current execution charges one
image-processing credit per candidate; low/high credit bounds use that exact rule.
Accepted bounds are zero through the requested final count, never greater than the
target. Timing uses observed comparable adapter durations where available, otherwise
conservative operation defaults, and includes a verification allowance. External
provider billing and cold-start downloads are disclosed separately. Decimal minutes
are displayed without ceiling-rounding both ends into a misleading identical value.

Within approved execution, visual failures can trigger prompt repairs with measured
failed requirement IDs and counterexamples. Defaults permit one additional round
and two extra candidates per stage; hard maxima are two rounds, ten extras, three
times target and the approved credit cap. Repairs stop on sufficient supporting
evidence, missing independent evidence, no improvement, exhausted rounds, candidate
cap or budget cap. Each attempt keeps its actual prompt, seed and feedback.

Changing stages or strategy is a new plan version. The preview refinement action
supplies stored semantic/domain/edit evidence to the planner, preserves the parent
version and enforces a separate bounded plan-refinement count. The new plan requires
normal approval before more generation. Preview intermediate outputs may be used
provisionally only with supporting semantic evidence and no failed/missing domain
check; they do not become accepted training data by being used for a preview.

#### Current implementation limits

CPU DINOv2/CLIP inference is implemented and exercised with real loaded weights.
The original worker transport remains compatible. Reference/mask transport and
operation filtering are integration-tested without fabricating GPU outputs.
Actual img2img/inpainting GPU quality requires the operator's v2 notebook session
and representative benchmarks. Automatic masks, detector/segmenter integration,
calibrated quality probabilities, complete V01–V14 parity, high-volume shard batching
and alternative hosted model providers remain separate work. No domain-specific
patch, defect keyword list or vehicle-specific generation rule is used by this design.

## 10. API and event contracts

### 10.1 REST conventions

- Base path: /api/v1.
- ISO 8601 UTC timestamps and UUID identifiers.
- Idempotency-Key on create, approve, and other retry-prone mutations.
- Same key and body returns the original response; a changed body returns idempotency_mismatch.
- Short-lived presigned URLs are data access capabilities, not stable identifiers.
- 401, 402, 409, 412, 422, and 429 are expected product states and need explicit UI handling.

Endpoint groups are authentication/account, workspaces, projects/assets, jobs/plans, images/labels/review, reports/gaps, exports, and operations.

### 10.2 SSE

Job streams carry lifecycle, plan, stage, progress, image, checkpoint, budget, review, report/export, and error events. Workspace streams carry low-volume job state, notification, and export events.

- Redis Streams retain resumable events for 24 hours.
- Last-Event-ID resumes a stream.
- Persistent state history is the fallback after stream retention.
- A heartbeat is sent every 15 seconds.
- Consumers treat events as hints and apply idempotent counters/state.
- Proxies must disable buffering and keep idle timeouts above the heartbeat interval.

### 10.3 Webhooks

Externally useful lifecycle events are delivered with an HMAC-SHA256 signature and timestamp. Delivery is retried with exponential backoff for 24 hours and every attempt is recorded. Server-side URL validation must block private and link-local destinations.

## 11. Data architecture

### 11.1 PostgreSQL

PostgreSQL stores identities, tenants, projects, asset metadata, jobs, plan versions, approvals, state history, stage/shard runs, images, labels, verification results, decisions, review items, credits, reports, gaps, exports, notifications, webhooks, adapters, caches, planner calls, audits, and calibration metadata.

The detailed relational schema belongs in database.md, which is referenced by both source specifications but was not part of this architecture input. Schema implementation should preserve these aggregate and tenant boundaries.

High-volume verification results should be indexed and partitioned according to observed workload. The initial design target is 10 million verification-result rows per month.

### 11.2 Redis

Redis is not the source of truth. It holds:

- Celery broker state.
- Redis Streams for job/workspace events.
- Rate-limit counters.
- Distributed locks.
- Short-lived response/model coordination caches.

Loss of Redis may delay work and live updates but must not erase job history, decisions, credits, or artifacts.

### 11.3 Object storage

Keys are namespaced by workspace, project, job, stage, and run kind. Stored objects include originals, sanitized assets, thumbnails, generated images, masks, embedding shards, versioned reports, and export archives.

Lifecycle policies expire previews after seven days, exports after the configured TTL, rejected artifacts after their retention window, and incomplete multipart uploads after one day.

Buckets are private. Access is through short-lived presigned URLs, and the UI refetches metadata once if a signed image URL expires.

## 12. Reliability, idempotency, and consistency

### 12.1 Shards and retries

- stage_run_id plus shard_index is unique.
- Workers acknowledge late and use a visibility timeout longer than the longest shard.
- Transient failures retry three times with exponential backoff and jitter.
- Permanent adapter failures mark the affected shard/image and allow policy-controlled partial completion.
- A stage may complete partially only when the configured accepted-count threshold is met.

### 12.2 Artifact cache

The cache key includes workspace, stage type, adapter/version, canonical parameters, input content hashes, and seed. A hit avoids generation charges. Verification reruns when its version changes.

Changing stage k invalidates stage k and its descendants, not earlier stages.

### 12.3 Credit consistency

Approval creates a hold up to the approved cap and estimated high range buffer. Successful shard completion and its debit must be coupled by an idempotent key. Pausing occurs at the budget cap, a warning is emitted at 80%, and unused hold is released during terminal cleanup.

### 12.4 Concurrency

- Aggregate version or row locking prevents two approvals/transitions from winning.
- Current plan version is checked at approval time.
- ETags protect mutable resource edits.
- Distributed locks cover work that cannot safely run twice, while database uniqueness remains the final guard.
- Event publication occurs only after the authoritative transaction commits.

## 13. Verification architecture

Checks run from cheapest to most expensive and hard failures short-circuit:

V01 format → V02 exact duplicate → V12 geometry → embeddings → V04 outside-mask → V05 edit strength → V13 provenance → V08 box plausibility → V03 near duplicate → V09 global domain gap → V10 crop domain gap → V11 coverage → V07 detector agreement → V06 class match → V14 safety.

Quality levels choose check depth:

| Level | Policy |
|---|---|
| Fast | Essential integrity, edit, provenance, global-gap, and safety checks |
| Balanced | Broad checks; class match omitted for non-defect classes |
| Strict | All checks, mandatory independent agreement, second pass for grey-zone images |

Soft checks return a normalized score and details. Hard failure forces rejection. Otherwise a versioned weighted score maps to accept, review, or reject thresholds. Thresholds are initial defaults, must be calibrated, and must never be presented as guarantees of model accuracy.

Golden-set regression, blind live audit sampling, distribution drift, label-statistic drift, and explicit versioned calibration activation protect the verifier itself.

## 14. Security architecture

### 14.1 Trust boundaries

- Browser to ingress: TLS, same-origin API, CSP, CSRF, secure cookies.
- API to data stores: private network and least-privilege credentials.
- API/workers to S3: private bucket and scoped credentials.
- Platform to remote GPU/provider: TLS, HMAC/bearer authentication, short-lived URLs, time-skew checks.
- Platform to customer webhook: signed payload, SSRF-safe destination validation.

### 14.2 Tenant and object isolation

- Membership and role checks on every request.
- workspace_id filters in repositories.
- SET LOCAL tenant context and PostgreSQL RLS as a second enforcement layer.
- Workspace-prefixed object keys and no public bucket access.
- Logs and telemetry exclude image bytes, prompts, image URLs, secrets, and unnecessary PII.

### 14.3 Content and supply-chain controls

- Verify file signatures, size, pixels, and decode safety.
- Strip location metadata and scan for privacy-sensitive content.
- Safety-screen prompts, references, and outputs.
- Sanitize all planner-authored display text; never render raw model HTML.
- Store generated provenance and synthetic markers in exports.
- Pin dependencies, scan containers and dependencies, and publish an SBOM.
- Review every model/checkpoint license before commercial enablement.

## 15. Deployment architecture

### 15.1 Development and self-hosting

Docker Compose runs web, API, specialized workers, Celery beat, PostgreSQL, Redis, MinIO, OpenTelemetry collector, Prometheus, and Grafana. Fake adapters provide deterministic local and CI flows. GPU generation remains remote so local machines can be CPU-only.

For real development inference, start a Kaggle GPU notebook separately and run the FABLIS pull worker in that session. The local stack exposes a narrowly scoped development worker endpoint through an authenticated HTTPS tunnel or a reachable development API. The Kaggle worker initiates all job-control traffic, while presigned object URLs carry inputs and outputs.

The recommended development progression is:

1. Use fake and procedural generators for deterministic application development.
2. Start a Kaggle session only for Diffusers work or a real generation smoke test.
3. Connect VS Code to the Kaggle Jupyter Server when interactive notebook debugging is needed.
4. Run the same GPU-provider conformance suite against Kaggle, local, and future production providers.

Kaggle startup time, model loading, session expiry, and GPU quota are expected development constraints. They must surface as provider availability or transient execution states rather than as generic pipeline failures.

### 15.2 Production

- CDN/ingress in front of Next.js and FastAPI.
- Direct ingress routing for /api/v1, with SSE buffering disabled.
- Multiple stateless web and API replicas.
- Independently autoscaled worker deployments per queue.
- Managed PostgreSQL with point-in-time recovery and at least 14 days of backups.
- Managed Redis and private, versioned S3 prefixes for manifests/reports.
- Secret manager references for provider and adapter credentials.
- Kubernetes or an equivalent managed container platform.

API scaling follows CPU/latency. Worker scaling follows queue depth and wait time per workload class. Remote-provider concurrency and rate limits are separate controls.

Kaggle is excluded from production and commercial request routing. Moving to RunPod, a hosted API, or dedicated GPU capacity changes GPU_PROVIDER and provider configuration, while diffusers_generator, shard orchestration, verification, and frontend contracts remain unchanged.

### 15.3 CI/CD

    lint → type-check → unit/contract tests → integration tests
         → build images → security scan/SBOM → deploy staging
         → fake-adapter smoke flow → manual production promotion

Database changes use expand/contract migration. Staging uses synthetic data and production-like services. Adapters and verifier checks are feature-flagged.

## 16. Observability

All request and task logs are structured and correlated by request_id, workspace_id, job_id, stage_index, shard_id, and task_id. OpenTelemetry traces cross API, queue, worker, adapter, and provider boundaries.

Primary operational signals:

- API latency/availability and SSE connections/delivery.
- Queue depth/wait, shard duration/failures, and worker memory.
- Planner latency, token use, and invalid structured output.
- Stage acceptance rate and cost per accepted image.
- Check latency/failure distribution and cache hit ratio.
- Credit debits and held balance anomalies.
- Review volume, override rate, and estimated false accepts.

Alerts should detect queue saturation, provider regression, acceptance-rate drops, verifier quality drift, abnormal cost, planner failures, and availability error-budget burn.

## 17. Testing architecture

### 17.1 Backend

- Pure unit/property tests for state transitions, estimation, scoring, split logic, schemas, and permissions.
- Shared adapter conformance tests with fixed seeds and classified errors.
- Verifier golden sets in CI and nightly production-like runs.
- Testcontainers integration across FastAPI, PostgreSQL, Redis, and MinIO.
- Schemathesis/OpenAPI contract tests.
- Resilience tests for worker loss, duplicate delivery, and Redis restart.
- Authorization matrix, RLS bypass, upload fuzz, webhook SSRF, and policy tests.
- Load tests for SSE fan-out, image pagination, and concurrent approvals.

### 17.2 Frontend

- Unit tests for validation, formatting, mappings, and URL serialization.
- Testing Library and Storybook tests for interactive components and states.
- MSW integration tests for every lifecycle/error state.
- Playwright for the complete plan-to-export flow against fake adapters.
- Stream tests with duplicates, gaps, reordering, and polling fallback.
- axe, keyboard-only E2E, contrast tests, visual regression, Lighthouse budgets, and cross-browser/mobile coverage.

### 17.3 Cross-project contract gate

Backend CI publishes the OpenAPI artifact. Frontend CI regenerates schema/client code and fails on an unreviewed breaking change. A shared E2E pipeline runs both deployables and the fake-adapter workflow.

## 18. Source layout and ownership

The specifications define two deployables:

    backend/
      app/
        api/
        core/
        domain/
        services/
        adapters/
          generators/
          gpu_providers/
        verification/
        workers/
        db/
      tests/
      deploy/
      docs/

    frontend/
      src/
        app/
        components/
        features/
        lib/
        styles/
        stories/
        tests/
        e2e/
      public/

They may live in one repository or two, but ownership remains separate:

- Backend owns OpenAPI, domain state strings, error codes, event payload schemas, and limits.
- Frontend consumes generated types and maps domain states to presentation.
- Deployment owns ingress, secrets, data services, dashboards, and lifecycle policies.
- Product/ML ownership approves rubrics, thresholds, model/checkpoint licenses, and verifier calibration.

If kept in a monorepo, a top-level contracts directory may hold generated OpenAPI/event artifacts, but generated files must have a single source and should not become parallel hand-maintained contracts.

## 19. Quality targets

| Area | Target |
|---|---|
| API non-upload latency | p95 under 300 ms |
| Plan availability | p95 under 60 seconds |
| SSE delivery | under 2 seconds from occurrence |
| 50-image listing | under 400 ms |
| Initial scale | 50 running jobs; 50,000 accepted images/job |
| API availability | 99.5% monthly initially |
| Web LCP | p75 at or below 2.5 seconds |
| Web INP | p75 at or below 200 ms |
| Web CLS | at or below 0.1 |
| App-shell initial JavaScript | approximately 200 KB gzipped or less |

These are design goals to validate with telemetry and load tests, not contractual guarantees.

## 20. Recommended implementation sequence

1. Establish backend domain contracts, state machine, PostgreSQL tenancy/RLS, auth, and OpenAPI.
2. Build the web shell, generated client, authentication, workspace/project flows, and upload pipeline.
3. Implement planner/estimator with fake providers, plan versions, approval, credits, and SSE.
4. Implement the shard engine with fake generation, idempotency, retries, budgets, checkpoints, and the base GPU-provider contract.
5. Add the Kaggle pull worker and provider for development, then real generator adapters, labeling, core verification checks, decisions, and provenance.
6. Build preview, run monitor, Explorer, image detail, and review queue.
7. Add finalization, reports, gaps, deterministic exports, and webhooks.
8. Harden with calibration, golden sets, resilience/load tests, retention, observability, and production deployment.

Each slice should be vertically testable through both deployables before adding the next provider or screen.

## 21. Open architectural decisions

- The detailed database schema and indexing/partitioning plan must be reconciled with database.md.
- Final planner provider/model must be benchmarked on golden prompts.
- Generator, embedder, labeler, and verifier checkpoints require quality and license review.
- Kaggle integration depends on changeable external terms, quotas, accelerator availability, session behavior, and experimental Jupyter connectivity; validate them before development use and keep Kaggle out of commercial routing.
- Verification weights and thresholds require real review data and versioned calibration.
- Credit pricing and monetary conversion remain a business decision.
- Final product name, brand assets, typography licensing, and notification channels remain open.
- Optional C2PA signing, video support, richer mask editing, and email digests are post-v1 extensions.

