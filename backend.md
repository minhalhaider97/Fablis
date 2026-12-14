# DataLift Backend Specification

**Version:** 1.0 (design spec) · **Status:** Draft for implementation
**Companion docs:** `database.md` (schema), `frontend.md` (UI)
**Working name:** DataLift (rename freely; nothing below depends on it)

---

## 1. Purpose and scope

DataLift is a platform that **creates and inspects image datasets for computer-vision training**. A user describes a dataset in plain language, attaches reference images, and states a count. The system:

1. **Plans** the work (planner), shows the plan, and **waits for approval**.
2. Optionally runs a small **preview**.
3. **Generates** images in one or more chained stages (create, edit, composite, vary).
4. **Auto-labels** them.
5. **Verifies** every image against the user's references and rule checks.
6. **Selects** accepted images, produces a **quality report and gap report**, and **exports** YOLO/COCO/image-folder datasets.

### In scope (v1)
- Image datasets with labels of type `classification`, `bbox`, or `mask`.
- Multi-user workspaces, projects, jobs, approval flow, review queue, credits and budget caps, exports, webhooks, API keys.
- Pluggable generator, labeler, and embedder adapters.

### Out of scope (v1)
- Text, audio, tabular, 3D data. Video is a planned extension (the stage and verifier model is frame-based and can carry it).
- Training detection models. DataLift inspects data quality; it does **not** train models and does **not** predict mAP gains (see §11.7 on what the scores do and do not mean).
- Billing/payment processing. The backend exposes a **credit ledger**; converting money to credits is a business layer outside this spec.

---

## 2. Design principles

| # | Principle | Consequence |
|---|---|---|
| P1 | **Approval before expense** | No generation starts without an explicit approval record. Preview and checkpoints add further gates. |
| P2 | **Cheap checks first** | Verification runs in cost order and exits early on a hard failure. |
| P3 | **Independent judges** | The model that generates an image never grades it. Cross-check labelers must differ from the primary labeler. |
| P4 | **Everything idempotent and resumable** | Work is split into shards keyed by content hash; retries and resumes never duplicate output or cost. |
| P5 | **Provenance everywhere** | Every image records its parent, stage, adapter, version, seed, prompt, and params. Every generated image is flagged synthetic. |
| P6 | **Tenant isolation by default** | Every tenant table carries `workspace_id`; Postgres row-level security backs the application checks. |
| P7 | **Honest scores** | Scores are quality indicators with documented thresholds, calibrated and audited over time. They are not accuracy guarantees. |
| P8 | **Swappable backends** | Generators, labelers, embedders, and the planner LLM sit behind interfaces; none is hard-wired. |

---

## 3. Architecture

```
                         ┌────────────────────────────┐
   Browser (Next.js) ───►│  API (FastAPI, stateless)  │──► PostgreSQL
   API clients / keys    │  REST + SSE + webhooks     │──► Redis (cache, queue, streams)
                         └──────────┬─────────────────┘──► S3-compatible object storage
                                    │ enqueue
                          ┌─────────▼──────────┐
                          │   Celery broker    │
                          └─┬───┬────┬────┬────┘
        ┌───────────────────┘   │    │    └───────────────────┐
 ┌──────▼──────┐  ┌─────────────▼┐ ┌─▼────────────┐  ┌────────▼───────┐
 │ planner     │  │ generate     │ │ verify       │  │ export /        │
 │ workers     │  │ workers      │ │ workers      │  │ maintenance     │
 │ (LLM calls) │  │ cpu + remote │ │ (CPU, ONNX)  │  │ workers         │
 └─────────────┘  │ GPU adapters │ └──────────────┘  └─────────────────┘
                  └──────┬───────┘
                         ▼
          Remote GPU workers / hosted image APIs (via adapters)
```

### Components
- **API service**: FastAPI, stateless, horizontally scalable. Owns auth, validation, state transitions, SSE streams, presigned URLs.
- **Workers (Celery)**: separate queues per workload type (§17). Workers are the only place heavy computation happens.
- **PostgreSQL**: system of record (see `database.md`).
- **Redis**: Celery broker, SSE event streams (Redis Streams), rate-limit counters, short-lived caches, distributed locks.
- **Object storage**: all image bytes, masks, embedding shards, exports, reports. The DB stores keys only.
- **Adapters**: Python plugins with strict interfaces (§9). Heavy GPU adapters run as **remote workers** reached over HTTP, so the platform itself can run on CPU-only machines.

---

## 4. Technology stack

Pin exact versions in `pyproject.toml`/lockfile; the list below fixes **choices**, not version numbers.

| Concern | Choice |
|---|---|
| Language | Python 3.11+ |
| Web framework | FastAPI + Uvicorn (Gunicorn process manager in prod) |
| Validation / schemas | Pydantic v2 (single source of truth for API + task spec + plan) |
| ORM / migrations | SQLAlchemy 2.0 (async) + Alembic |
| Database | PostgreSQL (current supported major) |
| Queue | Celery + Redis |
| Events | Redis Streams → SSE |
| Object storage | S3 API (AWS S3, or MinIO for self-hosting) |
| Image ops | OpenCV, Pillow, NumPy, scikit-image |
| Embeddings / vision | PyTorch for model loading; ONNX Runtime/OpenVINO for CPU inference where exported |
| Similarity search | FAISS (in worker memory, per job) |
| Generation libs | `diffusers` (in remote GPU workers), OpenCV procedural effects (CPU) |
| LLM planner | Provider-agnostic interface; default configurable via `PLANNER_PROVIDER` / `PLANNER_MODEL` (any vision-capable model with structured output) |
| Auth | Argon2id password hashing; JWT access tokens; rotating opaque refresh tokens |
| Observability | OpenTelemetry (traces), Prometheus (metrics), Grafana, structured JSON logs, Sentry |
| Testing | pytest, hypothesis, schemathesis (OpenAPI contract tests), testcontainers |
| Lint/type | ruff, mypy (strict on `core/`) |
| Packaging | Docker; docker-compose for dev/self-host; Kubernetes optional |

---

## 5. Domain glossary

| Term | Meaning |
|---|---|
| **Workspace** | Tenant boundary. Owns members, credits, projects. |
| **Project** | Groups related jobs and reusable reference assets. |
| **Asset** | A user-uploaded file (reference photo, background, cutout, real damage sample). |
| **Job** | One dataset request, from prompt to export. Has a state machine (§6). |
| **Task spec** | Structured interpretation of the prompt: classes, label type, count, variations, quality level. |
| **Plan** | Versioned proposal derived from the task spec: stages, feasibility, estimates, risks, questions. |
| **Stage** | One generation step of type `create`, `edit`, `composite`, or `vary`. Stages chain. |
| **Item** | A logical thing in a dataset (e.g., one car). Items can have several **views** (front/back/left/right). |
| **Run** | Execution of a stage. Kind `preview` or `full`. |
| **Shard** | A small batch of images processed as one idempotent task. |
| **Check** | One verification test (V01…V14, §11). |
| **Decision** | Accept / reject / review outcome for an image. |
| **Credit** | Abstract compute unit used for estimates, holds, and debits. |

---

## 6. Job lifecycle

### 6.1 States

`draft` · `planning` · `needs_input` · `plan_ready` · `preview_running` · `preview_ready` · `queued` · `running` · `awaiting_checkpoint` · `paused_budget` · `finalizing` · `completed` · `failed` · `cancelled` · `expired`

Terminal: `completed`, `cancelled`, `expired`. `failed` is terminal unless retried.

### 6.2 Transitions (enforced server-side; anything else returns `409 invalid_state_transition`)

| From | To | Trigger |
|---|---|---|
| `draft` | `planning` | Job created with prompt (auto) |
| `planning` | `plan_ready` | Planner returns a valid plan with no blocking questions |
| `planning` | `needs_input` | Planner returns blocking questions |
| `planning` | `failed` | Planner error after retries |
| `needs_input` | `planning` | User submits answers |
| `plan_ready` | `planning` | User revises the plan (new plan version) |
| `plan_ready` | `preview_running` | User requests preview |
| `plan_ready` | `queued` | User approves plan |
| `plan_ready` / `preview_ready` / `needs_input` | `expired` | Plan expiry reached |
| `plan_ready` / `preview_ready` / `needs_input` / `draft` | `cancelled` | User cancels |
| `preview_running` | `preview_ready` | Preview shards complete |
| `preview_running` | `failed` / `paused_budget` | Error / preview budget hit |
| `preview_ready` | `queued` | User approves full run |
| `preview_ready` | `planning` | User revises the plan |
| `queued` | `running` | Worker picks up the job |
| `running` | `awaiting_checkpoint` | Stage with `checkpoint_after=true` finished, or a stage gate failed |
| `running` | `paused_budget` | Spend reached the cap |
| `running` | `finalizing` | Last stage finished |
| `running` | `failed` / `cancelled` | Unrecoverable error / user cancels |
| `awaiting_checkpoint` | `running` | User approves checkpoint |
| `awaiting_checkpoint` | `finalizing` | User chooses "stop here, keep results" |
| `awaiting_checkpoint` | `cancelled` | User cancels |
| `paused_budget` | `running` | User raises cap (requires credits) |
| `paused_budget` | `finalizing` / `cancelled` | User stops / cancels |
| `finalizing` | `completed` / `failed` | Selection, report, and index finished / error |
| `failed` | `queued` | User retries (resumes from the failed stage; completed shards are not repeated) |

Every transition writes a `job_state_events` row and publishes an SSE event.

### 6.3 Plan expiry
Unapproved plans expire after `PLAN_TTL_HOURS` (default 72). Expiry exists because estimates (prices, adapter availability, acceptance rates) go stale. An expired job can be **cloned** into a new draft.

---

## 7. Task spec and plan contracts

Both are Pydantic models; the JSON below is the wire format. `schema_version` is mandatory so old jobs remain readable.

### 7.1 Task spec

```json
{
  "schema_version": "1.0",
  "use_case": "Detect damaged cars from four sides",
  "classes": [
    {"name": "dent",    "kind": "defect", "description": "Visible panel deformation"},
    {"name": "crack",   "kind": "defect"},
    {"name": "scratch", "kind": "defect"},
    {"name": "dust",    "kind": "defect"}
  ],
  "label_type": "bbox",
  "target_count": 400,
  "count_semantics": "items",
  "multi_view": {"enabled": true, "views": ["front", "rear", "left", "right"]},
  "variations": {
    "lighting": ["daylight", "overcast"],
    "severity": ["light", "medium", "heavy"],
    "custom": [{"name": "panel", "values": ["door", "bumper", "fender"]}]
  },
  "quality_level": "balanced",
  "split": {"train": 0.8, "val": 0.1, "test": 0.1},
  "constraints": {"max_budget_credits": null, "forbidden": []},
  "references": ["<asset_id>", "<asset_id>"]
}
```

Field rules:
- `label_type`: `classification` | `bbox` | `mask`.
- `count_semantics`: `images` (target = accepted images) or `items` (target = logical items; images = items × views).
- `quality_level`: `fast` | `balanced` | `strict` (controls verification depth and thresholds, §11.5).
- `references`: 0–100 asset ids belonging to the same workspace. Per the December 3 recovery plan, text-to-image creation may omit references; edits and source-dependent variation require references or real earlier-stage inputs. No-reference plans use `reference_mode=none` and contain no reference observations.
- Caps (v1, configurable): `target_count` ≤ 50,000 accepted images per job; ≤ 100 references.

### 7.2 Plan

```json
{
  "schema_version": "1.0",
  "plan_id": "<uuid>", "job_id": "<uuid>", "version": 2,
  "understanding": {
    "summary": "400 cars × 4 views; one view each gets a dent, a crack, dust; one stays clean.",
    "task_spec": { "...": "as §7.1" }
  },
  "stages": [
    {
      "index": 0,
      "type": "edit",
      "name": "Add damage to car photos",
      "adapter_id": "diffusers_inpaint",
      "input_from": "references",
      "params": {
        "assignment": {"mode": "per_view_distinct",
                       "classes_by_view": {"front": "dent", "left": "crack", "rear": "dust", "right": null}},
        "mask_source": "panel_segmentation",
        "severity_distribution": {"light": 0.3, "medium": 0.5, "heavy": 0.2}
      },
      "target_outputs": 1200,
      "checkpoint_after": false,
      "gates": {"min_accept_rate": 0.35}
    }
  ],
  "feasibility": {
    "rating": "partial",
    "score": 0.58,
    "reasons": [
      {"factor": "dent_realism", "impact": "negative", "note": "Dents depend on reflections; hardest damage type to render believably."},
      {"factor": "object_clarity", "impact": "positive", "note": "Cars are well covered by detectors and segmenters."}
    ]
  },
  "estimates": {
    "generated_images":  {"low": 1500, "high": 2600},
    "accepted_images":   {"low": 1000, "high": 1300},
    "credits":           {"low": 900,  "high": 1800},
    "duration_minutes":  {"low": 60,   "high": 180},
    "confidence": "low",
    "basis": "defaults"
  },
  "risks": [
    {"id": "R1", "severity": "medium",
     "text": "Synthetic dents may not match real dents.",
     "mitigation": "Preview samples; add real dent photos as references."}
  ],
  "questions": [
    {"id": "Q1", "text": "Do you have real damaged-car photos to use as references?",
     "options": ["Yes, I'll upload", "No"], "default": "No", "blocking": false}
  ],
  "assumptions": [{"text": "Scratch class is excluded from the per-car pattern; added as extra variation."}],
  "expires_at": "2026-12-04T10:00:00Z"
}
```

Rules:
- `stage.type` ∈ `create | edit | composite | vary`. `input_from` is `"references"` or the integer index of an earlier stage.
- `feasibility.rating` ∈ `good | partial | poor`.
- `estimates` are always **ranges**. `confidence` is `high` only when `basis = "history"` and ≥ `HISTORY_MIN_RUNS` (default 5) comparable completed stage runs exist for the same stage type + adapter + class set; otherwise `low` or `medium`.
- A plan with any `blocking: true` question cannot be approved until answered.
- `poor` feasibility does not block approval, but the approve call requires `acknowledge_poor_feasibility: true`.

---

## 8. Planner service

### 8.1 Responsibilities
1. Read prompt + reference images (as image inputs) + workspace defaults.
2. Produce a **task spec** and a **plan** that validate against the Pydantic models.
3. Rate feasibility, estimate cost/time, list risks, ask only questions that change the plan materially.
4. Re-plan on user revision or answers, producing **a new plan version** (old versions are kept).

### 8.2 Implementation rules
- **Structured output only.** The LLM must return JSON matching the plan schema (tool/function calling or constrained JSON). Output is validated; on failure retry up to 2 times with the validation error appended; then fail with `planner_invalid_output`.
- **The LLM never executes anything.** Its output is data. Adapter IDs must exist in the registry and be enabled for the workspace; unknown IDs fail validation.
- **Cost numbers come from code, not the LLM.** The planner proposes stages and counts; the `EstimatorService` computes credits, time, and accept-rate ranges from adapter `cost_model` and history. The LLM may not write numbers into `estimates`.
- **Feasibility is a hybrid**: LLM proposes factors; the service maps them to a score using a fixed rubric table (`feasibility_rubric.yaml`) so scores are stable and testable.
- **Minimal questions**: at most 3 questions per plan; defaults must be provided; only `blocking` when the answer changes the stage list or label type.
- **Safety screen**: prompts and references pass a content-policy classifier before planning. Disallowed requests end in `failed` with `policy_violation`.
- **Audit**: each LLM call is stored in `planner_calls` (model, tokens, latency, cost, request hash).
- **Determinism for tests**: planner provider is mockable; golden-prompt tests assert schema validity and rubric outputs.

### 8.3 Revision
`POST /jobs/{id}/plan/revise` accepts either:
- `instruction` (natural language: "make dents more subtle, add overcast lighting"), or
- `patch` (JSON Merge Patch over editable fields: counts, classes, stages' adapters, checkpoints, quality level).

The service validates, re-plans, increments `version`, and returns the new plan with a `diff` against the previous version.

### 8.4 Estimator service
```
credits(stage) = Σ over candidates: adapter.cost_per_unit
candidates     = target_outputs / expected_accept_rate × OVERGEN_FACTOR   (default 1.2)
expected_accept_rate = history median for (stage_type, adapter, class set) if ≥ N runs
                       else adapter default by class kind
range          = [candidates_low, candidates_high] from accept-rate p25/p75 (history)
                 or default ±35% when basis = "defaults"
duration       = candidates × adapter.seconds_per_unit / parallelism
```
Verification, labeling, embedding costs are added from their own `cost_model` entries.

---

## 9. Adapter framework

### 9.1 Registry
Adapters register in the `adapters` table (see `database.md`) with: `id`, `kind` (`generator|labeler|embedder|verifier|llm`), `version`, `capabilities`, `cost_model`, `config_schema`. Workspaces may enable/disable adapters and provide config (secrets by reference to the secret manager, never stored in plaintext columns).

### 9.2 Interfaces

```python
class GeneratorAdapter(Protocol):
    id: str
    version: str
    modes: frozenset[Literal["create", "edit", "composite", "vary"]]

    def validate_params(self, params: dict) -> list[Issue]: ...
    def estimate(self, params: dict, n: int) -> CostEstimate: ...
    def run(self, batch: GenBatch) -> Iterator[GenResult]: ...
    # GenResult: image bytes, optional mask bytes, seed, adapter metadata

class LabelerAdapter(Protocol):
    id: str; version: str
    outputs: frozenset[Literal["bbox", "mask", "class"]]
    def label(self, images: list[ImageRef], classes: list[ClassDef]) -> list[LabelResult]: ...

class EmbedderAdapter(Protocol):
    id: str; version: str; dim: int
    scope: frozenset[Literal["global", "crop"]]
    text_aligned: bool
    def embed_images(self, images: list[ImageRef]) -> np.ndarray: ...
    def embed_text(self, texts: list[str]) -> np.ndarray: ...   # only if text_aligned
```

### 9.3 Built-in adapters (v1)

| Adapter id | Kind | Runs on | Purpose |
|---|---|---|---|
| `procedural_cv` | generator (edit, composite, vary) | CPU | Dust/grime/scratch overlays, procedural cracks, cutout-on-background compositing with edge blending, lighting/color/blur variation |
| `diffusers_inpaint` | generator (edit) | Remote GPU | Masked region editing (dents, cracks, stains) |
| `diffusers_t2i` | generator (create) | Remote GPU | Scenes from prompts + style references |
| `api_image_edit` | generator (create, edit) | Hosted API | Optional third-party editing/generation API |
| `open_vocab_detector` | labeler (bbox) | CPU/remote | Text-prompted object boxes (Grounding-DINO/OWL-style) |
| `segmenter` | labeler (mask) | CPU/remote | Masks from boxes/points (SAM-style); also panel segmentation for edit regions |
| `crosscheck_detector` | labeler (bbox, class) | CPU | A **different** pretrained detector (YOLO-style) used only for agreement checks |
| `dinov2_small` | embedder (global, crop) | CPU | Appearance/structure similarity, domain gap, diversity |
| `clip_b32` | embedder (global, crop, text-aligned) | CPU | Text-image checks for class presence |
| `mistral_multimodal_embed` | embedder (experimental) | CPU/GPU | Optional; evaluated against the two above before any default use |

Model names are examples of the **model family**; exact checkpoints, licenses, and versions are set in adapter config and must be reviewed for commercial use before enabling.

### 9.4 Remote GPU worker contract
So the platform runs without a local GPU, GPU adapters talk to a worker over HTTPS:

- `POST /v1/jobs` body: `{adapter, params, inputs: [{presigned_get_url, mask_url?}], outputs: [{presigned_put_url}], seeds, callback_url}`; auth: bearer + HMAC signature over the body with timestamp (reject skew > 5 min).
- `GET /v1/jobs/{id}` → `queued|running|succeeded|failed`, progress, per-image results.
- Worker never receives credentials; only short-lived presigned URLs (TTL 30 min).
- Platform treats timeouts as transient errors (shard retry).

### 9.5 Adapter errors
Classified `transient` (retry with backoff) or `permanent` (fail the shard, mark images failed, continue). Rate-limit responses from providers are transient with `Retry-After` honored.

---

## 10. Pipeline execution engine

### 10.1 Stage execution

For stage *k* of a full or preview run:

1. **Inputs**: references (stage 0) or accepted images from stage *k-1* (for `preview`, only accepted preview images).
2. **Candidate count**: `target_outputs / expected_accept_rate × OVERGEN_FACTOR`, capped by `candidates_cap` (default 3× target) and by remaining budget.
3. **Sharding**: split into shards (default 16 images CPU adapters, 8 GPU adapters). One `shard_tasks` row per shard.
4. **Per shard** (one Celery task): generate → auto-label → compute embeddings → run verification chain (§11) → write images, labels, results, decisions → update stage counters → debit credits → publish progress event.
5. **Completion**: stage finishes when accepted ≥ target, or candidates cap reached, or budget cap hit.
6. **Gate evaluation**: if `accept_rate < gates.min_accept_rate`, the job moves to `awaiting_checkpoint` with a `gate_failed` warning, even when `checkpoint_after=false`. This stops wasted spend on a failing stage.
7. **Checkpoint**: if `checkpoint_after=true` (or gate failed), the job waits for approval before stage *k+1*. Later stages never see rejected images.

### 10.2 Caching and idempotency
```
cache_key = sha256(workspace_id, stage_type, adapter_id, adapter_version,
                   canonical_json(params), input_content_hashes, seed)
```
- Before running a shard, look up `artifact_cache`; hit → reuse outputs, charge **0 credits** for generation (verification re-runs if verifier version changed).
- Changing stage *k* params invalidates only stage *k* and later; earlier stages stay cached.
- Shard tasks are idempotent: `(stage_run_id, shard_index)` is unique; a re-delivered task detects `succeeded` and exits.

### 10.3 Retries
- Shard retry: 3 attempts, exponential backoff with jitter (base 10 s, cap 5 min).
- After attempts are exhausted the shard is `failed`; the stage can finish `completed_partial` if accepted count still meets ≥ 80% of target (configurable); otherwise the stage fails and the job moves to `failed` (retryable).
- Workers acknowledge late (`acks_late`) with visibility timeout above the longest shard duration.

### 10.4 Budget and credits
- **Approval creates a hold**: `hold = min(user cap, estimates.credits.high × 1.25)`; ledger entry `hold`.
- **Debit per shard** at shard completion; unused hold released at end (`release`).
- **Cap** (`budget_cap_credits`): when spend ≥ cap → `paused_budget`. Warning event at 80%.
- **Insufficient credits**: approval fails with `402 insufficient_credits`.
- Credits are `numeric(14,4)`; ledger is append-only (§ `database.md`).

### 10.5 Preview
- Runs the **whole stage chain** on `PREVIEW_COUNT` (default 5, max 8) items, using the same adapters and verification as the full run.
- Preview images are `is_preview = true`; they are **not** reused in the full run (they are marked `superseded` after approval). Preview cost is charged, shown in the plan.
- Output includes per-image verification results so users see why something would be rejected.

### 10.6 Multi-stage chains
- Each stage stores `parent_image_id` links so the full chain (create → edit) is traceable.
- Stage *k+1* receives parent labels/masks as inputs (e.g., stage 0 object masks become stage 1 edit regions).
- A failing early stage is caught before expensive later stages (accept gates + checkpoints).

### 10.7 Finalizing
After the last stage: finalize image statuses, balance classes per config, compute batch metrics, write `job_reports`, generate `gap_recommendations`, build the embedding index, send notifications/webhooks, release unused credits, move to `completed`.

---

## 11. Verification (the DataLift core)

### 11.1 Principles
- Define "good" relative to the **user's reference images** plus explicit rules.
- Run checks in cost order; hard failures short-circuit.
- Use **independent** models for labeling and for judging.
- Store every check result with details (needed for the UI, audits, and calibration).

### 11.2 Check catalog

| ID | Name | Method | Severity | Applies to |
|---|---|---|---|---|
| V01 | Format integrity | Decodes; dimensions within limits; not blank/near-constant | hard | all |
| V02 | Exact duplicate | SHA-256 + perceptual hash within job | hard | all |
| V03 | Near duplicate | Embedding cosine similarity above threshold within job (FAISS) | soft | all |
| V04 | Outside-mask unchanged | Pixel difference outside edit mask below tolerance | hard | `edit` |
| V05 | Edit strength | Change magnitude **inside** mask within [min, max] band (too weak = failed edit; too strong = destroyed region) | soft (hard at extremes) | `edit` |
| V06 | Crop class match | Text-aligned embedding of the masked/box crop agrees with claimed class vs. alternatives | soft | defect and object classes |
| V07 | Detector agreement | IoU between primary labeler box and cross-check detector box ≥ threshold; class agrees | soft | `bbox`/`mask` |
| V08 | Box plausibility | Box size, aspect ratio, position, count compared with distributions from the references | soft | `bbox`/`mask` |
| V09 | Global domain gap | Distance of image embedding to the reference embedding distribution (DINOv2) | soft | all |
| V10 | Crop domain gap | Same, for the crop of the labeled region; vs. real-sample crops if provided | soft | defect classes |
| V11 | Diversity/coverage contribution | Marginal contribution to variation coverage (e.g., lighting × severity cells) | soft | batch-aware |
| V12 | Label geometry | Boxes in bounds, area > min, mask non-empty, no degenerate shapes | hard | all labeled |
| V13 | Provenance consistency | Parent chain complete; item/view assignment matches plan; unintended views unchanged | hard | multi-view/multi-stage |
| V14 | Content safety | Policy classifier on output | hard | all |

### 11.3 Execution order (cheap → expensive)
`V01 → V02 → V12 → (embeddings once) → V04 → V05 → V13 → V08 → V03 → V09 → V10 → V11 → V07 → V06 → V14`

Depth by quality level:

| Level | Checks run |
|---|---|
| `fast` | V01, V02, V12, V04, V05, V13, V09, V14 |
| `balanced` | all except V06 on non-defect classes; V07 on every image |
| `strict` | all checks on every image; V06 + V07 mandatory; second labeler pass on grey-zone images |

### 11.4 Scores
Each soft check returns `score ∈ [0,1]` plus details. Per-image:

```
quality_score = Σ(w_i · s_i) / Σ(w_i)   over soft checks that ran
any hard check = fail  →  quality_score = 0, decision = reject
```
Default weights live in `verifier_checks.weight_default` and can be overridden per workspace.

### 11.5 Decision policy (initial defaults, must be calibrated; see §11.7)

| Level | Accept | Review (grey zone) | Reject |
|---|---|---|---|
| `fast` | score ≥ 0.55 | none | score < 0.55 |
| `balanced` | score ≥ 0.70 | 0.45 ≤ score < 0.70 | score < 0.45 |
| `strict` | score ≥ 0.80 | 0.60 ≤ score < 0.80 | score < 0.60 |

Review-zone images go to the **review queue** (§11.6) unless the workspace disables review, in which case they are rejected.

### 11.6 Review queue
- Items get a `reason`: `grey_zone`, `detector_disagreement`, `label_low_confidence`, `user_flagged`, `audit_sample`.
- Reviewer actions: accept, reject, edit label (box/mask/class). Edits create a new `labels` version with `source = human`; the previous version stays.
- Resolution writes an `image_decisions` row with `actor = user`.
- **Audit sampling**: `AUDIT_SAMPLE_RATE` (default 2%) of auto-accepted and 2% of auto-rejected images are routed to review *without revealing the system decision*. Human outcomes feed the **verifier audit estimate** (precision/recall with confidence intervals) per check and overall.

### 11.7 What the scores mean (and do not)
- Scores indicate: realism relative to references, label correctness, edit fidelity, diversity, rule compliance.
- Scores **do not** guarantee a detector trained on the data will improve. The product claims quality inspection.
- A **calibration** process (`calibration_runs`) compares check scores against (a) human decisions and (b) optionally downstream training outcomes supplied by researchers/customers, and proposes thresholds. Activating new thresholds is an explicit admin action and is versioned.
- Alert thresholds (default): estimated false-accept rate > 5% or reviewer override rate > 15% over a rolling 7-day window.

### 11.8 Batch-level metrics (job report)
- Acceptance funnel per stage (generated → passed hard checks → accepted / review / rejected).
- Class balance (counts, normalized entropy).
- Coverage matrix (class × variation values) with empty/under-filled cells.
- Domain-gap summary (Fréchet distance and MMD in DINOv2 space between accepted images and references).
- Diversity index (mean pairwise cosine distance; cluster entropy).
- Per-check pass rates and top failure reasons.
- Audit estimates (§11.6).

---

## 12. Gap report and follow-up jobs

After finalizing, the service compares **requested variation coverage** and **class balance** against what was accepted, and emits `gap_recommendations`, for example: "No accepted `crack` images under overcast lighting. Suggest 80 more."

`POST /jobs/{id}/gaps/{gap_id}/spawn` creates a **follow-up job** (`parent_job_id` set) whose task spec is pre-filled from the gap and references the parent's accepted images as inputs/references. It starts at `planning` and follows the normal approval flow.

---

## 13. Export

| Format | Contents |
|---|---|
| `yolo` | `images/{train,val,test}`, `labels/*.txt` (class + normalized xywh; segmentation polygons if mask), `data.yaml` |
| `coco` | `images/`, `annotations/{train,val,test}.json` (boxes; RLE or polygon masks) |
| `imagefolder` | `train/<class>/…` for classification |

Rules:
- Only `accepted` images (+ optionally `review` images with a flag) are exported.
- **Splits are grouped by item** (all views of a car stay in the same split) to avoid leakage; stratified by class where possible; deterministic via a stored seed.
- Every export includes `manifest.json`: image ids, sha256, provenance, `is_synthetic: true`, adapter versions, verifier versions, thresholds, job id, and the DataLift report summary.
- Images carry an embedded synthetic-provenance marker in metadata (XMP/EXIF field `DataLift:Synthetic=true`); optional C2PA signing is a later extension.
- Exports are built by a worker into a zip in object storage; download via presigned URL; expire after `EXPORT_TTL_DAYS` (default 7).

---

## 14. REST API

Base path `/api/v1`. JSON bodies. OpenAPI 3.1 is generated by FastAPI and is the contract for the frontend client generator.

### 14.1 Conventions
- **Auth**: `Authorization: Bearer <access_token>` or session cookie (browser, §16) or `X-API-Key` for machine access (scoped).
- **Tenant**: workspace is part of the path where relevant; the API verifies membership + role for every call.
- **Idempotency**: all non-GET create/approve endpoints accept `Idempotency-Key`; same key + same body returns the original response (stored 24 h); same key + different body → `422 idempotency_mismatch`.
- **Pagination**: cursor-based: `?limit=50&cursor=…`; response `{items, next_cursor}`. Max `limit` 200.
- **Filtering/sorting**: documented per endpoint via query params.
- **Errors**: RFC 9457 `application/problem+json` with a stable `code` (§14.4).
- **Times**: ISO 8601 UTC. **IDs**: UUIDs.
- **Optimistic concurrency**: mutable resources return `ETag`; updates may send `If-Match` (`412` on mismatch).

### 14.2 Endpoints

**Auth and account**
| Method | Path | Description |
|---|---|---|
| POST | `/auth/register` | Email + password |
| POST | `/auth/login` | Returns session (cookie) / tokens |
| POST | `/auth/refresh` | Rotates refresh token |
| POST | `/auth/logout` | Revokes session |
| GET | `/auth/oauth/{provider}/start`, `/callback` | OAuth sign-in |
| POST | `/auth/password/forgot`, `/reset` | Reset flow |
| POST | `/auth/email/verify` | Verify email |
| GET/PATCH | `/me` | Profile |

**Workspaces**
| Method | Path | Description |
|---|---|---|
| GET/POST | `/workspaces` | List / create |
| GET/PATCH/DELETE | `/workspaces/{wid}` | Read / update / soft-delete (owner) |
| GET/POST | `/workspaces/{wid}/members`, `/invitations` | List, invite |
| PATCH/DELETE | `/workspaces/{wid}/members/{uid}` | Change role / remove |
| GET/POST/DELETE | `/workspaces/{wid}/api-keys` | Manage keys (secret shown once) |
| GET | `/workspaces/{wid}/credits` | Balance + holds |
| GET | `/workspaces/{wid}/credits/ledger` | Ledger entries |
| GET/POST/PATCH/DELETE | `/workspaces/{wid}/webhooks` | Webhook endpoints |
| GET | `/workspaces/{wid}/adapters` | Adapters available + enabled |
| PATCH | `/workspaces/{wid}/adapters/{aid}` | Enable/disable/config |
| GET | `/workspaces/{wid}/jobs` | Jobs across projects. Filters: `state` (repeatable), `needs_attention=true` (states `needs_input, plan_ready, preview_ready, awaiting_checkpoint, paused_budget, failed`), `project_id`, `q`; sorted by `state_changed_at` |
| GET | `/workspaces/{wid}/events` | **SSE** stream of workspace-level events (`job.state_changed`, `notification.created`, `export.ready`) for the dashboard and notifications |
| GET | `/me/notifications` | Notifications for the current user in a workspace (`?workspace_id=`, `?unread=true`) |
| POST | `/notifications/{id}/read`, `/me/notifications/read-all` | Mark read |
| GET | `/config` | Public limits for client validation (max upload size/pixels, max references, max target count, allowed MIME types, plan TTL) |

**Projects and assets**
| Method | Path | Description |
|---|---|---|
| GET/POST | `/workspaces/{wid}/projects` | List / create |
| GET/PATCH/DELETE | `/projects/{pid}` | Read / update / archive |
| POST | `/projects/{pid}/assets/uploads` | Create presigned upload(s): `[{filename, mime, bytes, sha256}]` |
| POST | `/assets/{aid}/complete` | Confirm upload; triggers validation (magic bytes, size, EXIF strip, privacy scan) |
| GET | `/projects/{pid}/assets` | List |
| DELETE | `/assets/{aid}` | Soft-delete |

**Jobs and plans**
| Method | Path | Description |
|---|---|---|
| POST | `/projects/{pid}/jobs` | Create job: `{prompt, reference_asset_ids, overrides?}` → `planning` |
| GET | `/projects/{pid}/jobs` | List (filter by state) |
| GET | `/jobs/{jid}` | Job detail (state, counters, current plan summary, spend) |
| POST | `/jobs/{jid}/answers` | Answer planner questions → `planning` |
| POST | `/jobs/{jid}/plan/revise` | Revise via `instruction` or `patch` → new version |
| GET | `/jobs/{jid}/plans`, `/plans/{version}` | Plan history / one version (with diff) |
| POST | `/jobs/{jid}/plans/{version}/approve` | Approve → `queued`. Body: `{budget_cap_credits?, acknowledge_poor_feasibility?}` |
| POST | `/jobs/{jid}/preview` | Request preview → `preview_running` |
| POST | `/jobs/{jid}/preview/approve` | Approve full run after preview → `queued` |
| POST | `/jobs/{jid}/checkpoints/{stage_index}/approve` | Continue after checkpoint |
| POST | `/jobs/{jid}/stop` | From checkpoint/budget pause: finalize with current results |
| PATCH | `/jobs/{jid}/budget` | Raise/lower cap (resumes `paused_budget` when raised) |
| POST | `/jobs/{jid}/cancel` | Cancel (holds released) |
| POST | `/jobs/{jid}/retry` | Retry failed job |
| POST | `/jobs/{jid}/clone` | Clone into new draft (for expired/completed) |
| GET | `/jobs/{jid}/stages` | Stage runs with counters, spend, gates |
| GET | `/jobs/{jid}/events` | **SSE** stream (§15) |
| GET | `/jobs/{jid}/metrics` | Time series for run monitor |

**Images, labels, review**
| Method | Path | Description |
|---|---|---|
| GET | `/jobs/{jid}/images` | Filters: `status, class, stage, item, view, score_min/max, failed_check, origin, preview`; sort by score/created |
| GET | `/jobs/{jid}/images/facets` | Counts per filter value (status, class, stage, view, failed check) for the current filter set |
| GET | `/jobs/{jid}/items`, `/items/{iid}` | Items with their views |
| GET | `/images/{id}` | Detail: URLs, labels, check results, provenance chain, decisions |
| PATCH | `/images/{id}/decision` | User decision: `accepted`, `rejected`, or `review` (flag for review). Also used by the UI's undo (re-applies the previous decision) |
| PATCH | `/images/{id}/labels` | Edit labels (creates new version) |
| POST | `/jobs/{jid}/images:bulk-decision` | Bulk accept/reject by ids or filter |
| GET | `/jobs/{jid}/review-queue` | Open review items (priority ordered) |
| POST | `/review-items/{id}/resolve` | Resolve with decision/label edit |

**Reports and exports**
| Method | Path | Description |
|---|---|---|
| GET | `/jobs/{jid}/report` | Latest report |
| GET | `/jobs/{jid}/gaps` | Gap recommendations |
| POST | `/jobs/{jid}/gaps/{gid}/spawn` | Create follow-up job |
| POST | `/jobs/{jid}/exports` | Request export `{format, splits, include_review?}` |
| GET | `/exports/{id}` | Status + download URL |

**Operational**: `GET /healthz`, `GET /readyz` (public, minimal); `/metrics` (internal network only).

### 14.3 Key request/response notes
- `POST /projects/{pid}/jobs` returns `201` with `{job, state:"planning"}` immediately; the plan arrives via SSE/poll.
- `POST …/plans/{version}/approve` returns `202` with the updated job (`queued`). Approving a plan that is not the **current** version returns `409 stale_plan`.
- Approvals write `plan_approvals` rows (who, when, version, cap).
- Image URLs in responses are **presigned** with short TTL (default 15 min); clients refetch on expiry.

### 14.4 Error codes (non-exhaustive)
`validation_failed`, `unauthenticated`, `forbidden`, `not_found`, `invalid_state_transition`, `stale_plan`, `plan_expired`, `blocking_questions_open`, `poor_feasibility_unacknowledged`, `insufficient_credits`, `budget_exceeded`, `adapter_unavailable`, `planner_invalid_output`, `policy_violation`, `upload_rejected`, `rate_limited`, `idempotency_mismatch`, `precondition_failed`, `internal_error`.

### 14.5 Rate limits (defaults, configurable)
Per user: 600 req/min. Per workspace: 20 plan creations/hour, 5 concurrent running jobs. Upload endpoints: 120 req/min. `429` with `Retry-After`.

### 14.6 Webhooks
Events: `job.plan_ready`, `job.needs_input`, `job.preview_ready`, `job.awaiting_checkpoint`, `job.paused_budget`, `job.completed`, `job.failed`, `export.ready`. Payload signed with HMAC-SHA256 (`X-DataLift-Signature`, `X-DataLift-Timestamp`). Retries with exponential backoff for 24 h; delivery log in `webhook_deliveries`.

---

## 15. Real-time events (SSE)

`GET /jobs/{jid}/events` → `text/event-stream`. Supports `Last-Event-ID` to resume (Redis Stream retention 24 h; fall back to `job_state_events` for state history). Heartbeat comment every 15 s.

| Event | Data (summary) |
|---|---|
| `job.state_changed` | `{from, to, reason}` |
| `plan.ready` | `{plan_version}` |
| `stage.started` | `{stage_index, run_kind}` |
| `stage.progress` | `{stage_index, generated, accepted, rejected, review, target, credits_spent, eta_seconds}` (throttled ≤ 2/s) |
| `image.created` | `{image_id, status, thumb_url, class?}` (throttled; sampled when rate is high) |
| `checkpoint.required` | `{stage_index, reason: "configured"|"gate_failed", accept_rate}` |
| `budget.warning` | `{spent, cap, percent: 80}` |
| `budget.paused` | `{spent, cap}` |
| `review.item_added` | `{count_open}` |
| `report.ready` / `export.ready` | ids |
| `error` | `{code, message, stage_index?}` |

Clients must tolerate missed events (idempotent updates keyed by counters) and fall back to polling `GET /jobs/{jid}` every 5 s if the stream drops.

**Workspace stream** (`GET /workspaces/{wid}/events`): same transport and resume rules, carrying only low-volume events: `job.state_changed` (with `job_id`, `to`), `notification.created` (`{id, type, job_id}`), and `export.ready`. Per-image and per-progress events are **never** sent on this stream. Behind a reverse proxy, disable response buffering for both SSE endpoints (for example `X-Accel-Buffering: no` on nginx) and keep idle timeouts above the 15 s heartbeat.

---

## 16. Authentication, authorization, security

### 16.1 Auth
- Passwords: Argon2id. Email verification required before creating workspaces/jobs.
- **Access token**: JWT, 15 min, claims `sub`, `sid` (session), `iat`, `exp`.
- **Refresh token**: opaque random, 30 days, **rotated on every use**, stored hashed, grouped by `family_id`; reuse of a rotated token revokes the whole family.
- **Browser sessions**: tokens set as `HttpOnly; Secure; SameSite=Lax` cookies on the app domain (API is reached through the frontend's same-origin proxy, see `frontend.md`). Mutating requests require a CSRF header (`X-CSRF-Token`, double-submit).
- **API keys**: `dl_live_<prefix>_<secret>`; stored hashed; scoped (`jobs:read`, `jobs:write`, `exports:read`, …); revocable; usage tracked.
- OAuth providers pluggable (Google, GitHub at launch).

### 16.2 Authorization (RBAC)

| Capability | viewer | editor | admin | owner |
|---|:-:|:-:|:-:|:-:|
| View projects, jobs, images, reports | ✓ | ✓ | ✓ | ✓ |
| Create jobs, upload assets, review images | | ✓ | ✓ | ✓ |
| Approve plans / checkpoints / budget | | ✓ | ✓ | ✓ |
| Manage exports | | ✓ | ✓ | ✓ |
| Manage members, API keys, webhooks, adapters | | | ✓ | ✓ |
| Credits and workspace deletion | | | | ✓ |

Optional per-workspace setting: **approval requires admin** for plans above a credit threshold.

### 16.3 Data security
- **Tenant isolation**: `workspace_id` on every tenant row; app sets `SET LOCAL app.workspace_id`; Postgres RLS policies enforce it as a second layer.
- **Object storage**: private bucket, keys namespaced by workspace; access only through presigned URLs (≤ 15 min GET, ≤ 30 min PUT).
- **Uploads**: allow `image/jpeg|png|webp`; verify magic bytes; max 25 MB and 8,000 px on the longest side; strip EXIF/GPS (retain sanitized copy of needed fields); decompress-bomb protection; optional antivirus scan hook.
- **Privacy scan**: detect faces and license plates in references; flag in `assets.privacy_flags`; user must confirm they hold rights before the job can be approved.
- **Secrets**: from environment/secret manager; adapter credentials referenced by `secret_ref`; never logged.
- **Transport**: TLS everywhere; HSTS; strict CORS (only the app origin).
- **Audit log** for sensitive actions (auth events, approvals, member and key changes, exports, deletions).
- **Synthetic provenance**: all generated images flagged `is_synthetic`; exports carry the marker; terms of use prohibit presenting synthetic damage images as real evidence (e.g., insurance claims).
- **Retention/deletion**: rejected image files purged after `REJECTED_RETENTION_DAYS` (default 30); workspace deletion queues a purge of all objects and rows after a grace period (default 14 days).
- **Dependency hygiene**: lockfiles, automated vulnerability scanning, SBOM in CI.

---

## 17. Workers and queues

| Queue | Tasks | Notes |
|---|---|---|
| `planner` | plan, revise, feasibility | I/O bound (LLM). Concurrency high. |
| `generate_cpu` | procedural/composite shards | CPU bound. |
| `generate_remote` | shards sent to GPU workers/APIs | Mostly waiting; concurrency high; rate-limited per provider. |
| `label` | auto-labeling shards | CPU or remote. |
| `verify` | embeddings + checks | CPU; models loaded once per process; ONNX/OpenVINO where available. |
| `finalize` | selection, report, gap, index | Per job. |
| `export` | export builds | I/O + CPU. |
| `maintenance` | expiry sweeper, retention purge, webhook retries, audit-sample routing, calibration, cache eviction | Celery beat schedule. |

Scheduled jobs:
- Plan expiry sweeper (every 5 min).
- Retention purge (daily).
- Artifact cache eviction (daily; LRU by `last_hit_at`, size cap per workspace).
- Verifier audit estimates (hourly).
- Orphaned upload cleanup (hourly).

Per-process model cache: embedders/labelers are loaded lazily and kept warm; memory limits per worker pool prevent OOM (`worker_max_memory_per_child`).

---

## 18. Object storage layout

```
s3://{bucket}/
  {workspace_id}/
    projects/{project_id}/assets/{asset_id}/original.{ext}
    projects/{project_id}/assets/{asset_id}/thumb_256.webp
    jobs/{job_id}/
      stages/{stage_index}/{run_kind}/images/{image_id}.png
      stages/{stage_index}/{run_kind}/thumbs/{image_id}.webp
      stages/{stage_index}/{run_kind}/masks/{image_id}.png
      embeddings/{model_id}/{scope}/shard_{n}.npy
      reports/report_v{n}.json
      exports/{export_id}/dataset.zip
```
Lifecycle rules: preview images expire after 7 days; export zips after `EXPORT_TTL_DAYS`; incomplete multipart uploads aborted after 1 day.

---

## 19. Observability and monitoring

### 19.1 Logs and traces
Structured JSON logs with `request_id`, `workspace_id`, `job_id`, `stage_index`, `shard_id`, `task_id`. OpenTelemetry traces span API → queue → worker → adapter. No image bytes or secrets in logs.

### 19.2 Metrics (Prometheus)
- `jobs_by_state` (gauge), `job_duration_seconds` (histogram by outcome)
- `stage_accept_rate{stage_type,adapter}`
- `shard_duration_seconds{adapter,queue}`, `shard_failures_total{adapter,error_class}`
- `verifier_check_latency_seconds{check_id}`, `verifier_check_fail_rate{check_id}`
- `queue_depth{queue}`, `queue_wait_seconds{queue}`
- `credits_debited_total`, `cost_per_accepted_image{adapter}`
- `cache_hit_ratio{stage_type}`
- `planner_latency_seconds`, `planner_invalid_output_total`, `llm_tokens_total`
- `sse_connections`, `sse_events_sent_total`
- `review_open_items`, `review_override_rate`, `audit_false_accept_estimate`
- `http_request_duration_seconds{route,status}`

### 19.3 Alerts (starting points)
- Queue wait p95 above target for 10 min.
- Shard failure rate > 10% for an adapter over 15 min (also: auto-disable adapter option).
- Stage accept rate drops > 25 percentage points vs. its 7-day median (generator or verifier regression).
- `audit_false_accept_estimate` > 5% or `review_override_rate` > 15% (7-day window).
- `cost_per_accepted_image` > 2× 7-day median.
- Planner invalid-output rate > 5%.
- Error budget burn on API availability SLO.

### 19.4 Quality monitoring of the verification system itself
1. **Golden set regression**: a fixed set of labeled images (clean, flawed edits, bad labels, duplicates). CI and a nightly job run all checks; expected outcomes must match; any drift fails the build.
2. **Audit sampling** (§11.6) gives live estimates of verifier precision/recall.
3. **Drift monitors**: embedding distribution of accepted images vs. references per job; label statistics (box size/aspect) vs. references.
4. **Calibration runs** on a schedule or on demand; thresholds only change through an explicit, versioned activation.

---

## 20. Configuration (environment variables)

| Variable | Purpose | Default |
|---|---|---|
| `DATABASE_URL` | Postgres DSN | — |
| `REDIS_URL` | Redis | — |
| `S3_ENDPOINT`, `S3_BUCKET`, `S3_ACCESS_KEY`, `S3_SECRET_KEY`, `S3_REGION` | Object storage | — |
| `JWT_SECRET` / key pair | Access token signing | — |
| `COOKIE_DOMAIN`, `APP_ORIGIN` | Cookies, CORS | — |
| `PLANNER_PROVIDER`, `PLANNER_MODEL`, `PLANNER_API_KEY` | Planner LLM | — |
| `PLAN_TTL_HOURS` | Plan expiry | 72 |
| `PREVIEW_COUNT` | Preview size | 5 |
| `OVERGEN_FACTOR` | Candidate over-generation | 1.2 |
| `AUDIT_SAMPLE_RATE` | Audit sampling | 0.02 |
| `REJECTED_RETENTION_DAYS` | File retention for rejected images | 30 |
| `EXPORT_TTL_DAYS` | Export link lifetime | 7 |
| `MAX_TARGET_COUNT`, `MAX_REFERENCES` | Limits | 50000, 100 |
| `OTEL_EXPORTER_OTLP_ENDPOINT`, `SENTRY_DSN` | Telemetry | — |
| `GPU_WORKER_URL`, `GPU_WORKER_HMAC_SECRET` | Remote generation | — |

---

## 21. Testing strategy

| Level | What |
|---|---|
| Unit | State machine (property-based with hypothesis: no illegal transitions), estimator, scoring, decision policy, split logic, schema validation |
| Adapter contract | Every adapter passes a shared conformance suite (params validation, determinism with fixed seed, error classification) using fakes |
| Verifier golden set | Fixed images with expected per-check outcomes; runs in CI |
| Integration | API + Postgres + Redis + MinIO via testcontainers; full flow with a fake generator: prompt → plan → approve → run → review → export |
| Contract | schemathesis against the OpenAPI spec; generated TS client compiles in frontend CI |
| Resilience | Kill workers mid-shard, duplicate task delivery, Redis restart; assert no duplicate images or double debits |
| Security | AuthZ matrix tests per role, RLS bypass tests, upload fuzzing, SSRF checks on webhook URLs (block private ranges) |
| Load | k6/Locust: SSE fan-out, image list pagination, concurrent approvals |
| Planner | Golden prompts with mocked LLM output; schema/rubric assertions; red-team prompts for policy screen |

Definition of done for any feature: tests, OpenAPI updated, metrics added, docs updated, migration reviewed.

---

## 22. Deployment

- **Dev/self-host**: `docker-compose` with services `api`, `worker-planner`, `worker-cpu`, `worker-verify`, `worker-export`, `beat`, `postgres`, `redis`, `minio`, `otel-collector`, `prometheus`, `grafana`. GPU generation via remote adapters (no GPU required locally).
- **Production**: containers on Kubernetes or a managed container service; managed Postgres with PITR backups (retain ≥ 14 days) and replicas as needed; managed Redis; S3 with versioning on report/manifest prefixes.
- **Migrations**: Alembic; **expand/contract** (add → backfill → switch → drop) for zero-downtime.
- **Environments**: dev, staging (production-like, synthetic data), prod. Feature flags for adapters and checks.
- **CI/CD**: lint → type-check → tests → build images → scan → deploy staging → smoke (E2E flow with fake adapters) → manual promote.
- **Autoscaling**: API on CPU/latency; workers on queue depth per queue.

---

## 23. Repository structure

```
datalift-backend/
  app/
    api/            # routers, deps, middleware, SSE, error handlers
    core/           # config, security, ids, state machine, events
    domain/         # pydantic models: task_spec, plan, job, image, report
    services/       # planner, estimator, pipeline, verification, scoring,
                    # review, gap, export, credits, webhooks
    adapters/
      generators/   # procedural_cv, diffusers_remote, api_image_edit
      labelers/     # open_vocab, segmenter, crosscheck
      embedders/    # dinov2_small, clip_b32, mistral_multimodal_embed
      base.py       # protocols + conformance helpers
    verification/
      checks/       # v01_format.py … v14_safety.py
      rubric/       # feasibility_rubric.yaml, default_weights.yaml
    workers/        # celery app, tasks per queue, beat schedule
    db/             # models, repositories, alembic/
  tests/            # unit, integration, golden/, load/
  deploy/           # docker, compose, k8s manifests, grafana dashboards
  docs/             # this spec, ADRs
```

---

## 24. Non-functional targets (design goals to validate, not guarantees)

| Area | Target |
|---|---|
| API latency (non-upload, p95) | < 300 ms |
| Plan returned | p95 < 60 s |
| SSE event delivery | < 2 s from occurrence |
| Image list (50 items) | < 400 ms |
| Job resilience | A worker crash loses at most one shard of work |
| Availability | 99.5% monthly for API (initial) |
| Scale (initial design) | 50 concurrent running jobs; 50k accepted images per job; 10M `verification_results` rows per month |

---

## 25. Known limits and open decisions

1. **Dent realism**: generation quality for reflective-surface deformation is the weakest area; the product surfaces this in feasibility ratings and previews rather than hiding it.
2. **Threshold calibration**: all thresholds in §11 are starting values and need calibration on real review data before being presented as reliable.
3. **Planner provider and model**: provider-agnostic by design; choose and benchmark on golden prompts before launch.
4. **Pricing and credit values**: business decision; the ledger and cost model are ready for any mapping.
5. **Video datasets**: designed as frame-based extension (adds temporal consistency checks); not in v1.
6. **Embedder choice**: DINOv2-small and CLIP-class models are v1 defaults; alternative embedders (including newer multimodal embedders) are evaluated through the same plug-in interface and the golden set before adoption.
7. **Licensing review**: every model/checkpoint used in adapters needs a license review for the intended commercial use.
