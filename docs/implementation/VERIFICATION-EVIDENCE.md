# Verification evidence (T-014)

Schema v5 adds append-only verification runs and per-acceptance-criterion evidence.

## Fixture evidence intake

A fixture verification can be recorded only when:
- The referenced dispatch attempt is already `Succeeded`.
- The WorkItem is in `Verifying`.
- The submitted result list covers every acceptance criterion exactly once.
- Each result is explicitly `Passed`, `Failed`, or `NotRun` and includes a bounded summary.

The Factory obtains criterion text from the persisted WorkItem; callers cannot substitute it. Every evidence record is bound to the dispatch contract digest and receives a SHA-256 digest over its canonical evidence fields. Verification runs and checks are append-only.

Fixture records are always stored as `verifier_kind=fixture`, `trusted=0`, and `evidence_type=fixture`. Their overall result can be Passed, Failed, or Incomplete, but fixture success is never trusted verification and never makes a WorkItem eligible for delivery.

## Trusted verification gate

`verification_gate` reports readiness for independent review only when a trusted Passed verification exists for the current WorkItem version and its linked dispatch attempt remains Succeeded. It does not authorize delivery: the final delivery gate remains unimplemented until independent review and T-016 are complete. The `TrustedVerificationAdapter` currently fails closed: it cannot be used until an isolated verifier and protected evidence channel are qualified.

## CLI

```bash
sf verify fixture --attempt-id <attempt-uuid> --file <fixture-results.json>
sf verify list --work-item <work-item-uuid>
sf verify gate --work-item <work-item-uuid>
sf verify status
```

Fixture input JSON is a list with one object per acceptance criterion:

```json
[
  {"criterion_index": 0, "status": "Passed", "summary": "Fixture-only example"},
  {"criterion_index": 1, "status": "NotRun", "summary": "No fixture supplied"}
]
```

This interface records test fixtures only. It does not run project tests, inspect source code, or establish acceptance. Trusted verification requires a separately qualified runtime and verifier; do not treat this feature as proof that TransitX or another project works.
