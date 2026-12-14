# FABLIS quality benchmark evidence

## December4 final offline verification

Complete backend suite in isolated Linux/PostgreSQL/MinIO:322 passed,2 live tests
skipped,2 third-party pycocotools/NumPy warnings. Seven mocked UI tests passed; deployed
auth/workspace/project/upload browser smoke1 passed. API/frontend/verifier/tunnel
returned200 and actual CPU model code hash was reported. No GPU inference or paid
API call was made in this resumed pass. These results establish contract behavior,
not visual accuracy, calibrated routing, population acceptance or commercial readiness.
Windows pytest temporary-directory permissions were avoided by executing the complete
suite in the isolated Linux environment; no assertion failure was dismissed.

Cache fixtures verify exact byte/version binding, re-verification, zero processing
debit and idempotent image count. Quality-release fixtures are explicitly labelled
contract fixtures, including their V09/model metadata; they are not actual inference
or human-quality observations. No real release was created.

## Autonomous continuation: correction to offline evidence

One intermediate isolated test run exposed a regression: legacy fixture requests
with an empty serialized requirements list fell through to the real labeler. The
run failed (4 failed, 12 passed). Synthetic fixture images, not uploaded user images,
were sent externally; two failures explicitly reported HTTP 429, and other calls
returned sufficiently to reach assertions. Exact charged cost/usage is unknown.
This run is not valid offline or quality evidence. A suite-wide network guard now
blocks external HTTP by default, the legacy requirements fallback is corrected, and
future isolated runs also remove usable provider credentials. No assertion of zero
external spend applies to that intermediate run.

Updated December 3, 2026. Targets in the new roadmap are targets, not measurements.

## Fresh baseline in this implementation pass

| Check | Command / observation | Exit/result |
| --- | --- | --- |
| Backend | `uv run python -m pytest -p no:cacheprovider --tb=short` | 0; 115 passed, 11 opt-in skipped, one TestClient deprecation warning. |
| Ruff | `uv run python -m ruff check app tests` | 0. |
| Runtime | `docker compose --profile gpu ps --all` | 0; app/infrastructure healthy, worker/beat running, Docker tunnel stopped. |
| Schema | Query `datalift.alembic_version` | 0007_intelligence. |
| GPU | Count non-revoked/unexpired workers with heartbeat within three minutes | 0; no active GPU baseline available. |

No external LLM or GPU inference was performed in this implementation pass.

## Results after the first compatible implementation slice

| Check | Command / scope | Exit/result |
| --- | --- | --- |
| Full backend | `uv run python -m pytest -p no:cacheprovider --tb=short` | 0; 122 passed, 14 opt-in skipped. |
| Ruff | `uv run python -m ruff check app tests verifier/server.py` | 0. |
| Isolated DB/MinIO | Disposable backend container; mounted current app/tests; `pytest tests/test_gpu.py -p no:cacheprovider --tb=short`; isolated database and Docker-local S3 URLs | 0; 14 passed, one deprecation warning. |
| Frontend API types | `pnpm generate:api`, then `pnpm typecheck` | 0. |
| Production builds | `docker compose build backend frontend verifier` | 0; final backend integrity guards built/deployed afterward. |
| Browser | `pnpm test:e2e` with local opt-in planning fixtures | 0; 4 passed in 14.0 seconds. No plans submitted or generated images requested. |
| CPU verifier | Synthetic 80x80 blue-square fixture, zero references and one positive/negative caption | HTTP 200; actual CLIP scores present; DINO skip/not applicable, nearest_cosine=null. |
| CPU backward compatibility | Same fixture supplied as its own reference | HTTP 200; DINO cosine 1.0000001192 (floating-point rounding around 1.0). |

New regression coverage includes source-free request/plan persistence, no fabricated
reference observations or parent, fixture preview accounting, missing-required-source
protection, retained edit/source requirements and live capability revalidation without
changing the plan. Runtime-only questions do not force a new paid plan.

Backend tests and CPU fixtures do not establish visual generation quality. No new
acceptance yield, production latency, semantic-routing precision or paid-call saving
percentage is claimed. LangGraph/retrieval benchmarks remain unmeasured.

## Historical evidence retained, not presented as fresh measurements

- Earlier gym-rack planning job `01a23b18-bd32-746e-851b-00050614f7d7` produced plan
  `01a23b18-da5d-7130-8b59-bd2bd3279caa` in approximately 7.06 seconds. It reached
  needs_input; it is not an image-quality result or completed dataset.
- Earlier GPU transport/refinement fixtures: 11 passed in an isolated database.
- Earlier browser checks covered account/upload/settings and planning evidence.
- CPU token fitting fixture: 82 to 10 tokens with its hard criterion retained.

## Required live benchmark artifacts

### Current offline continuation evidence

- Latest local suite: 230 passed, 25 explicit integration/opt-in skips; Ruff passed.
- Isolated PostgreSQL/MinIO suite: 25 passed before the newest quality-release,
  manifest-pinning and preview/checkpoint gate changes. Provider credentials were
  invalid, URL loopback-only and external HTTP guarded.
- Actual ZIP fixtures covered positive/negative boxes and binary masks, historical
  human label versions, safety acceptance gates, contiguous class IDs and unique
  images in reports. `pycocotools.COCO` loaded the annotation documents and decoded
  RLE masks with matching dimensions/area. Two warnings originated in pycocotools'
  NumPy copy interface; they are not model-quality measurements.
- Local clone test preserved the parent plan and reused typed intent without paid
  interpretation. Invitation test mocked mail delivery; no invitation was sent.
- Human-audit sampling, checksum validation, Wilson intervals and genuine mask/box
  IoU calculations are implemented. No real human benchmark or quality release has
  been recorded. Auto-acceptance remains uncalibrated and disabled.

For each authorized smoke run record job/plan/run IDs, domain and operation, source
and output hashes, model revision, prompts, seed/params, GPU memory and latency,
provider calls/tokens and unknown costs, every rejected candidate, labels/checks,
human rubric and decisions, accepted/requested counts, export archive and loader result.

These artifacts are currently missing for the proposed cross-domain quality gate.
Acceptance/review rates, routing precision, call savings, box/mask IoU and production
throughput are **not measured**. No percentages are inferred from unit tests.
