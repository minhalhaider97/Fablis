# Planning intelligence audit — December 2, 2026

This records the existing implementation before architecture changes. Evidence
includes source inspection and the actual stored run
`01a23608-43ec-7899-9585-651dd336c407`. The GPU worker was healthy with a heartbeat
about one second old at inspection; transport is not the identified quality defect.

## 1. Actual planner instructions

`backend/app/platform/planner.py:126` builds one system prompt asking an LLM to
return the PlannerProposal JSON schema, preserve counts/classes, propose stages,
expose risks, respect overrides and use generator IDs from a registry. It says:

> Use only generator adapter IDs from the supplied registry, including disabled
> ones when needed for the task. For unavailable adapters explain the requirement
> as a blocking question.

It also says reflective dents require diffusion, a domain-specific example that
is insufficient as general capability reasoning. It does not require a structured
visual inventory, reference-grounded evidence, independently testable visual
requirements, a model suitability argument, actual conditioning inputs, a negative
control class, spatial localization, or executable risk mitigations. The schema
allows arbitrary stage params and mitigation prose. Schema-valid is not task-valid.

## 2. Are reference images actually analyzed?

Images are genuinely sent: `image_input()` converts them to RGB JPEG, downsizes
to 1024 pixels, and encodes image_url inputs. The first three enter the planning
request; additional batches enter separate description calls. The configured Groq
`qwen/qwen3.8-27b` accepts image inputs according to
[Groq's model documentation](https://console.groq.com/docs/model/qwen/qwen3.8-27b).

However, visual findings are not a required structured output, do not retain
coordinates/evidence/confidence, and are not validated against generation requests.
Additional batch descriptions lack explicit asset-ID association in their text.
Planner-call records retain token/hash metadata rather than a structured analysis
artifact. Multimodal input is real; useful grounded transfer is not guaranteed.

## 3. Are reference characteristics transferred?

There is no image conditioning in the live generation path. `gpu.generation()`
queues prompt, negative prompt, seed, dimensions, steps and guidance only. The
notebook calls AutoPipelineForText2Image with those fields. No reference pixels,
embeddings, masks, IP-Adapter inputs, ControlNet input or image-to-image strength
reach SDXL. Assigning a parent_image_id in provenance does not condition a model.

The actual stored prompt was a generic daylight side-panel description, containing
no measured/reference-derived object identity, viewpoint, material or composition.
The plan's guidance_scale was 7.5, but the queued request used hardcoded 7.0.
Steps, dimensions and model defaults are also imposed by backend code rather than
validated and faithfully compiled from a model-specific parameter contract.

## 4. Model-specific prompt engineering

No dedicated compiler exists. An arbitrary LLM stage prompt is used directly, with
the entire user request as fallback. This mixes dataset instructions with visual
generation instructions, permits unsupported params, lacks token-budget handling,
and has no systematic composition, negative controls or visual requirement trace.
Changing a checkpoint is not accompanied by corresponding prompt/parameter rules.

## 5. Strategy and model selection

The planner registry contains adapter modes and identical seeded cost defaults.
It has no model-level strengths, weaknesses, supported conditioning, spatial
precision, labeler requirements or benchmark evidence. A heartbeat marks the
text-to-image adapter available; availability is treated as suitability. Runtime
accepts only procedural generation or SDXL text-to-image. The other generators
are disabled registry rows. Inpainting, segmentation and true reference conditioning
are not implemented. A localized visual requirement can thus become a single
unconditioned create stage with no validated localization strategy.

## 6. Why the plan received 95/100

`feasibility()` starts at 0.50 and adds fixed signed factor weights. Your run had
adapter_support +0.15, reference_quality +0.12 and realism +0.20. This totals 0.97
and clamps to 0.95. Factors are LLM assertions; there is no empirical success
calibration, missing-capability penalty, verifier-readiness gate or low-reference
penalty applied independently of that assertion. It is not a 95% probability of
success, but the UI makes it resemble one. Enabled infrastructure must not earn
credit for satisfying a difficult visual requirement.

## 7. Risks and mitigations

Risk.mitigation is a string. No risk-to-stage/check mapping is validated or executed.
The service appends an availability warning for disabled adapters, but it does not
insert a localization, conditioning, verification or repair operation. Multi-stage
input_from dependencies exist, yet their suitability and preservation contracts
are not checked. A checkpoint is a pause, not a semantic correction.

## 8. Why V09 failed; why missing features passed other checks

V09 is unconditionally inserted as error with “DINOv2 embedder is not configured”
in execution.py. There is no DINO implementation, model dependency, loaded weights,
embedding computation or call at that point. The adapter/model seed rows are disabled.
This is a missing component, not an inference or GPU failure.

V09 measures global reference-domain appearance; DINO alone would not prove a
subtle required attribute exists. Independent semantic presence/absence and, where
needed, region checks are necessary too. V14 only asks about safety. It does not
verify the requested feature. V12 checks classification geometry and V13 parent
metadata, neither proving semantic correctness or true conditioning.

The labeler is forced to choose among provided classes, without a null/no-match
option. The run contains confidences 0.10, 0.05 and 0.95; all were labeled, even
though the first two are explicitly uncertain. Missing verification routes results
to review, which is appropriate, but review status does not repair weak generation.
V01 also records pass even when its computed non_blank flag is false: a separate
hard rejection exists, but the recorded check can contradict it.

## 9. Preview feedback/refinement

Preview completion releases its hold and transitions to preview_ready. There is no
preview evaluator or feedback-to-planner loop. Revisions accept user instruction or
patch; outputs/check outcomes are not automatically summarized or supplied. No
maximum repair rounds, per-round provenance, improvement rule or repair budget is
defined. Running more seeds is not an intelligent feedback loop.

## 10. Estimates are inconsistent with execution

All seeded generators have 2 seconds/unit, 1 credit/unit and 0.65 acceptance defaults.
The estimator predicts six candidates for three outputs, then applies a blanket
±35% range: 3.9–8.1 candidates/credits, 1.95–4.05 accepted and 0.13–0.27 minutes.
Execution actually requested exactly three candidates, each costing one credit,
with measured end-to-end remote durations approximately 42.9, 38.0 and 38.2 seconds.
These times include queue/poll/upload rather than isolating CUDA compute, but already
disprove the 2-second default. Labeling/verification/startup/repair costs are omitted.
Accepted output range exceeds the requested count. UI ceiling-rounding displays
both duration ends as 1 minute and accepted values as 2–5, further obscuring meaning.

## Root cause and implementation boundary

The pipeline lacks enforced contracts connecting observed references → requested
visual requirements → suitable model/strategy → faithfully compiled inputs →
independent semantic/domain verification → bounded repair. A better one-line
prompt or installing DINO alone cannot close those gaps.

The fix must be general across objects, materials, scenes and attributes. Existing
worker identity, enrollment, HMAC, leases, outbox, tunnel and object-upload security
must remain intact. New inference capabilities must be advertised explicitly and
must never be silently sent to an older text-only worker. Historical outputs and
plans must retain their original evidence; do not retrospectively mark checks passed.

## Post-redesign validation

The architecture was changed only after this analysis was presented. The separate
CPU service loaded real DINOv2-small and CLIP ViT-B/32 weights and reported their
checkpoint revisions. A deterministic identical-image test produced DINO cosine
0.99999994; CLIP ranked the matching caption above its negative control.

With explicit user approval, one previously generated image was independently
re-evaluated through Groq. Its required-class criterion failed with 0.98 confidence:
the evaluator described a pristine body with no visible damage. The class-name
field itself remained overconfident, illustrating why a forced/nominal class label
must never override per-requirement evidence. DINO reference similarity was about
0.0048; with one reference the result is a measured, uncalibrated warning rather
than a fabricated distributional confidence. New versioned checks were appended;
historical errors were preserved. No replacement GPU output is claimed by this test.

The user stopped Kaggle themselves and will handle its startup. The GPU tunnel,
enrollment identity and live notebook were not restarted or rotated for this audit.
The prepared v2 notebook requires manual activation before conditioned/edit inference
can be benchmarked. See architecture.md §9.7 for implemented contracts and limits.
