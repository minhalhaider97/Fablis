from enum import StrEnum


class JobState(StrEnum):
    DRAFT = "draft"
    PLANNING = "planning"
    NEEDS_INPUT = "needs_input"
    PLAN_READY = "plan_ready"
    PREVIEW_RUNNING = "preview_running"
    PREVIEW_READY = "preview_ready"
    QUEUED = "queued"
    RUNNING = "running"
    AWAITING_CHECKPOINT = "awaiting_checkpoint"
    PAUSED_BUDGET = "paused_budget"
    FINALIZING = "finalizing"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"
    EXPIRED = "expired"


ALLOWED_TRANSITIONS: dict[JobState, frozenset[JobState]] = {
    JobState.DRAFT: frozenset({JobState.PLANNING, JobState.CANCELLED}),
    JobState.PLANNING: frozenset(
        {
            JobState.NEEDS_INPUT,
            JobState.PLAN_READY,
            JobState.PREVIEW_READY,
            JobState.FAILED,
            JobState.CANCELLED,
        }
    ),
    JobState.NEEDS_INPUT: frozenset({JobState.PLANNING, JobState.CANCELLED, JobState.EXPIRED}),
    JobState.PLAN_READY: frozenset(
        {
            JobState.PLANNING,
            JobState.PREVIEW_RUNNING,
            JobState.QUEUED,
            JobState.CANCELLED,
            JobState.EXPIRED,
        }
    ),
    JobState.PREVIEW_RUNNING: frozenset(
        {JobState.PREVIEW_READY, JobState.FAILED, JobState.PAUSED_BUDGET, JobState.CANCELLED}
    ),
    JobState.PREVIEW_READY: frozenset(
        {JobState.PLANNING, JobState.QUEUED, JobState.CANCELLED, JobState.EXPIRED}
    ),
    JobState.QUEUED: frozenset({JobState.RUNNING, JobState.CANCELLED}),
    JobState.RUNNING: frozenset(
        {
            JobState.AWAITING_CHECKPOINT,
            JobState.PAUSED_BUDGET,
            JobState.FINALIZING,
            JobState.FAILED,
            JobState.CANCELLED,
        }
    ),
    JobState.AWAITING_CHECKPOINT: frozenset(
        {JobState.RUNNING, JobState.FINALIZING, JobState.CANCELLED}
    ),
    JobState.PAUSED_BUDGET: frozenset(
        {JobState.RUNNING, JobState.PREVIEW_RUNNING, JobState.FINALIZING, JobState.CANCELLED}
    ),
    JobState.FINALIZING: frozenset({JobState.COMPLETED, JobState.FAILED}),
    JobState.FAILED: frozenset({JobState.QUEUED, JobState.PREVIEW_RUNNING}),
    JobState.COMPLETED: frozenset(),
    JobState.CANCELLED: frozenset(),
    JobState.EXPIRED: frozenset(),
}


class InvalidStateTransition(ValueError):
    code = "invalid_state_transition"

    def __init__(self, current: JobState, target: JobState) -> None:
        self.current = current
        self.target = target
        super().__init__(f"Cannot transition job from {current.value} to {target.value}")


def can_transition(current: JobState, target: JobState) -> bool:
    return target in ALLOWED_TRANSITIONS[current]


def ensure_transition(current: JobState, target: JobState) -> None:
    if not can_transition(current, target):
        raise InvalidStateTransition(current, target)
