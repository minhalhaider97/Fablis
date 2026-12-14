# Implementation decisions

## ADR-001 — Reuse existing services and authority boundaries

Date: December 3, 2026. Status: accepted for this implementation pass.

The user requires reuse-first development. Keep FastAPI, existing Pydantic task
contracts, PostgreSQL lifecycle/approvals/credits, Celery scheduling, MinIO and the
signed pull-worker protocol. Future LangGraph nodes must wrap these services rather
than establish a second execution lifecycle. No framework-only refactor is authorized.

## ADR-002 — References optional only where the operation permits it

Date: December 3, 2026. Status: implemented and contract tested; GPU quality unverified.

The new roadmap explicitly supersedes mandatory reference minimums for create.
Extend JobRequest/TaskSpec/PlannerProposal, the existing composer, execution source
resolution and CPU verifier. Reference-free text-to-image has no fabricated parent,
reference observation or DINO distance. Image editing, img2img and CPU variation still
require a real source, either supplied references or an accepted earlier-stage output.
Existing requests with references continue to use their existing operation contracts.

## ADR-003 — Preserve unavailable evidence, do not turn it into success

Date: December 3, 2026. Status: implemented; CPU behavior verified with synthetic fixtures.

For reference-free creation DINO reference comparison is not applicable; CLIP caption
verification can still run. A skip must record why it is not applicable. Missing CPU
inference remains an error. No-reference support does not waive semantic, safety,
label or hard visual requirements, nor permit detection/segmentation auto-approval.

## ADR-004 — Revalidate runtime availability at approval

Date: December 3, 2026. Status: implemented and contract tested.

The old approval path treated persisted offline-worker blockers as permanent and
asked for another plan after reconnect. Extract the existing capability checks into
one shared helper and reuse it at approval against the current registry. Preserve
compilation and false-conditioning blockers. A new typed runtime question is excluded
from persisted intent questions; no text heuristic rewrites legacy user questions.
No new job-state enum or migration is introduced. Full live reconnect verification
remains dependent on a compatible worker and authorized generation.

## Rollback for this slice

No schema/dependency migration was applied. Reverting the source/client changes and
redeploying the prior images restores the earlier reference-required behavior.
New reference-free plans are incompatible with the old execution assumption; do not
approve them under an older backend. Retain existing plan/image/ledger records.

## ADR-005 — Extend planning with a local graph and durable inference budgets

Date: December 4, 2026. Status: implemented source; current test/deployment evidence
is tracked separately in implementation_status.md.

The graph wraps existing interpretation, capability lookup, compilation, estimation
and validation. Celery and PostgreSQL retain job/persistence authority. Exact typed
or conservatively parsed intents can use deterministic tools; ambiguous semantics
fall back to the existing bounded multimodal planner. Local semantic embeddings are
advisory until held-out routing evidence justifies activation. External LangSmith
tracing is disabled; no image bytes or credentials belong in graph traces.

Inference reservations precede provider calls and preserve call/token/price evidence
across retries. A missing price/completion is unknown, never free. Validated response
and reference caches are tenant/model/schema scoped; invalid responses cannot replay.
These caches do not implement the original zero-generation-credit artifact cache.

## ADR-006 — Distinguish runtime support, reviewed recipes and quality releases

Date: December 4, 2026. Status: implemented source; real quality release pending.

Global/tenant enablement, an online compatible worker, actual immutable model versions
and a quality release are different facts. Optional advanced adapters remain disabled
by default. New intelligent full runs require a reviewed current-plan preview;
experimental paths additionally require the documented expiring human artifact review.
The release is limited to manual-review full runs and never certifies auto-acceptance
or quality on unseen domains. Reviewed workflow memory reuses existing plans/reviews;
it does not introduce a competing execution store or auto-route untested recipes.

## ADR-007 — Keep spatial and identity claims tied to actual evidence

Date: December 4, 2026. Status: implemented contracts; inference/quality gates open.

Detection uses actual open-vocabulary outputs, optional agreement uses a distinct
detector, and segmentation stores original-size binary pixel masks. Human corrections
version labels and invalidate relevant evidence. Edit-region masks describe permitted
changes; they are not generated object annotations. Crop comparisons use actual
localized pixels and comparable human reference regions. Item IDs, grouped views and
parent lineage control dataset splits but do not establish same-object visual identity.
Unsupported or unavailable evidence must not become a fabricated pass.

## ADR-008 — Preserve candidate ordering and cumulative financial authority

Date: December 4, 2026. Status: implemented source; regression evidence in status.

Seeds derive deterministically from approved plan/stage/candidate identity. Candidate
ordinals remain separate for class/view assignment and bounded refinement. Latest
verification per image, rather than historical duplicates, governs current evidence.
Preview/full approvals and retries retain their approved kind; a failed preview is
not permission for a full run. Reservations replace prior holds, preserve actual spend,
release unused amounts and cannot relax the canonical budget to reach output targets.

## Current migration and rollback boundary

The earlier “Rollback for this slice” paragraph describes the original reference-free
slice only. The continuation adds pinned graph/CPU dependencies and migrations
0008–0017 for traces/inference/cache lifecycle, override/resume fields, optional adapters,
OAuth challenges, negatives and human quality reviews. The base role setup now preserves
an existing application-role password when initializing scratch databases.

Apply additive migrations before deploying code that reads the new fields. Test empty
schema, prior-head upgrade, scratch rollback/re-upgrade and isolated restore separately;
do not downgrade or drop real project data for a validation drill. Keep existing relay,
tunnel, worker identity, object volumes and secrets unless a specific change requires it.

For source rollback, stop newly approved work first and redeploy a known compatible
application image while retaining data. Do not let older workers execute unsupported
new operations or older backends reinterpret richer approved plans. Optional adapter
downgrades intentionally disable/retain historical adapter IDs rather than deleting
referenced history; re-upgrade is not permission to re-enable an operator-disabled path.
Migration downgrade may remove new feature records, so it is a controlled recovery
operation, not a routine production rollback. See operations.md for backup/restore.
