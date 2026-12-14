from datetime import datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from app.platform.planning.planning_intelligence import (
    ReferenceObservation,
    RefinementPolicy,
    Strategy,
    VisualRequirement,
)
from app.platform.shared.contracts import PlanResponse, TaskSpec


class View(BaseModel):
    model_config = ConfigDict(from_attributes=True, extra="ignore")


class WorkspaceView(View):
    id: UUID
    name: str
    slug: str
    role: str = "owner"


class ProjectView(View):
    id: UUID
    workspace_id: UUID
    name: str
    description: str | None = None
    created_at: datetime


class AssetView(View):
    id: UUID
    original_filename: str
    status: str
    url: str
    thumb_url: str | None = None
    width: int | None = None
    height: int | None = None
    rejection_reason: str | None = None
    privacy_flags: dict[str, Any] = Field(default_factory=dict)


class UnderstandingView(View):
    orchestration: dict[str, Any] = Field(default_factory=dict)
    summary: str
    task_spec: TaskSpec
    intelligence_version: str | None = None
    reference_analysis: list[ReferenceObservation] = Field(default_factory=list)
    visual_requirements: list[VisualRequirement] = Field(default_factory=list)
    strategy: Strategy | None = None
    refinement: RefinementPolicy | None = None
    verification: dict[str, Any] = Field(default_factory=dict)
    plan_refinement_round: int = 0


class FeasibilityReason(View):
    factor: str
    impact: str
    note: str


class FeasibilityView(View):
    rating: str
    score: float
    reasons: list[FeasibilityReason]
    basis: str = "legacy_rubric"
    confidence: str = "low"
    calibrated: bool = False
    blockers: list[str] = Field(default_factory=list)
    limitations: list[str] = Field(default_factory=list)


class PlanView(PlanResponse):
    model_config = ConfigDict(extra="ignore")
    id: UUID
    task_spec: TaskSpec
    understanding: UnderstandingView
    feasibility: FeasibilityView


class Counters(View):
    generated: int
    accepted: int
    rejected: int
    review: int


class JobView(View):
    planning_progress: str | None = None
    id: UUID
    workspace_id: UUID
    project_id: UUID
    title: str
    state: str
    current_plan: PlanView | None = None
    current_plan_id: UUID | None = None
    target_count: int | None = None
    stage_cursor: int
    credits_spent: Decimal
    budget_cap_credits: Decimal | None = None
    error: dict[str, Any] | None = None
    counters: Counters = Field(
        default_factory=lambda: Counters(generated=0, accepted=0, rejected=0, review=0)
    )


class CheckView(View):
    check_id: str
    outcome: str
    score: float | None = None
    details: dict[str, Any]
    check_version: int = 1
    duration_ms: int | None = None
    created_at: datetime | None = None


class DecisionView(View):
    decision: str
    actor: str
    created_at: datetime


class ImageView(View):
    id: UUID
    url: str
    thumb_url: str | None = None
    status: str
    quality_score: float | None = None
    adapter_id: str | None = None
    adapter_version: str | None = None
    seed: int | None = None
    prompt: str | None = None
    width: int | None = None
    height: int | None = None
    parent_image_id: UUID | None = None
    parent_url: str | None = None
    conditioned_source_url: str | None = None
    edit_mask_url: str | None = None
    view_name: str | None = None
    params: dict[str, Any] = Field(default_factory=dict)
    labels: list[dict[str, Any]] = Field(default_factory=list)
    checks: list[CheckView] = Field(default_factory=list)
    decisions: list[DecisionView] = Field(default_factory=list)


class ReportSummary(View):
    generated: int
    accepted: int
    rejected: int
    review: int
    target: int | None = None
    credits_spent: str


class CheckStatistic(View):
    check_id: str
    outcome: str
    count: int


class ReportView(View):
    summary: ReportSummary
    class_balance: dict[str, int]
    verifier_stats: list[CheckStatistic]
    thresholds: dict[str, str]
    funnel: dict[str, Any] = Field(default_factory=dict)
    audit_estimates: dict[str, Any] | None = None
    coverage: list[dict[str, Any]] = Field(default_factory=list)
    domain_gap: dict[str, Any] = Field(default_factory=dict)
    diversity: dict[str, Any] = Field(default_factory=dict)


class ExportView(View):
    id: UUID
    status: str
    download_url: str | None = None
    error: str | None = None
    expires_at: datetime | None = None
    image_count: int | None = None
    byte_size: int | None = None


class WorkspaceList(View):
    items: list[WorkspaceView]
    next_cursor: str | None = None


class ProjectList(View):
    items: list[ProjectView]
    next_cursor: str | None = None


class JobList(View):
    items: list[JobView]
    next_cursor: str | None = None


class AssetList(View):
    items: list[AssetView]
    next_cursor: str | None = None


class PlanList(View):
    items: list[PlanView]
    next_cursor: str | None = None


class ImageList(View):
    items: list[ImageView]
    next_cursor: str | None = None
