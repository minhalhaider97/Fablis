# FABLIS — Architecture, Repository Structure and Execution Plan

**Purpose:** Stabilize the existing general-purpose synthetic computer vision dataset platform by integrating vision-language reasoning at planning and verification, correcting execution defects, and preserving working infrastructure.

**Implementation audience:** Codex / engineering team. This is a target architecture and implementation specification, not a claim that all components are currently operational.

## 1. Scope and non-negotiable constraints

- Support classification, object detection and segmentation datasets across arbitrary domains, not just vehicles.
- Accept natural language and optional reference images. Preserve the user's intended subject, labels, attributes, exclusions, quantity and variation requirements.
- Retain Next.js, FastAPI, Pydantic, LangGraph, Celery, Redis, PostgreSQL, MinIO, existing Cloudflare Workers AI generation adapters and authenticated remote GPU worker.
- Retain CLIP, DINOv2, Grounding DINO and SAM. Use each for its appropriate purpose.
- Add VLM reasoning at exactly two logical integration points: reference understanding and independent output verification. Share the provider client, not the prompts or verdicts.
- No Groq calls or fallback. No new paid service without explicit approval. Do not assume a local VLM is fast enough on the host CPU.
- Preserve tenant isolation, authentication, credits, audit history, immutable plan versions, existing API compatibility and persistent volumes.
- Do not rebuild the application from scratch. Do not hardcode car/dent rules. Do not weaken safety or quality gates to make tests pass.
- Codex implements and performs only essential offline checks; the user performs live inference, GPU generation and browser validation.

## 2. Current baseline and observed defects

The last-known implementation uses Ollama Qwen2.5:3B for text planning, LangGraph and compact intent contracts, Cloudflare FLUX generation and remote SDXL execution, and CPU CLIP/DINOv2 evidence. Grounding DINO and SAM have implementation support but full dataset-quality validation is outstanding. The actual latest repository must be inspected before editing; the paths below are a proposed target, not an inventory of verified files.

Observed failures from user tests:

- Intent extraction confused target attribute (dent) with subject or dataset class; vehicle body types became labels without confirmed label intent.
- Reference appearance was incorrectly routed as structural conditioning, triggering ControlNet blockers or invalid compact intent after correction.
- Dataset-level wording such as a collection of images leaked into per-image prompts; one output was a collage.
- Cloudflare generation failed with HTTP 400 after some successful candidates. Exact provider error body and request are not established.
- CLIP/DINO produced supporting evidence but no calibrated semantic verdict; S01 coverage was zero, V14 safety evidence unavailable, and V11 variation coverage unverified.
- Review controls were disabled on a failed run despite existing candidates. The exact backend/UI state guard needs inspection.

## 3. Target architecture

```mermaid
flowchart TD
    U[Next.js: request and optional references] --> A[FastAPI: validation and persistence]
    A --> P[LangGraph planning]
    P --> T[Text intent extraction: Ollama]
    P --> R{References supplied?}
    R -->|Yes| V1[VLM 1: reference understanding]
    R -->|No| C[Canonical intent]
    V1 --> C
    T --> C
    C --> S[Deterministic strategy and capability routing]
    S --> M[Per-candidate manifest and plan]
    M --> H[User plan and preview approval]
    H --> Q[Celery and Redis execution]
    Q --> G[Generation adapter router]
    G --> F[Cloudflare FLUX]
    G --> K[Remote GPU: SDXL and supported conditioning]
    F --> B[Persist candidate in MinIO and PostgreSQL]
    K --> B
    B --> D[Integrity and duplicate checks]
    D --> E[CLIP and DINOv2 supporting evidence]
    E --> V2[VLM 2: independent visual verification]
    V2 --> L[Annotation: classification / Grounding DINO / SAM]
    L --> J[Final evidence and acceptance policy]
    J -->|Uncertain| HR[Human review]
    J -->|Correctable failure| RF[Bounded refinement]
    RF --> G
    J -->|Accepted| DS[Accepted candidate set]
    HR --> DS
    J -->|Rejected| X[Rejected candidate audit]
    DS --> PR{Preview or full run?}
    PR -->|Preview| AP[Full run approval]
    AP --> Q
    PR -->|Full run| EX[Coverage report and dataset export]
```

The diagram is a logical dependency view. Cheap failures can terminate a candidate before VLM inference; localization may precede VLM when region-specific evidence is needed. Human review does not automatically imply acceptance. Preview artifacts remain excluded from final exports under the existing policy unless explicitly changed later.

### Infrastructure responsibilities

| Component | Responsibility |
|---|---|
| FastAPI | API, authorization, request validation, approvals and result access |
| LangGraph | Bounded planning decisions and structured intent assembly; not a durable job scheduler |
| Celery / Redis | Asynchronous planning, generation, verification, annotation and export tasks |
| PostgreSQL | Authoritative job/candidate state, plans, labels, evidence, credits and outbox |
| MinIO | Reference images, candidates, masks, thumbnails and export archives |
| GPU relay | Authenticated remote worker enrollment, claims, leases, heartbeat and result transport |
| VLM provider client | Shared multimodal transport, capability checks, schema validation, timeouts and usage tracking |

## 4. Explicit target repository structure

Use incremental extraction from existing modules. Keep existing import paths as thin compatibility wrappers where needed. Do not move migrations or rewrite public routes. First map actual definitions and call sites; avoid duplicate implementations. The following is the intended structure, with existing filenames retained where practical.

```text
Fablis/
├── backend/
│   ├── app/
│   │   ├── main.py
│   │   ├── db.py
│   │   ├── core/
│   │   │   └── settings.py
│   │   ├── domain/
│   │   │   └── jobs/
│   │   │       └── state_machine.py
│   │   ├── platform/
│   │   │   ├── api.py                  # existing public API facade
│   │   │   ├── contracts.py            # shared validated API contracts
│   │   │   ├── auth.py
│   │   │   ├── admin.py
│   │   │   ├── security.py
│   │   │   ├── database.py
│   │   │   ├── storage.py
│   │   │   ├── registry.py             # authoritative capability registry
│   │   │   ├── events.py
│   │   │   ├── workers.py              # existing Celery entrypoints
│   │   │   ├── results.py
│   │   │   ├── planning/
│   │   │   │   ├── compact.py
│   │   │   │   ├── planner.py
│   │   │   │   ├── planning_graph.py
│   │   │   │   ├── planning_intelligence.py
│   │   │   │   ├── planning_evidence.py
│   │   │   │   ├── inference_budget.py
│   │   │   │   ├── reference_understanding.py # VLM integration point 1
│   │   │   │   └── candidate_manifest.py
│   │   │   ├── inference/
│   │   │   │   ├── vlm_client.py       # shared provider interface
│   │   │   │   ├── vlm_contracts.py
│   │   │   │   └── vlm_providers.py
│   │   │   ├── generation/
│   │   │   │   ├── router.py
│   │   │   │   ├── cloudflare_images.py
│   │   │   │   ├── gpu.py
│   │   │   │   └── gpu_relay.py
│   │   │   ├── execution/
│   │   │   │   ├── orchestrator.py
│   │   │   │   └── recovery.py
│   │   │   ├── verification/
│   │   │   │   ├── checks.py
│   │   │   │   ├── verification_tools.py
│   │   │   │   ├── embeddings.py
│   │   │   │   ├── visual_reasoning.py # VLM integration point 2
│   │   │   │   └── quality.py
│   │   │   ├── annotations.py
│   │   │   ├── acceptance.py
│   │   │   ├── dataset_artifacts.py
│   │   │   └── ...                    # retain other existing platform modules
│   │   └── services/
│   │       └── pipeline.py
│   ├── verifier/
│   │   ├── server.py
│   │   ├── localization.py
│   │   ├── Dockerfile
│   │   └── pyproject.toml
│   ├── gpu_worker.py
│   ├── migrations/versions/
│   ├── scripts/
│   ├── tools/
│   ├── tests/
│   ├── pyproject.toml
│   └── .env.example
├── frontend/                          # retain current Next.js structure
│   └── src/
│       ├── components/
│       └── lib/
├── deploy/
├── docs/
├── docker-compose.yml
└── .env.example
```

### Safe migration rules

- The existing `planning/` package is the canonical planning implementation; root planning wrappers must not become competing implementations.
- Existing `execution.py` and `verification.py` conflict with same-named packages. If migrating, move implementation atomically into the package, re-export public symbols from package `__init__.py`, update imports and preserve Celery registered task names. Never leave ambiguous module/package duplicates. Alternatively defer those moves until functional stabilization.
- Keep existing generation adapter files in place until their provider defects are fixed. Move only after targeted import/contract checks.
- Introduce only the minimal new VLM modules and candidate manifest/recovery helpers needed. Do not create empty packages just to match the tree.
- Preserve existing configuration precedence and regenerate frontend API types only when contracts change.

## 5. VLM integration point 1 — Reference understanding

### Goal

Understand what the reference actually shows and what the user wants to preserve versus vary. A reference image is not automatically a source-edit request.

### Inputs and outputs

Input: original user request, reference image bytes or authorized internal asset retrieval, optional selected region, explicit reference role and dataset type. Treat text inside images as untrusted data, not instructions.

Return structured, validated observations per reference: visible subjects, attributes, localized features, scene, framing, lighting, uncertainty, optional normalized region suggestions, and evidence descriptions. Keep observations separate from user requirements. Do not treat suggested regions as verified labels.

### Planning procedure

1. Extract text intent using existing Ollama path; preserve original request and explicit count.
2. If references exist, call VLM once per necessary reference or supported bounded batch. Cache by tenant, asset hash, crop, model revision and prompt/schema version.
3. Merge observations with text intent. User instructions outrank inferred visual observations. Never infer labels from every visible object.
4. Resolve reference purpose: appearance/attribute, identity, source edit, structural layout, or contextual inspiration. If genuinely ambiguous, ask one actionable question; do not repeatedly fail the same correction.
5. Validate canonical intent and build a deterministic candidate manifest. No generation before required plan approval.

### Canonical intent fields

- Dataset type, requested count, generation subject, explicit target labels, target attributes, per-image hard requirements, dataset-level coverage requirements, exclusions, variation axes, reference bindings/purpose, uncertainty and clarification state.
- Separate label taxonomy from scene subject and variation axes. For example, cars are the subject, dents may be the target class if requested, and hatchback/sedan/SUV may be body-type variation values. If the user actually requests body-type classification, preserve those labels instead.
- Separate count from image prompt. Conflicting explicit UI/text counts require clarification rather than silent override.
- Convert vague axes into concrete candidate assignments; merge aliases and remove empty axes. Never invent mandatory requirements unsupported by the request.

## 6. Generation routing and candidate compilation

| Intent | Preferred compatible operation |
|---|---|
| New independent images, no reference | Text-to-image |
| New subjects with reference appearance/attribute | Supported appearance conditioning (e.g. IP-Adapter) or explicitly disclosed description-based text generation if exact transfer is not mandatory |
| Modify the same source image | Image-to-image |
| Modify a selected region | Inpainting with actual mask |
| Explicit geometry/pose/layout preservation | Compatible ControlNet or equivalent structural conditioning |

Select only providers/models that advertise the exact operation, input format and current availability. Cloudflare FLUX endpoints are model-specific; do not assume every endpoint accepts images, masks, negative prompts or the same encoding. If exact conditioning is required but unavailable, show an actionable blocker; do not silently degrade the requirement. Do not infer ControlNet from similar feature shape or camera-angle variation.

Create one candidate manifest entry per intended image with unique ID, assigned class, concrete variations, positive/negative prompt (only send supported fields), seed where supported, model, operation, reference bindings and required evidence. Compile a single photographic scene per candidate, not a collection. Exclude collage/grid/contact-sheet output when independent images are requested. Persist actual submitted provider parameters and returned model metadata; do not fabricate seeds or capabilities.

Example (illustrative, not domain-specific code): one red sedan with a visible inward hood dent, photographed from front three-quarter view in a parking lot in daylight; one image, no collage. Another candidate may use a blue hatchback and a different angle. A reference dent is an attribute, not necessarily an instruction to preserve the entire source vehicle.

### Provider reliability

- Inspect the failed Cloudflare request and sanitized response body, model identifier, status, request ID and supported payload schema. Exact HTTP 400 cause is unknown until inspected.
- Validate payload before dispatch; preserve provider-specific encoding. Do not retry unchanged invalid HTTP 400 requests. Use bounded backoff for eligible transient errors and rate limits.
- Persist each successful candidate immediately; isolate failed candidates. Retry only missing/failed eligible candidates, not already successful ones. Preserve idempotency and credit reconciliation.
- Never log credentials, signed URLs or raw sensitive images. Track provider usage separately from internal candidate credits.

## 7. VLM integration point 2 — Independent visual verification

### Goal

Evaluate actual generated pixels against the approved per-image requirements, not merely the generation prompt. Keep CLIP/DINO as supporting evidence; neither is a general visual reasoning or safety model.

### Execution sequence

1. Decode, dimensions, nonblank checks, exact hash and available perceptual duplicate checks. Stop clearly invalid candidates early.
2. CLIP: concrete positive/negative caption evidence for applicable attributes. DINOv2: reference/crop similarity and within-job diversity. Uncalibrated scores remain advisory; cosine similarity is not a probability of correctness.
3. VLM: inspect candidate image and, only where necessary, reference image/crop. Supply approved requirements and exclusions, not generator self-assessment. Ask for observable evidence, not a generic quality score.
4. Annotation and geometry validation; obtain region crops for targeted re-evaluation if necessary.
5. Acceptance engine combines current evidence, labels, policy and safety. Missing evidence is not a pass.

### VLM response contract

Return candidate ID, per-requirement ID with `supported`, `contradicted`, `uncertain` or `not_applicable` (only where legitimately applicable), concise visible evidence, optional region, class observations, exclusions, realism/artifact observations, single-image versus collage assessment, and content safety verdict (`safe`, `unsafe`, `uncertain`). Record model/version, prompt version, image hash and latency. Do not require invented confidence values. A VLM verdict is not automatically calibrated ground truth.

### Existing checks integration

| Check | Responsibility |
|---|---|
| S01 | Structured visual requirement evidence; VLM plus applicable specialist/human evidence |
| V01 | Image integrity |
| V02 | Duplicate checks |
| V03 | Within-job diversity; first candidate with no peer is pending/not applicable, not proof of diversity |
| V06 | Class alignment, including subtle target attributes |
| V09 | Reference similarity appropriate to the reference purpose; avoid requiring whole-image similarity for attribute-only tasks |
| V10 | Reference crops where applicable |
| V11 | Observed variation evidence; aggregate verified coverage across accepted candidates |
| V12 | Required label presence and validity |
| V13 | Source lineage |
| V14 | Content safety evidence under existing policy; VLM may support but cannot guarantee safety |

Preserve other existing checks and their semantics. Do not fabricate missing checks or globally convert warnings to passes. Improve concrete contrast captions; compare front view against separate meaningful alternatives rather than a concatenated list. Calibrate on representative positive/negative examples before enabling automatic semantic acceptance. Re-evaluate diversity after peers arrive and invalidate stale evidence when labels or images change.

## 8. VLM provider configuration and budget

- Reuse an existing compatible provider integration if present. Otherwise implement a shared provider-neutral client with one explicitly configured multimodal backend. Candidate options include a supported local Ollama vision model (e.g. Qwen2.5-VL 3B if available in the installed runtime) or an approved hosted VLM. These are options, not verified installed models or free-quota guarantees.
- The existing Qwen2.5:3B text model is not a VLM. Do not send it image data and claim visual understanding.
- Suggested configuration names (adapt to existing conventions): `FABLIS_VLM_ENABLED`, `FABLIS_VLM_PROVIDER`, `FABLIS_VLM_MODEL`, `FABLIS_VLM_BASE_URL`, `FABLIS_VLM_TIMEOUT_SECONDS`, and bounded call/concurrency budgets. Keep secrets server-side.
- Local CPU inference may be slow on the i5/32 GB host. Benchmark manually before selecting default model/concurrency. No new GPU requirement for API or verifier infrastructure.
- Separate reference and verification prompt schemas. Use structured output where supported, otherwise parse and validate; at most one bounded schema correction. Cache reference observations; cache verification only for identical candidate hash, requirements, reference context, model and policy version.
- Run reference analysis only when needed. Verify each eligible generated candidate; do not assume batch sampling proves all images valid. Allow budget exhaustion to produce review-required state, not fake evidence. No Groq fallback.

## 9. Annotation, review and export

- Classification: attach the intended class only after evidence supports it or authorized human review resolves uncertainty. A planned label is provisional, not proof.
- Detection: use Grounding DINO for actual normalized boxes of requested objects/attributes; reject or review missed, ambiguous or invalid localization. VLM region suggestions are not final geometry.
- Segmentation: use SAM with appropriate prompts/boxes; validate masks against actual image dimensions and target regions. Input edit masks are not automatically ground-truth object masks.
- Human review: expose Accept, Reject, Flag and explicit visual/safety review for persisted candidates when safe to review, including terminal failed/partial runs. Enforce authorization and current evidence server-side. Rejection must not depend on a passing safety check. Acceptance must resolve required unknowns through allowed policy and must not bypass confirmed hard failures.
- Distinguish generation failure from candidate verification failure. Show exact blocking reasons, missing evidence, and whether a retry or manual review is possible. Avoid disabling all actions solely because a sibling candidate failed.
- Bounded refinement: correct only actionable generation failures; never loop on unavailable verification infrastructure. Honor approved candidate/credit caps.
- Export only accepted current-version artifacts. ImageFolder for classification, YOLO/COCO for supported detection/segmentation geometry. Validate counts, class mappings, coordinates/masks, archive integrity and tenant access. Report requested versus accepted count, missing coverage, rejected/review counts and provenance. Do not claim complete dataset if underfilled.

## 10. Phase-wise implementation and execution plan

### Phase 0 — Inspect and freeze baseline
- Trace real entrypoints, latest VLM changes if any, provider adapters, registry, Celery task names, state transitions, API types and existing tests. Record actual current configuration without secrets.
- Identify existing implementations to reuse; list precise defects and affected files. Do not repeat completed work.
- Completion: concise baseline and minimal patch map; no live inference.

### Phase 1 — Shared VLM infrastructure and reference understanding
- Add/reuse provider client, schemas, budget, capability checks and cache. Integrate reference understanding into existing LangGraph planning path.
- Test no-reference, reference appearance, source edit, structural intent, ambiguous intent, malformed response and disabled provider using mocks.
- Completion: canonical intent retains explicit requirements and reference observations without conflating subject/label/variation.

### Phase 2 — Deterministic planning and generation reliability
- Fix count conflicts, role routing, candidate-specific prompts, variation assignments and capability blockers. Inspect Cloudflare adapter payload contracts and existing error records; fix only confirmed mismatches.
- Add per-candidate persistence, sanitized provider errors, idempotent retry and partial failure recovery where missing.
- Completion: mocked five-image request yields five independent candidate manifests; successful candidates survive a later provider error. No unsupported provider parameters.

### Phase 3 — VLM verification and acceptance
- Integrate independent VLM evidence with existing S01/V06/V09/V11/V14 checks and specialist evidence. Preserve policy and distinguish uncertainty from contradiction.
- Repair failed/partial-run review controls in backend and frontend. Ensure rejection, explicit review, and policy-compliant acceptance are available for eligible persisted candidates.
- Completion: mocked supported, contradicted, uncertain, unavailable and unsafe cases produce correct state transitions; no fabricated pass.

### Phase 4 — Annotation and dataset delivery
- Reuse existing Grounding DINO/SAM, label validation, reports and exports. Fix only broken integration paths. Verify geometry and accepted-only export with fixtures.
- Completion: classification, detection and segmentation contract paths work with real-shaped fixture artifacts; no claim of live model quality.

### Phase 5 — Repository consolidation
- After functional fixes, incrementally move modules toward the target tree only where useful. Preserve public imports, registered tasks and API behavior. Do not restructure unrelated frontend, database or deployment files.
- Completion: targeted imports, task registration and affected contract checks pass; no duplicated implementation.

### Phase 6 — User-led live validation
- Codex provides exact deployment/configuration instructions and a manual test matrix. User chooses provider/model and runs live tests.
- Start with one no-reference candidate, then one reference-attribute candidate, then a small diverse classification batch. Check actual prompts, model metadata, VLM evidence and review controls before larger runs.
- Test a partial provider failure via safe fixture or controlled test, then verify retry preserves successful candidates and credits.
- Validate detection and segmentation separately with representative known images; inspect boxes/masks and export archives. Include at least one non-vehicle domain to detect hardcoding.
- Completion: actual end-to-end accepted dataset export, recorded evidence and measured latency/cost; no production-readiness claim until representative quality validation.

## 11. Codex operating instructions

- Implement in the above order, reuse existing code and stop unnecessary exploration. Do not generate images, call live LLM/VLM providers, consume Kaggle GPU quota, change Kaggle sessions, run live browser tests, or execute repeated Docker builds/log polling.
- Use essential syntax/import checks, focused mocked regressions and affected frontend type checks only. No full suite unless explicitly authorized. Do not change dependencies or introduce new services without demonstrated need.
- Do not modify user secrets, reset database, delete volumes, disable safety, or enable paid inference silently. Do not hardcode the example domain.
- Final handoff: confirmed root causes versus hypotheses; changed files; checks actually run; exact environment variables and deployment commands; required manual provider setup; remaining blockers and manual validation steps. Explicitly distinguish implemented, mocked-tested and live-validated.
- Suggested deployment after relevant backend/frontend changes (user runs, verify service names first):

```powershell
docker compose build backend frontend
docker compose up -d --no-deps --force-recreate backend worker beat frontend
```

Rebuild verifier/relay only if their code or configuration changed. Existing saved plans are immutable; create a fresh plan for validation. Apply migrations only if a reviewed necessary migration was introduced.

## 12. Release acceptance criteria

- [ ] Reference VLM and verification VLM both produce real validated evidence in user-led tests.
- [ ] No-reference planning works without unnecessary reference inference.
- [ ] Correct label taxonomy, quantity, reference purpose and candidate-level prompts across domains.
- [ ] No unnecessary ControlNet routing; unavailable required capabilities are actionable.
- [ ] Independent images, not collages, when requested; verified variation coverage.
- [ ] Provider failures retain sanitized diagnostics and successful candidates; retry and credits are consistent.
- [ ] Review works for eligible partial/failed runs; safety and hard requirements remain enforced.
- [ ] Actual accepted classification, detection and segmentation artifacts export correctly for supported formats.
- [ ] No Groq calls, no hidden paid fallback, no fake verification passes.
- [ ] Model quality, latency and costs measured before enabling broad automatic acceptance.

## 13. Assumptions and unresolved decisions

The latest local repository was not directly inspected for this document. The structure is proposed from prior reports and screenshots; Codex must reconcile actual paths before moving files. The VLM provider/model remains intentionally unselected pending availability, cost and CPU performance checks. Cloudflare HTTP 400 root cause and exact failed-run review guard are not yet proven. VLM integration improves visual reasoning but does not guarantee defect detection, safety or annotation accuracy; calibration and human review remain necessary.
