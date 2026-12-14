import pytest

from app.domain.jobs import (
    ALLOWED_TRANSITIONS,
    InvalidStateTransition,
    JobState,
    can_transition,
    ensure_transition,
)


@pytest.mark.parametrize(
    ("current", "target"),
    [(current, target) for current, targets in ALLOWED_TRANSITIONS.items() for target in targets],
)
def test_all_documented_transitions_are_allowed(current: JobState, target: JobState) -> None:
    assert can_transition(current, target)
    ensure_transition(current, target)


@pytest.mark.parametrize(
    "terminal",
    [JobState.COMPLETED, JobState.CANCELLED, JobState.EXPIRED],
)
def test_terminal_states_have_no_outgoing_transitions(terminal: JobState) -> None:
    assert ALLOWED_TRANSITIONS[terminal] == frozenset()


def test_invalid_transition_has_stable_error_code() -> None:
    with pytest.raises(InvalidStateTransition) as captured:
        ensure_transition(JobState.DRAFT, JobState.RUNNING)

    assert captured.value.code == "invalid_state_transition"
    assert captured.value.current is JobState.DRAFT
    assert captured.value.target is JobState.RUNNING


@pytest.mark.parametrize("state", [JobState.PLANNING, JobState.QUEUED, JobState.PREVIEW_RUNNING])
def test_active_non_running_states_can_be_cancelled(state):
    assert can_transition(state, JobState.CANCELLED)
