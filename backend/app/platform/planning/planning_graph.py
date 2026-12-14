"""Conditional planning over existing typed services; Celery/PostgreSQL retain ownership."""

import hashlib
import json
import re
from typing import Any, TypedDict

from langgraph.graph import END, START, StateGraph
from langsmith import tracing_context

from app.core.settings import get_settings
from app.platform.planning.planning_intelligence import (
    clean_annotation_scene,
    compile_generation,
    consistent_estimate,
)
from app.platform.shared.contracts import PlannerProposal, PlanPatch, Stage, TaskOverrides, TaskSpec

GRAPH_VERSION = "planning-graph-v1"


def refine_from_evidence(previous, feedback, adapters):
    """Recompile existing intent from contradictions/reviewer notes, without external inference."""
    from app.platform.planning.planner import PlannerError

    failures = []
    for row in feedback:
        details = row.get("details") or {}
        failures.extend(
            r["id"]
            for r in details.get("visual_evidence", {}).get("requirements", [])
            if r.get("state") == "contradicted"
        )
        failures.extend(
            r["id"]
            for r in details.get("verdict", {}).get("requirements", [])
            if r.get("met") is False
        )
    valid = {r["id"] for r in previous["understanding"].get("visual_requirements", [])}
    failed = sorted(set(failures) & valid)
    notes = [
        r["details"].get("review_note")
        for r in feedback
        if r.get("check_id") == "human_rejection" and r.get("details", {}).get("review_note")
    ]
    if not failed and not notes:
        raise PlannerError(
            "refinement_evidence_required",
            "No actionable contradiction or rejection feedback. Review the preview "
            "or add a rejection note; unavailable inference alone cannot guide refinement.",
        )
    changes = []
    for index, row in enumerate(previous["stages"]):
        params = {
            "generation_requirement_ids": list(
                dict.fromkeys(
                    failed + (row["params"].get("generation_requirement_ids") or sorted(valid))
                )
            ),
            "replacement_context": "refinement:" + str(previous["id"]),
        }
        if notes:
            params["human_feedback"] = " ".join(notes)[:200]
        changes.append({"index": index, "params": params})
    proposal = patch_existing_plan(previous, {"stages": changes}, adapters)
    if proposal is None:
        raise PlannerError(
            "refinement_unsupported", "This historical plan needs explicit reviewed intent"
        )
    proposal.orchestration["refined_requirement_ids"] = failed
    proposal.orchestration["evidence_source"] = "stored_visual_and_human_evidence"
    return proposal, []


def patch_existing_plan(previous, patch, adapters):
    """Recompile safe structured changes without asking a model to reinterpret intent."""
    if not previous.get("understanding", {}).get("visual_requirements") or not previous.get(
        "understanding", {}
    ).get("strategy"):
        return None
    changes = PlanPatch.model_validate(patch).model_dump(mode="json", exclude_unset=True)
    if set(changes) - {
        "target_count",
        "quality_level",
        "split",
        "stages",
        "class_allocation",
        "source_asset_id",
        "edit_region",
        "mask_asset_id",
        "reference_region",
    }:
        return None  # Semantic changes need complete typed intent or bounded interpretation.
    stage_changes = changes.pop("stages", [])
    specification = TaskSpec.model_validate({**previous["task_spec"], **changes})
    specification.visual_description = clean_annotation_scene(
        specification.visual_description, specification.label_type
    )
    understanding = {**previous["understanding"], "visual_requirements": [
        {**row, **{key: clean_annotation_scene(row[key], specification.label_type)
                   for key in ("description", "positive_prompt") if key in row}}
        for row in previous["understanding"]["visual_requirements"]
    ]}
    stages = []
    for row in previous["stages"]:
        values = {key: value for key, value in row.items() if key in Stage.model_fields}
        values["index"] = row.get("index", row.get("stage_index"))
        values["input_from"] = (
            row["input_from"] if row["input_from"] == "references" else int(row["input_from"])
        )
        values["params"] = {**values["params"], **{
            key: clean_annotation_scene(values["params"][key], specification.label_type)
            for key in ("prompt", "source_prompt") if key in values["params"]
        }}
        stages.append(values)
    for change in stage_changes:
        index = change.pop("index")
        if index >= len(stages):
            raise ValueError("Stage patch index does not exist")
        parameters = change.pop("params", None)
        stages[index].update(change)
        if parameters is not None:
            stages[index]["params"] = {**stages[index]["params"], **parameters}
            for source, original in (
                ("source_prompt", "prompt"),
                ("source_negative_prompt", "negative_prompt"),
            ):
                if original in parameters:
                    stages[index]["params"][source] = parameters[original]
    total = specification.target_count * (
        len(specification.multi_view.views)
        if specification.multi_view.enabled and specification.count_semantics == "items"
        else 1
    )
    stages[-1]["target_outputs"] = total
    if "source_asset_id" in changes and stages[0]["input_from"] == "references":
        stages[0]["params"]["source_asset_id"] = str(specification.source_asset_id)
    if "edit_region" in changes:
        stages[0]["params"]["region"] = specification.edit_region
    if "reference_region" in changes:
        stages[0]["params"]["reference_region"] = specification.reference_region
    if "mask_asset_id" in changes:
        stages[0]["params"]["mask_asset_id"] = str(specification.mask_asset_id)
    if specification.class_allocation:
        selected_class = next(
            name for name, count in specification.class_allocation.items() if count
        )
        for stage in stages:
            stage["params"]["target_class"] = selected_class
    proposal = PlannerProposal.model_validate(
        {
            "summary": f"Generate {total} images for {len(specification.classes)} classes.",
            "task_spec": specification.model_dump(mode="json"),
            "stages": stages,
            "factors": [],
            "policy_allowed": True,
            "risks": previous.get("risks", []),
            "questions": [
                q
                for q in previous.get("questions", [])
                if q["id"] not in previous.get("answers", {})
            ],
            "assumptions": previous.get("assumptions", []),
            **{
                key: understanding.get(key, default)
                for key, default in {
                    "reference_analysis": [],
                    "visual_requirements": [],
                    "strategy": {},
                    "refinement": {},
                }.items()
            },
        }
    )
    for stage in proposal.stages:
        adapter = adapters.get(stage.adapter_id)
        if not adapter or stage.type not in adapter["capabilities"].get("modes", []):
            raise ValueError("Patched adapter does not support this stage")
        if stage.adapter_id != "procedural_cv":
            stage.params.pop("compilation_blocker", None)
            stage.params = compile_generation(
                stage,
                [r.model_dump(mode="json") for r in proposal.visual_requirements],
                [r.model_dump(mode="json") for r in proposal.reference_analysis],
            )
    proposal.orchestration = {
        "version": GRAPH_VERSION,
        "route": "deterministic",
        "trace": [
            "load_existing_intent",
            "apply_structured_patch",
            "compile_prompts",
            "validate_plan",
        ],
        "external_calls": 0,
        "inference": [],
    }
    return proposal


STRATEGIES = [
    {
        "id": "cutout_composite",
        "operation": "composite",
        "adapter": "procedural_composite",
        "description": "Place a source cutout on a background using a confirmed binary mask.",
    },
    {
        "id": "text_to_image",
        "operation": "create",
        "adapter": "diffusers_t2i",
        "description": "Create new independent images from text without preserving source pixels.",
    },
    {
        "id": "source_variation",
        "operation": "vary",
        "adapter": "diffusers_img2img",
        "description": "Vary a source using image-to-image; exact identity is not guaranteed.",
    },
    {
        "id": "localized_edit",
        "operation": "edit",
        "adapter": "diffusers_inpaint",
        "description": "Add remove or replace a local feature within an explicitly confirmed mask.",
    },
    {
        "id": "appearance_variation",
        "operation": "vary",
        "adapter": "procedural_cv",
        "description": "Vary brightness or contrast of existing pixels without changing semantics.",
    },
    {
        "id": "reference_appearance",
        "operation": "create",
        "adapter": "diffusers_ip_adapter",
        "description": "Create source-conditioned appearances without an identity guarantee.",
    },
    {
        "id": "structural_conditioning",
        "operation": "create",
        "adapter": "diffusers_controlnet",
        "description": "Generate images constrained by Canny edges from a source.",
    },
]


class PlanningState(TypedDict, total=False):
    request_hash: str
    reference_ids: list[str]
    intent: dict[str, Any] | None
    candidates: list[dict[str, Any]]
    route: str
    trace: list[str]
    proposed: dict[str, Any]
    audit: list[dict[str, Any]]
    estimates: dict[str, Any]
    capability_ids: list[str]


def extract_intent(prompt, overrides, reference_ids):
    """Only complete typed JSON or a deliberately narrow grammar is auto-routed."""
    options = TaskOverrides.model_validate(overrides or {}).model_dump(
        mode="json", exclude_unset=True
    )
    if prompt.lstrip().startswith("{"):
        raw = json.loads(prompt)
        if not isinstance(raw, dict):
            raise ValueError("Structured intent must be an object")
        for key, value in options.items():
            if key in raw and raw[key] != value:
                raise ValueError(f"Conflicting explicit override: {key}")
            raw[key] = value
        supplied = raw.get("references", reference_ids)
        if set(map(str, supplied)) != set(reference_ids):
            raise ValueError("Structured intent references must match authorized request assets")
        raw["references"] = reference_ids
        return TaskSpec.model_validate(raw)
    match = re.fullmatch(
        r"\s*(?:create|generate)\s+(\d+)\s+classification images of "
        r"([\w -]{1,80})[.!]?\s*",
        prompt,
        flags=re.I,
    )
    if not match or reference_ids:
        return None
    name = match[2].strip()
    # Negation, relations and preservation require richer typed intent or an LLM.
    if set(re.findall(r"\w+", name.lower())) & {
        "with",
        "without",
        "not",
        "except",
        "same",
        "exact",
        "preserve",
        "keep",
        "add",
        "remove",
        "replace",
        "and",
        "or",
        "view",
        "views",
    }:
        return None
    raw = {
        "use_case": prompt,
        "operation": "create",
        "reference_role": "none",
        "classes": [{"name": name}],
        "target_count": int(match[1]),
        "label_type": "classification",
        "references": [],
        "provenance": {"classes": "user", "target_count": "user", "operation": "user"},
    }
    for key, value in options.items():
        if key in raw and raw[key] != value:
            raise ValueError(f"Conflicting explicit override: {key}")
        raw[key] = value
    return TaskSpec.model_validate(raw)


def rank_strategies(prompt, intent, registry, embed=None):
    candidates = []
    for strategy in STRATEGIES:
        if intent and strategy["operation"] != intent.operation:
            continue
        adapter = registry.get(strategy["adapter"])
        if not adapter:
            continue
        contract = adapter.get("operation_contract", {})
        if intent and intent.label_type not in contract.get(
            "output_label_types", ["classification"]
        ):
            continue
        if intent and not intent.references and contract.get("input_required"):
            continue
        candidates.append(
            {
                **strategy,
                "available": bool(adapter.get("enabled")),
                "semantic_score": None,
                "calibrated": False,
            }
        )
    if embed and candidates:
        vectors = embed([prompt, *[c["description"] for c in candidates]])
        if not vectors:
            return [{**candidate, "retrieval_status": "unavailable"} for candidate in candidates]
        if len(vectors) != len(candidates) + 1:
            raise ValueError("Embedding service returned incorrect vector count")
        for candidate, vector in zip(candidates, vectors[1:], strict=True):
            candidate["semantic_score"] = sum(
                a * b for a, b in zip(vectors[0], vector, strict=True)
            )
        candidates.sort(key=lambda c: c["semantic_score"], reverse=True)
    return candidates


def deterministic_proposal(intent, strategy):
    """No guessed visual observations or unbounded prompt rewriting."""
    requirements = [
        {
            "id": f"class-{i}",
            "description": c.description or c.name,
            "positive_prompt": c.description or c.name,
            "negative_prompt": f"scene without {c.name}",
            "class_names": [c.name],
        }
        for i, c in enumerate(intent.classes)
    ]
    requirements += [
        {
            "id": f"attribute-{i}",
            "description": text,
            "positive_prompt": text,
            "negative_prompt": f"absence of {text}",
        }
        for i, text in enumerate(intent.required_attributes)
    ]
    mode = (
        "none"
        if not intent.references
        else (
            "image_conditioned"
            if intent.operation in {"edit", "vary", "composite"}
            else "descriptive"
        )
    )
    total = intent.target_count * (
        len(intent.multi_view.views)
        if intent.multi_view.enabled and intent.count_semantics == "items"
        else 1
    )
    proposal = PlannerProposal.model_validate(
        {
            "summary": intent.use_case,
            "task_spec": intent.model_dump(mode="json"),
            "stages": [
                {
                    "index": 0,
                    "name": "Generate requested classes",
                    "type": intent.operation,
                    "adapter_id": strategy["adapter"],
                    "target_outputs": total,
                    "params": {
                        "negative_prompt": ", ".join(
                            re.sub(r"^(?:no|without|avoid)\s+", "", v.strip(), flags=re.I)
                            for v in intent.constraints.forbidden
                        ),
                        "target_class": intent.classes[0].name,
                        **(
                            {
                                "source_asset_id": str(intent.source_asset_id),
                                "background_asset_id": str(intent.background_asset_id),
                                "placement_region": intent.placement_region,
                            }
                            if intent.operation == "composite"
                            else {}
                        ),
                        **({"region": intent.edit_region} if intent.edit_region else {}),
                        **(
                            {"mask_asset_id": str(intent.mask_asset_id)}
                            if intent.mask_asset_id
                            else {}
                        ),
                    },
                }
            ],
            "factors": [],
            "policy_allowed": True,
            "reference_analysis": [],
            "visual_requirements": requirements,
            "strategy": {
                "reference_mode": mode,
                "rationale": "Explicit complete intent matched an implemented operation contract.",
                "limitations": [
                    "Quality is uncalibrated; preview, independent safety and review required."
                ],
            },
        }
    )
    stage = proposal.stages[0]
    stage.params = compile_generation(
        stage, [r.model_dump(mode="json") for r in proposal.visual_requirements], []
    )
    return proposal


def run_graph(prompt, references, adapters, overrides, resolve, embed=None, shadow=False):
    """The state contains IDs/hashes, never raw images or API secrets."""

    def node(name, operation):
        def run(state):
            result = operation(state)
            return {**result, "trace": [*state.get("trace", []), name]}

        return run

    ids = [str(r["id"]) for r in references]

    def extract(_state):
        intent = extract_intent(prompt, overrides, ids)
        return {"intent": intent.model_dump(mode="json") if intent else None}

    def retrieve(state):
        intent = TaskSpec.model_validate(state["intent"]) if state["intent"] else None
        return {
            "candidates": rank_strategies(
                prompt, intent, adapters, embed if intent is None else None
            )
        }

    def validate(state):
        intent = TaskSpec.model_validate(state["intent"]) if state["intent"] else None
        # Until calibrated, similarity never authorizes automatic routing. Source
        # semantics, multi-view and edits still use the retained validated planner.
        create = (
            intent
            and intent.operation == "create"
            and not intent.references
            and (not intent.edit_direction and intent.reference_role in {None, "none"})
        )
        edit = (
            intent
            and intent.operation == "edit"
            and intent.references
            and (intent.edit_direction and (intent.edit_region or intent.mask_asset_id))
        )
        vary = (
            intent
            and intent.operation == "vary"
            and intent.references
            and (intent.reference_role == "source" and not intent.preserve_attributes)
        )
        exact = intent and not intent.multi_view.enabled
        selected = (
            "cutout_composite"
            if intent and intent.operation == "composite"
            else "text_to_image"
            if create
            else "localized_edit"
            if edit
            else "source_variation"
            if vary
            else None
        )
        candidate = next((c for c in state["candidates"] if c["id"] == selected), None)
        return {
            "route": "deterministic"
            if exact and candidate
            else "shadow"
            if shadow
            else "unsupported"
            if intent and not state["candidates"]
            else "llm"
        }

    def build(state):
        intent = TaskSpec.model_validate(state["intent"])
        selected = {
            "create": "text_to_image",
            "edit": "localized_edit",
            "vary": "source_variation",
            "composite": "cutout_composite",
        }[intent.operation]
        candidate = next(c for c in state["candidates"] if c["id"] == selected)
        provider = None
        if intent.operation != "composite":
            from app.platform.generation.router import (
                StrategyUnavailable,
                resolve_generation_strategy,
            )

            try:
                adapter, _, provider = resolve_generation_strategy(intent, adapters)
                candidate = {**candidate, "adapter": adapter}
            except StrategyUnavailable as error:
                from app.platform.planning.planner import PlannerError

                raise PlannerError("generation_strategy_unavailable", str(error)) from error
        proposal = deterministic_proposal(intent, candidate)
        if provider == "cloudflare_workers_ai":
            proposal.stages[0].params.update(
                hosted_preview_provider=provider,
                hosted_preview_model=adapters[candidate["adapter"]].get("execution_model"),
            )
        return {"proposed": proposal.model_dump(mode="json"), "audit": []}

    def complex_intent(state):
        proposal, audit = resolve(state["candidates"])
        return {"proposed": proposal.model_dump(mode="json"), "audit": audit}

    def estimate(state):
        if not state.get("proposed"):
            return {}
        proposal = PlannerProposal.model_validate(state["proposed"])
        return {
            "estimates": consistent_estimate(
                proposal.stages,
                adapters,
                proposal.refinement.model_dump(),
                preview_count=get_settings().preview_count,
            )
        }

    graph = StateGraph(PlanningState)
    graph.add_node(
        "normalize_request",
        node(
            "normalize_request",
            lambda _s: {
                "request_hash": hashlib.sha256(
                    json.dumps([prompt, overrides, ids], default=str, sort_keys=True).encode()
                ).hexdigest(),
                "reference_ids": ids,
            },
        ),
    )
    graph.add_node("extract_known_fields", node("extract_known_fields", extract))
    graph.add_node(
        "load_capabilities",
        node("load_capabilities", lambda _s: {"capability_ids": sorted(adapters)}),
    )
    graph.add_node("retrieve_strategies", node("retrieve_strategies", retrieve))
    graph.add_node("validate_match", node("validate_match", validate))
    graph.add_node("compile_prompts", node("compile_prompts", build))
    graph.add_node("resolve_complex_intent", node("resolve_complex_intent", complex_intent))
    graph.add_node("estimate", node("estimate", estimate))
    graph.add_node(
        "validate_plan",
        node(
            "validate_plan",
            lambda s: {
                "proposed": PlannerProposal.model_validate(s["proposed"]).model_dump(mode="json")
            },
        ),
    )
    graph.add_edge(START, "normalize_request")
    graph.add_edge("normalize_request", "extract_known_fields")
    graph.add_edge("extract_known_fields", "load_capabilities")
    graph.add_edge("load_capabilities", "retrieve_strategies")
    graph.add_edge("retrieve_strategies", "validate_match")
    graph.add_conditional_edges(
        "validate_match",
        lambda s: s["route"],
        {
            "deterministic": "compile_prompts",
            "llm": "resolve_complex_intent",
            "shadow": END,
            "unsupported": END,
        },
    )
    graph.add_edge("compile_prompts", "estimate")
    graph.add_edge("resolve_complex_intent", "estimate")
    graph.add_edge("estimate", "validate_plan")
    graph.add_edge("validate_plan", END)
    with tracing_context(enabled=False):
        return graph.compile().invoke({"trace": []}, config={"recursion_limit": 20})
