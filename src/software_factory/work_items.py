"""WorkItem lifecycle rules.

This module is the public seam for validating lifecycle transitions. It has no
persistence, orchestration, or I/O side effects.
"""

from enum import StrEnum


class WorkItemState(StrEnum):
    CREATED = "created"
    TRIAGED = "triaged"
    READY = "ready"
    DISPATCHED = "dispatched"
    RUNNING = "running"
    VERIFYING = "verifying"
    REVIEWING = "reviewing"
    DELIVERED = "delivered"
    BLOCKED = "blocked"
    NEEDS_HUMAN_INPUT = "needs_human_input"
    FAILED = "failed"
    CANCELLED = "cancelled"


class InvalidTransition(ValueError):
    """Raised when a WorkItem transition is not part of the approved graph."""


_ALLOWED_TRANSITIONS: dict[WorkItemState, frozenset[WorkItemState]] = {
    WorkItemState.CREATED: frozenset({WorkItemState.TRIAGED, WorkItemState.BLOCKED}),
    WorkItemState.TRIAGED: frozenset({WorkItemState.READY, WorkItemState.BLOCKED}),
    WorkItemState.READY: frozenset({WorkItemState.DISPATCHED, WorkItemState.BLOCKED}),
    WorkItemState.DISPATCHED: frozenset({WorkItemState.RUNNING, WorkItemState.FAILED}),
    WorkItemState.RUNNING: frozenset({
        WorkItemState.VERIFYING, WorkItemState.FAILED, WorkItemState.CANCELLED,
    }),
    WorkItemState.VERIFYING: frozenset({
        WorkItemState.REVIEWING, WorkItemState.FAILED, WorkItemState.CANCELLED,
    }),
    WorkItemState.REVIEWING: frozenset({
        WorkItemState.DELIVERED, WorkItemState.RUNNING, WorkItemState.FAILED,
        WorkItemState.CANCELLED, WorkItemState.NEEDS_HUMAN_INPUT,
    }),
    WorkItemState.BLOCKED: frozenset({WorkItemState.READY}),
    WorkItemState.NEEDS_HUMAN_INPUT: frozenset({WorkItemState.READY}),
    WorkItemState.FAILED: frozenset({WorkItemState.READY}),
    WorkItemState.DELIVERED: frozenset(),
    WorkItemState.CANCELLED: frozenset(),
}


def transition(current: WorkItemState, target: WorkItemState) -> WorkItemState:
    """Validate and return a target state; callers persist only after this succeeds.

    Retry from Failed, unblock from Blocked, and resume from NeedsHumanInput
    all return to Ready. They do not jump directly into execution.
    """
    if not isinstance(current, WorkItemState) or not isinstance(target, WorkItemState):
        raise TypeError("current and target must be WorkItemState values")
    if target not in _ALLOWED_TRANSITIONS[current]:
        raise InvalidTransition(f"WorkItem cannot transition from {current.value} to {target.value}")
    return target
