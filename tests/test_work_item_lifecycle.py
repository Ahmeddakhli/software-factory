"""Behavioral contract for the public WorkItem lifecycle seam."""

import unittest

from software_factory.work_items import InvalidTransition, WorkItemState, transition


class WorkItemLifecycleTests(unittest.TestCase):
    def test_all_documented_transitions_are_accepted(self):
        allowed = {
            (WorkItemState.CREATED, WorkItemState.TRIAGED),
            (WorkItemState.TRIAGED, WorkItemState.READY),
            (WorkItemState.READY, WorkItemState.DISPATCHED),
            (WorkItemState.DISPATCHED, WorkItemState.RUNNING),
            (WorkItemState.RUNNING, WorkItemState.VERIFYING),
            (WorkItemState.VERIFYING, WorkItemState.REVIEWING),
            (WorkItemState.REVIEWING, WorkItemState.DELIVERED),
            (WorkItemState.REVIEWING, WorkItemState.RUNNING),
            (WorkItemState.CREATED, WorkItemState.BLOCKED),
            (WorkItemState.TRIAGED, WorkItemState.BLOCKED),
            (WorkItemState.READY, WorkItemState.BLOCKED),
            (WorkItemState.DISPATCHED, WorkItemState.FAILED),
            (WorkItemState.RUNNING, WorkItemState.FAILED),
            (WorkItemState.VERIFYING, WorkItemState.FAILED),
            (WorkItemState.REVIEWING, WorkItemState.FAILED),
            (WorkItemState.RUNNING, WorkItemState.CANCELLED),
            (WorkItemState.VERIFYING, WorkItemState.CANCELLED),
            (WorkItemState.REVIEWING, WorkItemState.CANCELLED),
            (WorkItemState.REVIEWING, WorkItemState.NEEDS_HUMAN_INPUT),
            (WorkItemState.BLOCKED, WorkItemState.READY),
            (WorkItemState.NEEDS_HUMAN_INPUT, WorkItemState.READY),
            (WorkItemState.FAILED, WorkItemState.READY),
        }
        for current, target in allowed:
            with self.subTest(current=current, target=target):
                self.assertEqual(transition(current, target), target)

    def test_undocumented_transitions_are_rejected(self):
        forbidden = [
            (WorkItemState.CREATED, WorkItemState.RUNNING),
            (WorkItemState.DELIVERED, WorkItemState.READY),
            (WorkItemState.CANCELLED, WorkItemState.READY),
            (WorkItemState.FAILED, WorkItemState.RUNNING),
            (WorkItemState.DISPATCHED, WorkItemState.CANCELLED),
        ]
        for current, target in forbidden:
            with self.subTest(current=current, target=target):
                with self.assertRaises(InvalidTransition):
                    transition(current, target)

    def test_same_state_transition_is_rejected(self):
        with self.assertRaises(InvalidTransition):
            transition(WorkItemState.READY, WorkItemState.READY)

    def test_transition_requires_enum_values(self):
        with self.assertRaises(TypeError):
            transition("ready", WorkItemState.DISPATCHED)


if __name__ == "__main__":
    unittest.main()
