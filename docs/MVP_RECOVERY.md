# MVP recovery evidence — December 4, 2026

Reference contradiction follow-up: the reported failure returned `reference_role=none`
with one uploaded reference and pixel conditioning enabled. Compact extraction now
constrains the reference-role schema to the actual attachment context and validates
consistency inside the one-correction loop. Repeated contradictions produce a specific
invalid-output error; policy rejection is retained. 27 focused compact/CPU/registry
tests passed, including general fabric-reference regression fixtures. No live inference
was invoked for this correction. Old failed jobs are retained; clone/re-plan to retry.
This repair does not certify reference-conditioned image quality or enable an operation
missing from the worker.

Current validation uses **Ollama qwen2.5:3b for text**, the existing **CPU CLIP
ViT-B/32 and DINOv2-small service**, and existing deterministic image checks.
`FABLIS_EXTERNAL_INFERENCE_ENABLED=false` is set in `backend/.env`; external planner
and visual-verifier entry points reject requests before network access.
No Groq calls were made in this recovery validation. No additional model was installed.

## Repairs and retained components

| Observed defect or missing integration | Minimal repair |
| --- | --- |
| Small local extraction omitted environment/realism; boolean policy fields were unreliable | Native structured extraction uses flat variation arrays and explicit operation/policy enums, strictly mapped to existing canonical intent. At most one correction, no external fallback. Required axes and literal realism/context are checked. Policy rejection is retained. |
| Generic class description could replace the subject | Compact generation requirements always retain the actual class name. |
| Partial budget override was compared to an object including defaults | Compare supplied nested fields recursively; conflicting values and list cardinalities still fail. |
| CPU evidence had no usable path with external vision disabled | Reuse CLIP alignment for provisional classification and DINO for reference comparison. Insufficient evidence stays in the review queue. Similarities remain uncalibrated. |
| Mandatory semantic/safety evidence was unavailable | Keep S01 warning/error and V14 error. Existing review UI/API supports explicit user evidence, all current requirement IDs and safety confirmation. Hard failures and other gates remain enforced. No automated user attestation was submitted. |
| Preview rejected despite a live worker | Database SDXL adapter was disabled. Enabled only `diffusers_t2i` for the authorized test. Registry global/workspace disable logic was retained and tested. |
| Verification counterfactuals became SDXL negative prompts, including the desired subject | Compiler v2 retains counterfactuals for verification only. Generation uses explicit negative controls and, when realism is required, non-photographic style exclusions. User negative controls survive compaction. |
| Accounting described local calls as external | Record actual provider and distinguish Ollama calls from external calls. |

Existing FastAPI, Next.js, PostgreSQL, Celery, MinIO, LangGraph, GPU relay and Kaggle
protocols were reused. No schema migration, data reset, tunnel restart or notebook
modification was performed.

Changed source: `backend/app/core/settings.py`; existing planning modules
`compact.py`, `planner.py`, `inference_budget.py`, `planning_intelligence.py`;
`backend/app/platform/execution.py` and `results.py`;
`frontend/src/features/jobs/job-screen.tsx` and generated API contracts.
Focused tests and this status record accompany the changes. No registry rewrite.

## Actual workflow

1. Authenticate and create a classification request through the existing API.
2. Ollama extracts intent. Python validates requirements/overrides and compiles
   the registered SDXL operation through the existing graph.
3. Preview approval checks worker availability, verifier readiness and budget.
4. The Kaggle worker claims tasks and returns actual image bytes.
5. Deterministic checks and CPU CLIP/DINO run. Images, labels, checks and provenance
   persist in PostgreSQL/MinIO. Missing evidence does not trigger speculative repairs.
6. Images await user review. Correct missing labels in the annotation editor;
   accept only images whose current requirements are satisfied.
7. Full approval requires an accepted preview with current mandatory evidence.
   Final review/report/export remain behind the existing gates.

## Live evidence and tests

- Repaired-plan job: `01a24159-3b17-7971-8f79-e255acb354a7`.
  Ollama ledger shows a 21.58-second invalid extraction and an 18.23-second successful
  correction. Count 5, classification, realism, gym context, environment, lighting
  and camera-angle variations were retained.
- Its real Kaggle preview completed **5 candidates, 5 processing credits**, all in
  review. Two provisional CLIP class labels; three unlabelled. S01 warning, V14 error.
  V09 skipped reference comparison because this request had no references; CPU CLIP
  and DINO image embeddings were actually computed. Visible generation artifacts
  remain; this is not dataset-quality certification.
- Compiler-v2 comparison job: `01a24162-f66b-7129-be5b-a0a6b53d0313`.
  Completed **3 candidates, 3 processing credits**. All three have provisional CLIP
  class labels and remain in review (S01 warning, V14 error). Actual prompts use
  compiler v2. Rack structure improved visually, but geometry/text/realism artifacts
  remain and no calibrated quality claim is made. This was not a controlled study.
  Total: **8 real GPU candidates**, zero current credit holds, within the cap of 10.
  All four planning calls for the two preview jobs are recorded as Ollama.
- A separate **CPU-only real-reference comparison** used one existing uploaded
  reference and one v2 candidate: DINO nearest cosine **0.74387**, CLIP subject
  similarity **0.30540** versus empty-gym caption **0.27025**. DINO correctly returned
  warning with no calibrated threshold for the single reference. This does not
  establish domain-gap quality. Raw result: `.local/cpu_reference_result.json`.
- **164 focused backend tests passed**: compact intent, graph, registry, compiler,
  CPU verification, annotations and acceptance.
- **9 isolated PostgreSQL/MinIO tests passed**: explicit review and fixture archive
  round trips. External inference disabled. Fixture correctness is separate from
  generated-image annotation quality.
- **2 mocked browser tests** (pending plan and explicit review) and **1 read-only
  real-preview browser test passed** on the final deployment. The latter opened
  a generated image, verified unresolved S01/V14 and
  unchecked user-review controls, and submitted no decision.
- Edited production Python passes Ruff. Frontend typecheck and production Docker
  build passed. Replaced the
  stale Groq loading message with truthful provider-neutral planning text.
- Private artifacts: `.local/mvp_validation.json`, `.local/mvp_preview/`,
  `.local/mvp_compiler_validation.json`. Do not publish credential files from `.local`.

## Remaining gates

User review, full generation and a reviewed generated-data ImageFolder export are
not yet validated. No image was accepted automatically or on behalf of a human.
DINO domain-gap quality requires actual references and an adequate distribution;
the text-only run cannot establish it.

Latest preview: http://localhost:3000/w/fablis-dev-c6f35f352d97/jobs/01a24162-f66b-7129-be5b-a0a6b53d0313/preview

Inspect image evidence, reject artifacts, correct any missing labels and record
explicit visual/safety evidence only for satisfactory images. No real user review
was submitted by the agent. Further full-run testing needs user review and a suitable
budget: the v2 diagnostic plan deliberately caps total processing at five credits,
of which three were spent. Replanning/revising a larger budget is required for a full
three-image run, and agent-driven quota use remains subject to the original cap.

The worker currently advertises text-to-image only. Existing conditioned adapters
need a compatible worker for live validation. Detection/segmentation are disabled;
no additional model was installed. Their contracts have fixture coverage, not live
generated-data quality validation. Historical roadmap counts do not prove these gates.
