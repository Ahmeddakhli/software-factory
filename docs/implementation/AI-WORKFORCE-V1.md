# AI Workforce Layer v1 — Implementation Notes

**Status:** Planning core implemented; execution intentionally disabled  
**Related:** [Architecture specification](../architecture/AI-WORKFORCE-V1-SPEC.md), [ADR-0009](../architecture/adr/0009-hybrid-ai-workforce-graduated-autonomy.md)

## Implemented

The `software_factory.workforce` module provides:

- `list_roles()`: deterministic provider-neutral built-in role catalogue.
- `ExecutorCandidate`: immutable executor descriptor with role, capability, kind, and qualification digest.
- `plan_workforce(...)`: deterministic team composition, risk-bounded autonomy, qualification-aware assignment, and task DAG generation.
- `WorkforceError`: fail-closed validation errors.

Example:

```python
from software_factory.workforce import plan_workforce

plan = plan_workforce(
    {
        "work_item_id": "work-123",
        "project_id": "transitx",
        "title": "Fix booking validation",
        "description": "Reject invalid booking input.",
        "acceptance_criteria": ["Invalid input is rejected"],
    },
    task_type="bugfix",
    risk="low",
    requested_autonomy="L1",
)

assert plan["team_pattern"] == "hybrid"
assert plan["execution_enabled"] is False
```

To assign executor candidates, the caller must provide a trusted `qualification_verifier`. The verifier receives a role-specific claim containing the executor ID, executor kind, qualification digest, project ID, and WorkItem ID. Only literal `True` accepts the candidate. Without a verifier, candidates remain unassigned.

## Safety properties

- The module has no database, network, process, model-provider, Git, or deployment integration.
- It cannot transition a WorkItem or create/consume approvals.
- It cannot mint capabilities or alter policy.
- Risk clamps requested autonomy to the v1 ceiling.
- Developer, QA, Code Reviewer, Architect, and Security Reviewer independence constraints are enforced.
- Task dependencies are sequential in v1; no parallel dispatch is requested.
- `execution_enabled` and `dispatch_performed` are always false.

## Verification

Run:

```bash
python -m pytest tests/test_workforce.py -q
python -m pytest
```

The GitHub Actions Factory CI workflow runs the full suite on the implementation PR.

## Not implemented yet

- CLI commands and persisted Workforce plans/events.
- Live Agent/Worker adapters or model calls.
- Coordinator dispatch from Workforce plans.
- Multi-agent messaging, dynamic replanning, retries, or concurrency.
- Trusted qualification registry/signature root.
- Runtime isolation qualification and capability-token enforcement.

Do not enable execution by changing the output flags. Execution requires a separate implementation that integrates existing Policy, Approval, Context, Resource-Aware Inference, Tool Gateway, Coordinator, and qualified Runtime boundaries.


## CLI

List roles:

```bash
sf workforce roles
```

Create a JSON input file (inside the current working directory):

```json
{
  "work_item": {
    "work_item_id": "work-123",
    "project_id": "transitx",
    "title": "Fix booking validation",
    "description": "Reject invalid booking input.",
    "acceptance_criteria": ["Invalid input is rejected"]
  },
  "task_type": "bugfix",
  "risk": "low",
  "requested_autonomy": "L1"
}
```

Generate a plan:

```bash
sf workforce plan --file workforce.json
```

The CLI deliberately does not accept executor candidates because it has no configured trusted qualification registry. It therefore produces an unstaffed plan and never dispatches it.
