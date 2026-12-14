# FABLIS — Quality-first implementation and recovery plan

**Status:** Proposed engineering roadmap, 3 December 2026. **Audience:** Codex working in the existing FABLIS repository.

## 0. Mission and authority

- Deliver a reliable synthetic computer-vision dataset platform: natural-language request, optional references, executable plan, approved preview, generation, independently verified labels, review, reports and training-ready exports.
- Preserve the existing FastAPI, PostgreSQL, MinIO, Redis, Celery, Next.js and authenticated remote GPU architecture. Add LangGraph to planning and bounded decision orchestration, not as a replacement for Celery or the database state machine.
- Read `audit01.md`, `backend.md`, `frontend.md`, `database.md`, and repository `PLANNING_AUDIT.md`, `HANDOFF.md`, `docs/kaggle.md` if present. The original specs use DataLift; the product is FABLIS. Audit is a reported snapshot, not proof of current code. This plan supersedes conflicting behavior explicitly identified below; otherwise preserve original requirements.
- Do not rewrite working infrastructure, reset volumes, delete user data, weaken authorization, silently change requirements, or spend external credits without approval. Do not implement speculative providers before the core paths work.
- No phase is complete because files exist, mocks pass, or a plan is generated. Track `not_started`, `implemented`, `contract_tested`, `live_verified`, `quality_validated`, `blocked` separately. Record actual commands, exit codes, artifact IDs, measurements and limitations.

## 1. Audit baseline and priorities

| Audit finding | Required action | Priority |
|---|---|---|
| Live gym-rack plan took 7.06 s, target 10, needs_input; no images generated | Establish real preview-to-export baseline before broad refactor | P0 |
| Groq multimodal planning plus S01 visual judgment | Measure calls and tokens; route deterministic cases without LLM; selective semantic escalation | P0 |
| SDXL t2i, img2img and inpainting code; current conditioned GPU paths unverified | Live test each operation separately | P0 |
| References mandatory in API/UI | Support reference-free create; preserve required references for edits | P0 |
| Detection/segmentation blocked; writers already exist | Implement genuine localization and masks, validate exports | P1 |
| V01/V02/V04/V05/V09/V12/V13/V14 partial; CLIP and S01 present | Complete applicable checks, calibrate and distinguish evidence from metadata | P1 |
| IP-Adapter, automatic masks, compositing and richer variations missing or unverified | Add only after simplest paths; prove each capability | P1 |
| Basic reports, incomplete cache/recovery, advanced UI | Complete after quality core | P2 |
| Audit reports 115 backend tests passed, 11 skipped; prior GPU contract suite 11 passed; migration 0007_intelligence | Re-run, verify actual revision, preserve data; never present old counts as new results | P0 |

## 2. Target architecture and responsibility boundaries

```mermaid
flowchart TD
 A[API: prompt, optional assets, overrides] --> B[Postgres job + outbox]
 B --> C[Celery planning task]
 C --> D[LangGraph: normalize and extract]
 D --> E[Registry filter + semantic retrieval]
 E --> F{Validated match and complete intent?}
 F -->|Yes| G[Deterministic plan builder]
 F -->|No| H[Bounded LLM intent or strategy proposal]
 H --> G
 G --> I[Compile prompts, labels, checks, estimates]
 I --> J[Validate and persist versioned plan]
 J --> K[User approval / preview budget]
 K --> L[Celery + authenticated GPU worker]
 L --> M[Cheap checks, labeler, independent verification]
 M --> N{Evidence sufficient?}
 N -->|No| O[Selective VLM or human review]
 N -->|Yes| P[Decision policy]
 O --> P
 P --> Q[Bounded repair or accept/reject/review]
 Q --> R[Report, grouped split, export]
```

- API owns authorization, asset validation and user actions. PostgreSQL owns durable job/plan state, approvals, credits and provenance. Celery owns scheduling, retries, outbox and GPU task execution. LangGraph owns conditional planning routes and optionally bounded repair decisions; no second authoritative job lifecycle.
- Graph nodes call typed Python services directly. Do not use an LLM tool-calling agent for registry lookup, estimates, token counting, validation, queue status, reports or export. LLM returns schema-validated proposals, never arbitrary commands or adapter code.
- Separate desired intent, observed reference facts, chosen strategy, runtime availability and measured evidence. A disconnected GPU is a runtime blocker, not a semantic clarification. Reconnect and revalidate without another LLM call unless requirements changed.
- Model choice is capability-driven, not domain-hardcoded. A simple request should not invoke Grounding DINO, SAM, ControlNet or multiple stages unless required.

## 3. Phase 0 — Repository inventory and real baseline

**Goal:** establish what actually works before changing architecture.

- Inspect git status, dependency locks, compose services, migrations, environment variable names (never log secrets), existing tests and actual implementation paths. Map each audit claim to code and test evidence. Preserve uncommitted work.
- Run existing backend/frontend checks and isolated integration tests; document skips and prerequisites. Check DB migration history and tenant isolation. Record baseline planning latency, calls, tokens, failures, generation latency, acceptance and review rates when available.
- Inspect `backend/app/platform/{planner,planning_intelligence,registry,execution,verification,workers,gpu,gpu_relay,contracts,api,results}.py`, `backend/gpu_worker.py`, `backend/verifier/`, frontend `platform.tsx`, `job-screen.tsx`, and existing test layout. Paths are audit-reported; adapt to actual repository.
- Connect the user-managed Kaggle worker using existing enrollment, tunnel and signed lease protocol. Verify fresh heartbeat, advertised operations, actual model revision and GPU memory. Ask user for notebook activation/authorized spend if needed; never claim remote access without evidence.
- With approval, run a small classification preview using the gym-rack request and one unrelated domain. Save generated images, reference, actual prompts, seed, model, decisions, timing and export. Human inspect subject, visual requirements, diversity and labels. If GPU unavailable, mark live gate blocked and continue offline tasks only.
- **Exit:** baseline report, failure reproduction, actual artifacts or explicit blocker; no fabricated metrics.

## 4. Phase 1 — Canonical intent and capability contracts

**Goal:** prevent wrong strategy selection and silent requirement loss.

- Extend existing Pydantic TaskSpec compatibly: task/label type, classes and definitions, count semantics (images/items), explicit class allocation, views, variation axes, required/forbidden attributes, edit target, preserve attributes, reference role/use mode, source asset IDs, budget and quality. Represent unknowns explicitly; distinguish user facts, inferred defaults and observations.
- Preserve explicit overrides and negations. Reject conflicting instructions or ask a focused question. Never silently change label type, count, class, required identity or edit direction. Structured edits/revisions patch the prior intent and produce a new immutable plan version.
- Reference modes: none, descriptive inspiration (no pixel conditioning), source-conditioned variation, localized edit, structural conditioning, identity-critical. Do not claim exact identity for SDXL img2img or IP-Adapter. Clarify only when choice materially changes outputs.
- Remove mandatory reference constraint from create flow in backend and frontend; allow empty assets for text-only create, not for source-dependent operations. Update OpenAPI, generated types, empty states, validators and tests. This explicitly supersedes backend §7.1 and frontend §6.2/12 reference minimum.
- Extend existing registry with versioned operation contracts: inputs, output label types, required auxiliary models, supported conditioning, parameter schema, resolution/VRAM, licensing, cost basis, worker compatibility, validation status, limitations. Separate implemented, enabled, healthy and quality-validated flags. Only advertise validated production paths; experimental paths clearly labeled and preview-only until gated.
- **Exit:** table-driven contract tests for text-only, reference style, preserve identity, add/remove defect, multi-view, missing masks, unsupported labels, contradictory overrides, offline worker. No LLM needed for known structured input.

## 5. Phase 2 — LangGraph and semantic strategy matching

**Goal:** reuse safe workflows and reduce paid reasoning without reducing correctness.

### 5.1 Graph implementation

- Pin compatible LangGraph dependency in existing lockfile. Create a planning graph module adjacent to current planner; wrap existing services rather than duplicating them. Feature flag for rollout and shadow comparison, with existing planner retained temporarily as fallback for operational rollback, not for bypassing validation.
- Typed state: workspace/job IDs, request revision/hash, normalized intent, asset hashes/observations, registry snapshot, retrieved candidates, route, unresolved requirements, proposed plan, validation errors, call budget, trace IDs. Store IDs rather than raw images or secrets.
- Nodes: `normalize_request`, `extract_known_fields`, `load_capabilities`, `retrieve_strategies`, `validate_match`, `resolve_complex_intent`, `select_strategy`, `compile_prompts`, `build_label_and_verification_policy`, `estimate`, `validate_plan`, `persist_plan`. Conditional routes to `needs_input`, `runtime_blocked`, `unsupported`, or bounded correction. Map outcomes to existing state machine; do not introduce incompatible public states without migration/API/UI updates.
- Use existing Celery task entry point; durable checkpoint keyed by workspace/job/request revision if needed for retry/resume. Persist successful expensive node results with version/hash; use existing DB/outbox transactions for plan commit. Prevent duplicate versions, duplicate provider calls where recoverable, and stale concurrent revisions. A provider timeout with unknown completion must be tracked, not assumed free.

### 5.2 Retrieval and routing

- Start with small local CPU text embeddings (candidate `BAAI/bge-small-en-v1.5`, 384 dimensions; verify license and benchmark). Use multilingual alternative if evaluation shows English-only embeddings inadequate. Add pgvector via additive Alembic migration if supported; exact cosine search over small registry first, ANN only if measured need. If extension unavailable, bounded local exact search is acceptable; do not fall back to paid embeddings automatically.
- Seed curated, domain-independent strategies with positive/negative examples and typed requirements: text-to-image, descriptive reference, img2img, masked inpaint, procedural variation/composite, IP-Adapter and ControlNet (disabled until implemented/validated). Store strategy IDs, version, embedding model/version, capabilities, required inputs, forbidden conditions and template IDs.
- Extract explicit fields with structured options and conservative deterministic parsers. Retrieve top-k strategies, hard-filter by operation, label type, conditioning, preservation, required assets, capabilities and policy. Rank eligible candidates by semantic similarity and measured quality/cost. Similarity is not a probability. Use top score and top-two margin only after calibration; until then deterministic exact intent or human/LLM fallback. Negation and add/remove must be checked independently.
- Do not use semantic match to invent unknown class attributes, mask coordinates, exact counts or identity. If required intent cannot be extracted safely, one bounded LLM call returns structured intent/proposal; local tools build the plan. If ambiguity persists, ask user. If capability absent, block rather than hallucinate.
- For reference analysis, cache by normalized asset hash, model/version and schema; use existing CPU measurements where sufficient. Invoke multimodal LLM only for required visual semantics not already available. Batch references within provider limits; record uncertainty and bind observations to correct asset IDs.
- Reuse validated plans only as parameterized templates; never reuse previous user's assets, labels, counts or permissions. Workspace-scoped memory with RLS; global registry contains only curated non-private strategies. Revalidate against current capabilities and intent. Invalidate on model/template/schema change or quality regression.

### 5.3 Call budgets and observability

- Normal deterministic plan/revision: zero paid LLM calls. Novel request: target one structured call, at most one schema correction by default; reference batches may need additional explicitly budgeted calls. Preserve existing Groq quota handling and compact schemas. Configure per-job call/token/cost limits; reserve before call, record actual usage, distinguish unknown cost from zero. No unbounded loops or per-image prompt rewriting.
- Keep `planner_calls` and extend purpose/trace fields or add a linked inference ledger for verification/refinement; record route, cache hit, provider/model, tokens, latency, error and cost basis. Keep sensitive prompts out of logs. Track total cost per accepted image, not just planning calls.
- **Exit:** deterministic cases run with provider disabled; ambiguous cases call provider only within budget; invalid output fails closed; cache and tenant isolation tested; shadow comparison demonstrates no lost hard requirements. Measure route precision on held-out prompts before enabling semantic auto-routing.

## 6. Phase 3 — Prompt compiler and simplest suitable generation

**Goal:** translate intent into real model inputs, not verbose generic prompts.

- Reuse `planning_intelligence.py` SDXL compiler and actual tokenizer. Build versioned templates per operation and model. Positive prompt = subject, required attributes, composition, selected variation; negative prompt = specific contradictions and artifacts. Separate hard requirements from optional style. Do not truncate hard requirements to fit the 77-token encoder limit; use supported model-specific encoding or revise/clarify. Do not split into stages unless executable and justified.
- Generate deterministic per-candidate variation assignments and seeds from approved plan. Keep exact prompts, negative prompts, conditioning strength, steps, guidance, resolution, model revision, source/mask hashes and template version. Preview and full run use the same compiler.
- Strategy selection: text-only new images → t2i; similar source appearance → img2img if appropriate; localized changes → inpaint with confirmed mask; simple photometric variation → CPU; style/reference diversity → IP-Adapter when validated; geometry constraints → ControlNet when validated; compositing when source cutout and placement are suitable. Select simplest compatible validated strategy, not always cheapest regardless of quality.
- Live validate existing t2i, img2img and inpaint independently. Check source bytes actually reach GPU, mask polarity and alignment, strength, output dimensions, reproducibility, outside-mask preservation, memory and lease renewal. Use approved masks first; automatic masks later. Benchmark alternatives only if SDXL fails representative quality; record licenses and cost. Do not silently substitute a different model.
- **Exit:** human-reviewed preview contact sheets with actual model/seed/params, positive and negative controls, no claims of exact identity without evidence. Runtime failure must surface actionable error.

## 7. Phase 4 — Classification vertical slice and selective verification

**Goal:** finish one real dataset path before expanding complexity.

- Implement cheap-first cascade: decode/format/safety prerequisites, SHA/pHash duplicates, class evidence using CLIP positive and counterfactual captions and relevant crop/whole-image scores, DINOv2 similarity where references exist, near-duplicate and diversity checks. Use class-specific specialist classifier where available and validated.
- CLIP/DINO scores are supporting signals, not proof of fine-grained defects. Use S01 VLM only when evidence is insufficient for required semantic criteria or for calibrated audit sampling. For criteria not covered by reliable cheap checks, VLM or human review is mandatory even if that increases cost. Do not accept simply because the budget ran out.
- Classification labels require evidence of actual visible class, not planned prompt. Support explicit negative examples; define single-label vs multi-label semantics; do not silently export multi-label data as ImageFolder single-label. Route ambiguous outputs to review. Preserve check results and reasons.
- Run approved preview then small full run, human review, report, ImageFolder export. Verify archive opens, class mapping, counts, hashes, split grouping and load with a standard dataset reader.
- **Exit:** real GPU-generated dataset with human-audited labels and no unsupported auto-accepts; record actual LLM calls per candidate and per accepted image. Quality gate in §12 applies.

## 8. Phase 5 — Detection, segmentation and advanced generation

**Goal:** produce actual spatial annotations and support complex requests only when needed.

- Detection: integrate a versioned open-vocabulary detector (Grounding DINO or evaluated alternative) behind existing adapter interface. Class prompts and thresholds calibrated by domain. Map boxes to original coordinates, validate normalized geometry, class mapping, confidence, duplicate boxes/NMS and negative images. Cross-check with a genuinely independent detector where applicable; unavailable specialist evidence is review, not fake agreement.
- Segmentation: integrate SAM-family or evaluated segmenter using validated boxes/points; store binary masks at original image dimensions and actual geometry. Reject empty/degenerate masks; check mask/box consistency, area and class evidence. SAM alone does not assign semantic classes. Validate polygons/RLE and round-trip masks. Human correction must version labels and trigger relevant rechecks.
- Localized edits: automatic region proposal only when target is localizable; human confirmation when uncertain. Edit mask is not automatically a defect annotation: measure actual changed region and semantic class, use true annotation or review. Procedural/composite placement can provide candidate geometry but still verify visible result, occlusion and realism.
- Add CPU procedural/composite/variation adapters, IP-Adapter and ControlNet incrementally when tests demonstrate benefit. For each: model license, version, input contract, worker capability, benchmark, negative controls and real preview before enabling. Never route every job through these models.
- Multi-view: use item IDs and explicit view assignments; preserve parent lineage and group all views/derived variants in one split. For identity-critical multi-view creation, use a validated identity/geometry approach or mark unsupported; independent t2i views are not the same object. For edits on supplied views, preserve unedited views and track per-view class/region.
- **Exit:** separate real detection and segmentation jobs, human-reviewed overlays, YOLO/COCO parser round trips, correct negative labels and masks; multi-view test with grouped split and identity evidence. Keep unsupported modes blocked.

## 9. Phase 6 — Complete verification, calibration and repair

| Check | Required evidence / completion |
|---|---|
| V01 | Decode, dimensions, nonblank, corruption fixtures |
| V02 | SHA and calibrated perceptual duplicate checks |
| V03 | Within-job embedding near-duplicates, exclude intentional paired lineage where appropriate |
| V04 | Outside-mask pixel difference against parent, hard preservation gate |
| V05 | Inside-mask change magnitude and extremes; semantic edit evidence separately |
| V06 | Crop class vs alternatives, specialist or review for subtle defects |
| V07 | Independent detector agreement, IoU and class, not same model twice |
| V08 | Box plausibility using actual reference distributions where sufficient |
| V09 | Global DINOv2 domain distance; no-reference or insufficient sample explicitly unavailable |
| V10 | Crop domain gap with real comparable crops; no invented reference distribution |
| V11 | Batch coverage and diversity contribution from verified attributes |
| V12 | Required labels, valid box/mask geometry and class IDs; verified negatives allowed |
| V13 | Parent/item/view consistency and actual conditioning evidence, not metadata alone |
| V14 | Independent content safety policy check; unavailable required safety blocks acceptance |

- Record applicability, severity, model/check version, threshold, raw evidence, outcome and duration. Distinguish not applicable from unavailable/error. Hard fail rejects; missing required evidence blocks acceptance; soft scores cannot override hard failures. Review-disabled workspaces reject unresolved candidates. Scores are not downstream accuracy predictions.
- Build held-out human-labeled calibration sets across domains, operations and hard negatives. Measure false acceptance/rejection, precision/recall with uncertainty, per-class and per-mode. Tune thresholds separately from evaluation. Existing fast/balanced/strict defaults are uncalibrated until proven. Use blinded audit samples.
- Repair policy: map measured failure to bounded deterministic parameter/seed/region changes; do not retry policy failures, unsupported capabilities or unchanged invalid plans. LLM only for novel diagnosis within budget. Preserve failed attempts, stop on no improvement, budget or candidate cap. Material plan change requires new version and approval. Never relax hard checks to reach target.
- **Exit:** applicable check matrix, calibrated policies with evidence, failure injection and bounded repair tests; report shortfalls honestly.

## 10. Phase 7 — Persistence, reliability and UI integration

- Add migrations for strategy registry/templates, workspace-scoped validated workflow memory, reference observation cache, graph traces and inference accounting as needed; reuse existing tables wherever possible. Store embedding model/version/dimension, provenance and validation status. Apply RLS and tenant-aware cache keys; test cross-tenant reads/writes. Preserve existing image embedding shard storage unless measured reason to change.
- Cache key includes workspace, normalized request/asset hashes, model and adapter revision, template/schema, params, seed and policy version as appropriate. Cache reuse must not duplicate credits or image counts. Check plan-version/run uniqueness: audit/spec `stage_runs` key may conflict with revised previews; verify actual schema and migrate to version/attempt-aware identity if needed. Keep approved plan immutable.
- Test duplicate outbox dispatch, worker loss, expired leases, stale callbacks, restart/resume, concurrent approvals, cancellation, budget pause, credit reconciliation, orphan storage, retries and preview/full separation. Never exceed approved budget including retries. Use actual GPU warmup and throughput for estimates; unknowns visible.
- UI: optional references, clear reference modes, supported label options and reasons, real plan strategy and evidence, worker availability separate from user questions, actual cost ranges, preview before/after and mask overlays, label editing, honest progress, review and export compatibility. Preserve current design unless needed for functionality. Regenerate API types, test stale plans, SSE reconnect and error states.
- Reports: verified class/variation coverage, domain gap with sample adequacy, diversity, audit uncertainty, actual accepted vs requested, gap follow-up jobs. Deterministic gap counts; optional LLM explanation only. Export accepted images by default; explicit flagged review option cannot bypass required label/safety constraints. Group by item and source lineage, deterministic splits, manifest and synthetic provenance metadata. Validate actual archive with loaders.
- **Exit:** migrations tested on empty and prior schema, security and reliability tests, real browser flow through export, no fake progress or metrics.

## 11. Phase 8 — Remaining original specification and production readiness

- Maintain traceability matrix for every original backend/frontend/database requirement. Complete remaining shard/cache design, advanced reports, accessibility, performance, webhook delivery, invitations/OAuth, backup/restore, monitoring and deployment hardening according to priority. RunPod/hosted providers only after local/Kaggle core is validated and user authorizes cost.
- Benchmark throughput, memory, queue delay, cost and recovery at increasing job sizes with approved budget. Do not claim 50k-image scalability from a 10-image test. Validate commercial model licenses and asset privacy. Document operational runbooks, model download requirements and feature flags.
- **Exit:** separate core quality release from full spec parity and production certification. No blanket complete claim while any required gate is blocked.

## 12. Acceptance suite — mandatory before declaring core complete

Use a fixed held-out suite plus new unseen prompts; proposed initial minimums below are engineering targets, not measured results or guarantees. Obtain approval for GPU/provider spend and final quality thresholds. Use small smoke previews first, then at least 30 independently reviewed outputs per enabled operation where practical; report sample size and uncertainty. Include failed/rejected candidates in evaluation, not just selected successes.

| Case | Expected behavior |
|---|---|
| Text-only gym equipment classification | No mandatory reference; correct classes, counts and diversity |
| Reference-inspired furniture or gym rack | Distinguish style from exact identity; no false conditioning claim |
| Same source car, add scratch on left door | Local edit, correct side/region, preserve outside mask |
| Remove scratch vs add scratch | Different intent despite similar embeddings |
| Warehouse boxes, varied count and lighting | Real boxes, correct count/negative examples, detection export |
| Fruit or industrial object segmentation | Real masks, class mapping and round-trip geometry |
| Four views of one supplied car | Correct item/view lineage, no split leakage, untouched views preserved |
| Impossible exact identity / unsupported adapter | Explicit limitation or clarification, no fake execution |
| Worker offline / Groq quota / malformed JSON | Bounded failure, recoverable state, no duplicate charges |
| Contradictory overrides, revised plan, tenant attack | No silent changes, stale approval blocked, isolation preserved |

- Proposed gates: 100% valid export schema/geometry and no split leakage; zero observed hard-check bypasses or fabricated labels; at least 90% human-confirmed hard visual requirement satisfaction among auto-accepted outputs per enabled path; report acceptance yield separately (do not game by rejecting everything). For localization, propose box IoU ≥0.5 and mask IoU ≥0.75 against human annotations, report per-class distributions and misses; refine thresholds for domain before release. Small samples do not establish population guarantees.
- Planning benchmark: at least 60 labeled prompts across simple/complex/negation/unsupported/revision cases, held-out from template tuning. Target ≥95% correct auto-route on eligible cases, zero observed hard-constraint violations; abstain otherwise. Target ≥50% reduction in paid planning calls on representative workload versus baseline, with no degradation in hard requirement satisfaction. Measure tokens, cost, latency, fallback rate and verification cost separately. Targets provisional; if unmet, improve or keep auto-route disabled.
- Record human rubric, reviewers, counts, false accepts/rejects, model versions, actual costs, artifact paths and limitations. No mock-only release gate. If live GPU or human review unavailable, mark blocked.

## 13. Codex working protocol and deliverables

- First create `docs/implementation_status.md` with phase/task IDs, current evidence, dependencies and status; `docs/quality_benchmark.md` with baseline and measured results; `docs/architecture_decisions.md` for deviations. Use existing docs layout if different.
- Work in small dependency-ordered changes. For each task: inspect existing implementation, reproduce issue, implement minimal compatible change, add regression tests, run relevant checks, record evidence and update status. Do not create parallel unused services or leave dead routes. Use feature flags for risky migration and document rollback.
- Do not ask user routine implementation questions. Ask only for material product decisions, external credentials, notebook activation, spend or destructive changes. Continue independent offline work when blocked; do not mark blocked tasks done.
- At each phase report: changed files, actual tests/exit codes, real artifacts, remaining blockers, measured quality/cost, next task. Do not stop after producing a plan or scaffold; implement and verify until the next genuine blocker or phase gate.
- Final handoff: updated specs, migration/rollback instructions, test commands, GPU notebook runbook, supported capability matrix, live sample exports, benchmark and explicit remaining work. Preserve existing user data and secrets.
