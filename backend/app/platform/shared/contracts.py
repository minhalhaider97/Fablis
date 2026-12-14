from datetime import datetime
from decimal import Decimal
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StrictInt, model_validator

from app.platform.planning.planning_intelligence import (
    ReferenceObservation,
    RefinementPolicy,
    Region,
    Strategy,
    VisualRequirement,
)


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ClassDef(Contract):
    name: str = Field(min_length=1, max_length=100)
    kind: Literal["object", "defect"] = "object"
    description: str | None = None
    presence: Literal["present", "absent"] = "present"
    absent_targets: list[str] = Field(default_factory=list, max_length=20)

    @model_validator(mode="after")
    def negative_definition(self):
        if self.presence == "absent" and (not self.absent_targets or not self.description):
            raise ValueError(
                "Negative classes require explicit absent targets and scene description"
            )
        if self.presence == "present" and self.absent_targets:
            raise ValueError("Absent targets require presence=absent")
        if any(not target.strip() or len(target) > 100 for target in self.absent_targets):
            raise ValueError("Negative targets must be nonempty, bounded names")
        return self


class MultiView(Contract):
    enabled: bool = False
    views: list[str] = Field(default_factory=list, max_length=20)


class CustomVariation(Contract):
    name: str
    values: list[str]


class Variations(Contract):
    lighting: list[str] = Field(default_factory=list)
    severity: list[str] = Field(default_factory=list)
    custom: list[CustomVariation] = Field(default_factory=list)

    @model_validator(mode="after")
    def normalize_axes(self):
        aliases = {
            "environments": "environment",
            "camera angles": "camera angle",
            "colors": "color",
            "colours": "color",
            "colour": "color",
        }
        grouped = {"lighting": list(self.lighting), "severity": list(self.severity)}
        for axis in self.custom:
            name = " ".join(axis.name.replace("_", " ").casefold().split())
            name = aliases.get(name, name)
            grouped.setdefault(name, []).extend(axis.values)

        def unique(values):
            result = {}
            for value in values:
                if value.strip():
                    result.setdefault(value.strip().casefold(), value.strip())
            return list(result.values())

        self.lighting, self.severity = (
            unique(grouped.pop("lighting")),
            unique(grouped.pop("severity")),
        )
        self.custom = [
            CustomVariation(name=k, values=unique(v)) for k, v in grouped.items() if k and unique(v)
        ]
        return self


class Split(Contract):
    train: float = Field(default=0.8, ge=0, le=1)
    val: float = Field(default=0.1, ge=0, le=1)
    test: float = Field(default=0.1, ge=0, le=1)

    @model_validator(mode="after")
    def valid_sum(self):
        if abs(self.train + self.val + self.test - 1) > 1e-6:
            raise ValueError("Split fractions must sum to one")
        return self


class Constraints(Contract):
    max_budget_credits: Decimal | None = Field(default=None, gt=0)
    forbidden: list[str] = Field(default_factory=list)
    max_inference_cost_usd: Decimal | None = Field(default=None, gt=0)


class TaskSpec(Contract):
    reference_transfer: Literal["direct", "semantic"] = "direct"
    generation_subject: str | None = Field(default=None, min_length=1, max_length=200)
    visual_description: str | None = Field(default=None, min_length=1, max_length=700)
    target_attribute: str | None = Field(default=None, min_length=1, max_length=200)
    reference_purpose: (
        Literal[
            "descriptive",
            "appearance",
            "attribute",
            "identity",
            "structure",
            "source_variation",
            "source_edit",
        ]
        | None
    ) = None
    reference_region: list[float] | None = Field(default=None, min_length=4, max_length=4)
    schema_version: Literal["1.0"] = "1.0"
    use_case: str
    classes: list[ClassDef] = Field(min_length=1, max_length=100)
    label_type: Literal["classification", "bbox", "mask"]
    target_count: int = Field(ge=1, le=50000, strict=True)
    count_semantics: Literal["images", "items"] = "images"
    multi_view: MultiView = Field(default_factory=MultiView)
    variations: Variations = Field(default_factory=Variations)
    quality_level: Literal["fast", "balanced", "strict"] = "balanced"
    split: Split = Field(default_factory=Split)
    constraints: Constraints = Field(default_factory=Constraints)
    references: list[UUID] = Field(default_factory=list, max_length=100)
    operation: Literal["create", "vary", "edit", "composite"] | None = None
    edit_direction: Literal["add", "remove", "replace"] | None = None
    edit_target: str | None = Field(default=None, max_length=300)
    preserve_attributes: list[str] = Field(default_factory=list, max_length=20)
    required_attributes: list[str] = Field(default_factory=list, max_length=20)
    reference_role: Literal["none", "inspiration", "source", "structure", "identity"] | None = None
    class_allocation: dict[str, StrictInt] = Field(default_factory=dict)
    provenance: dict[str, Literal["user", "default", "inferred"]] = Field(default_factory=dict)
    edit_region: list[float] | None = None
    mask_asset_id: UUID | None = None
    source_asset_id: UUID | None = None
    background_asset_id: UUID | None = None
    placement_region: list[float] | None = Field(default=None, min_length=4, max_length=4)

    @model_validator(mode="after")
    def validate_counts(self):
        if self.reference_region is not None:
            Region(description="User reference region", box=self.reference_region, confidence=1)
            if not self.references:
                raise ValueError("Reference region requires attached source pixels")
        if len({c.name.casefold() for c in self.classes}) != len(self.classes):
            raise ValueError("Class names must be unique")
        if self.label_type != "classification":
            positives = {c.name for c in self.classes if c.presence == "present"}
            if not positives or any(
                c.presence == "absent" and set(c.absent_targets) != positives for c in self.classes
            ):
                raise ValueError(
                    "Spatial negative examples must exclude all declared object classes"
                )
        if self.multi_view.enabled and not self.multi_view.views:
            raise ValueError("Multi-view datasets require view names")
        count = self.target_count
        if self.count_semantics == "items" and self.multi_view.enabled:
            count *= len(self.multi_view.views)
        if count > 50000:
            raise ValueError("Maximum is 50,000 accepted images, including all views")
        if self.class_allocation:
            if set(self.class_allocation) != {c.name for c in self.classes}:
                raise ValueError("Class allocation must name every requested class exactly")
            if any(type(n) is not int or n < 0 for n in self.class_allocation.values()):
                raise ValueError("Class allocations must be nonnegative integer counts")
            if sum(self.class_allocation.values()) != self.target_count:
                raise ValueError(
                    "Class allocations must sum to target_count in count_semantics units"
                )
        if self.edit_direction and (self.operation != "edit" or not self.edit_target):
            raise ValueError("Edit direction requires operation=edit and an explicit edit_target")
        if self.reference_role in {"source", "structure", "identity"} and not self.references:
            raise ValueError("This reference role requires source assets")
        if self.reference_role == "none" and self.references:
            raise ValueError("reference_role=none conflicts with supplied references")
        if self.source_asset_id and self.source_asset_id not in self.references:
            raise ValueError("Source selection must be an authorized attached reference")
        if (
            self.operation in {"edit", "vary", "composite"} or self.preserve_attributes
        ) and not self.references:
            raise ValueError("Source operations and preservation require source assets")
        if self.edit_region is not None:
            Region(description="User edit region", box=self.edit_region, confidence=1)
        if self.operation == "composite":
            if not all(
                (
                    self.source_asset_id,
                    self.background_asset_id,
                    self.mask_asset_id,
                    self.placement_region,
                )
            ):
                raise ValueError("Composite requires source, background, cutout mask and placement")
            if self.source_asset_id == self.background_asset_id or not {
                self.source_asset_id,
                self.background_asset_id,
            }.issubset(set(self.references)):
                raise ValueError(
                    "Composite source/background must be distinct authorized references"
                )
            Region(description="Composite placement", box=self.placement_region, confidence=1)
        return self


class Stage(Contract):
    index: int = Field(ge=0)
    type: Literal["create", "edit", "composite", "vary"]
    name: str
    adapter_id: str
    input_from: str | int = "references"
    params: dict[str, Any] = Field(default_factory=dict)
    target_outputs: int = Field(ge=1, le=50000)
    checkpoint_after: bool = False
    gates: dict[str, float] = Field(default_factory=lambda: {"min_accept_rate": 0.35})
    requirement_ids: list[str] = Field(default_factory=list, max_length=20)


class Factor(Contract):
    factor: str
    impact: Literal["positive", "negative"]
    note: str


class Question(Contract):
    id: str
    text: str
    options: list[str] = Field(min_length=1)
    default: str
    blocking: bool = False
    kind: Literal["intent", "runtime"] = "intent"


class Risk(Contract):
    id: str
    severity: Literal["low", "medium", "high"]
    text: str
    mitigation: str
    mitigation_stage_indices: list[int] = Field(default_factory=list)
    requires_review: bool = True


class Assumption(Contract):
    text: str


class PlannerProposal(Contract):
    summary: str
    task_spec: TaskSpec
    stages: list[Stage] = Field(min_length=1, max_length=10)
    factors: list[Factor]
    risks: list[Risk] = Field(default_factory=list)
    questions: list[Question] = Field(default_factory=list, max_length=3)
    assumptions: list[Assumption] = Field(default_factory=list)
    policy_allowed: bool
    reference_analysis: list[ReferenceObservation] = Field(default_factory=list, max_length=100)
    visual_requirements: list[VisualRequirement] = Field(min_length=1, max_length=20)
    strategy: Strategy
    refinement: RefinementPolicy = Field(default_factory=RefinementPolicy)
    orchestration: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def chain_valid(self):
        for index, category in enumerate(self.task_spec.classes):
            if category.presence != "absent":
                continue
            requirement_id = f"negative-class-{index}"
            if not any(r.id == requirement_id for r in self.visual_requirements):
                targets = ", ".join(category.absent_targets)
                self.visual_requirements.append(
                    VisualRequirement(
                        id=requirement_id,
                        description="No visible " + targets,
                        positive_prompt="Scene without " + targets,
                        negative_prompt="Visible " + targets,
                        class_names=[category.name],
                        hard=True,
                    )
                )
            if (
                self.stages[-1].requirement_ids
                and requirement_id not in self.stages[-1].requirement_ids
            ):
                self.stages[-1].requirement_ids.append(requirement_id)
        required = [(text, "absence of " + text) for text in self.task_spec.required_attributes]
        context = self.task_spec.visual_description
        if context:
            required.append((context, "Unknown visual contrast"))
        for text in (self.task_spec.generation_subject, self.task_spec.target_attribute):
            if text and (not context or text.casefold() not in context.casefold()):
                required.append((text, "Unknown visual contrast"))
        import re

        for value in self.task_spec.constraints.forbidden:
            target = re.sub(r"^(?:no|without|avoid)\s+", "", value.strip(), flags=re.I)
            if target:
                required.append(("without " + target, "visible " + target))
        required += [
            (f"unchanged {text}", f"changed {text}") for text in self.task_spec.preserve_attributes
        ]
        if self.task_spec.edit_direction and self.task_spec.edit_target:
            target = self.task_spec.edit_target
            required.append(
                (f"without {target}", f"visible {target}")
                if self.task_spec.edit_direction == "remove"
                else (f"visible {target}", f"without {target}")
                if self.task_spec.edit_direction == "add"
                else (
                    "replacement " + ", ".join(self.task_spec.required_attributes),
                    "original " + target,
                )
            )
            if (
                self.task_spec.edit_direction == "replace"
                and not self.task_spec.required_attributes
            ):
                raise ValueError("Replacement requires explicit replacement attributes")
        existing = {
            r.positive_prompt.casefold()
            for r in self.visual_requirements
            if r.hard and not r.class_names
        }
        explicit_ids = []
        for index, (text, negative) in enumerate(required):
            if text.casefold() not in existing:
                self.visual_requirements.append(
                    VisualRequirement(
                        id=f"explicit-requirement-{index}",
                        description=text,
                        positive_prompt=text,
                        negative_prompt=negative,
                        hard=True,
                    )
                )
                existing.add(text.casefold())
                explicit_ids.append(f"explicit-requirement-{index}")
        if self.stages[-1].requirement_ids:
            self.stages[-1].requirement_ids = list(
                dict.fromkeys([*self.stages[-1].requirement_ids, *explicit_ids])
            )
        if len(self.visual_requirements) > 20:
            raise ValueError("Explicit requirements exceed the supported requirement count")
        if not self.task_spec.references and self.strategy.reference_mode != "none":
            raise ValueError("Reference-free creation must use reference_mode=none")
        if not self.task_spec.references and self.reference_analysis:
            raise ValueError("Reference-free creation cannot claim reference observations")
        for index, stage in enumerate(self.stages):
            if stage.index != index:
                raise ValueError("Stage indices must be sequential, starting at zero")
            if stage.input_from == "references":
                selected = stage.params.get("source_asset_id")
                if index == 0 and self.task_spec.source_asset_id:
                    if selected and str(selected) != str(self.task_spec.source_asset_id):
                        raise ValueError("Stage source selection conflicts with explicit intent")
                    stage.params["source_asset_id"] = str(self.task_spec.source_asset_id)
                    selected = stage.params["source_asset_id"]
                if selected and UUID(str(selected)) not in self.task_spec.references:
                    raise ValueError("Stage source is not an authorized attached reference")
            if stage.input_from != "references" and (
                not isinstance(stage.input_from, int) or not 0 <= stage.input_from < index
            ):
                raise ValueError("Stages can only reference earlier stage indices")
            if not 0 <= stage.gates.get("min_accept_rate", 0.35) <= 1:
                raise ValueError("Acceptance gate must be between zero and one")
            if (
                not self.task_spec.references
                and stage.input_from == "references"
                and not (stage.type == "create" and stage.adapter_id == "diffusers_t2i")
            ):
                raise ValueError("Source-dependent stages require references or an earlier stage")
        for question in self.questions:
            if question.default not in question.options:
                raise ValueError("Question default must be an available option")
        ids = {r.id for r in self.visual_requirements}
        if len(ids) != len(self.visual_requirements):
            raise ValueError("Visual requirement IDs must be unique")
        for stage in self.stages:
            if set(stage.requirement_ids) - ids:
                raise ValueError("Stage refers to an unknown visual requirement")
        classes = {c.name for c in self.task_spec.classes}
        if any(set(r.class_names) - classes for r in self.visual_requirements):
            raise ValueError("A visual requirement refers to an unknown class")
        for risk in self.risks:
            if any(
                index < 0 or index >= len(self.stages) for index in risk.mitigation_stage_indices
            ):
                raise ValueError("Risk mitigation must reference actual stage indices")
            if (
                risk.severity == "high"
                and not risk.mitigation_stage_indices
                and not risk.requires_review
            ):
                raise ValueError("Unmitigated high risks must require explicit human review")
        target = self.task_spec.target_count
        if self.task_spec.count_semantics == "items" and self.task_spec.multi_view.enabled:
            target *= len(self.task_spec.multi_view.views)
        if self.stages[-1].target_outputs != target:
            raise ValueError("Final stage target must match the requested total image count")
        return self


class JobRequest(Contract):
    prompt: str = Field(min_length=5, max_length=12000)
    reference_asset_ids: list[UUID] = Field(default_factory=list, max_length=100)
    overrides: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def valid_overrides(self):
        TaskOverrides.model_validate(self.overrides)
        return self


class TaskOverrides(Contract):
    reference_transfer: Literal["direct", "semantic"] | None = None
    reference_purpose: (
        Literal[
            "descriptive",
            "appearance",
            "attribute",
            "identity",
            "structure",
            "source_variation",
            "source_edit",
        ]
        | None
    ) = None
    reference_region: list[float] | None = Field(default=None, min_length=4, max_length=4)
    source_asset_id: UUID | None = None
    background_asset_id: UUID | None = None
    placement_region: list[float] | None = Field(default=None, min_length=4, max_length=4)
    target_count: int | None = Field(default=None, ge=1, le=50000, strict=True)
    label_type: Literal["classification", "bbox", "mask"] | None = None
    quality_level: Literal["fast", "balanced", "strict"] | None = None
    classes: list[ClassDef] | None = Field(default=None, min_length=1, max_length=100)
    count_semantics: Literal["images", "items"] | None = None
    multi_view: MultiView | None = None
    variations: Variations | None = None
    split: Split | None = None
    constraints: Constraints | None = None
    operation: Literal["create", "vary", "edit", "composite"] | None = None
    edit_direction: Literal["add", "remove", "replace"] | None = None
    edit_target: str | None = None
    preserve_attributes: list[str] | None = None
    required_attributes: list[str] | None = None
    reference_role: Literal["none", "inspiration", "source", "structure", "identity"] | None = None
    class_allocation: dict[str, StrictInt] | None = None
    edit_region: list[float] | None = None
    mask_asset_id: UUID | None = None

    @model_validator(mode="after")
    def no_null_overrides(self):
        if any(getattr(self, name) is None for name in self.model_fields_set):
            raise ValueError("Explicit overrides cannot be null")
        return self


class StagePatch(Contract):
    index: int = Field(ge=0)
    adapter_id: str | None = Field(default=None, min_length=1)
    checkpoint_after: bool | None = None
    params: dict[str, Any] | None = None


class PlanPatch(TaskOverrides):
    stages: list[StagePatch] | None = Field(default=None, min_length=1, max_length=10)


class Revision(Contract):
    instruction: str | None = Field(default=None, max_length=4000)
    patch: dict[str, Any] | None = None

    @model_validator(mode="after")
    def exactly_one(self):
        if bool(self.instruction) == bool(self.patch):
            raise ValueError("Provide either instruction or patch")
        if self.patch:
            PlanPatch.model_validate(self.patch)
        return self


class Approval(Contract):
    budget_cap_credits: Decimal | None = Field(default=None, gt=0)
    acknowledge_poor_feasibility: bool = False
    policy_reviewed: bool = False
    confirmed_regions: list[int] = Field(default_factory=list, max_length=10)


class Range(Contract):
    low: float
    high: float


class Estimate(Contract):
    generated_images: Range
    accepted_images: Range
    credits: Range
    preview_credits: Range | None = None
    full_run_credits: Range | None = None
    duration_minutes: Range
    confidence: Literal["low", "medium", "high"]
    basis: Literal["defaults", "history"]
    notes: list[str] = Field(default_factory=list)


class PlanResponse(Contract):
    schema_version: Literal["1.0"] = "1.0"
    plan_id: UUID
    job_id: UUID
    version: int
    understanding: dict[str, Any]
    stages: list[Stage]
    feasibility: dict[str, Any]
    estimates: Estimate
    risks: list[Risk]
    questions: list[Question]
    assumptions: list[Assumption]
    expires_at: datetime
    diff_from_prev: dict[str, Any] | None = None
