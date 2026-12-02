# Spec Kit read-only feature preview

## Purpose

`sf spec-kit preview` inspects the pinned Spec Kit scaffold and summarizes one generated feature directory. It is a compatibility and manual-mapping aid only; it is not an importer and does not create Factory SDD artifacts.

## Usage

```bash
sf spec-kit preview \
  --root ./spec-kit-project \
  --feature-dir specs/001-booking-validation
```

The feature directory is a relative POSIX path under the scaffold root and must contain regular, non-symlink files. The preview inventories the complete bounded scaffold, then reads only `spec.md`, `plan.md`, and `tasks.md` for the selected feature.

## Output

The JSON response includes:
- Pinned Spec Kit version and commit as provenance claims; `provenance_verified` remains false.
- SHA-256 digests and sizes for each available feature source file.
- Markdown headings, requirement/success IDs, Given-scenario and user-story counts, task IDs, story references, and path references.
- Missing source files and the Factory-specific mapping gaps.
- Explicit `manual_mapping_required` for Specification, Technical Plan, and Task DAG.

## Non-adoption boundary

The preview never:
- Writes or imports Factory artifacts.
- Adopts generated Constitution content, Skills, scripts, integration manifests, or workflow registries.
- Executes any generated commands or project code.
- Creates a WorkItem, Workforce plan, delegation, approval, or dispatch attempt.
- Verifies upstream provenance or treats a caller-supplied version as proof.

Factory-owned artifact contracts, WorkItem identity, Coordinator scheduling, Workforce delegation, approvals, runtime qualification, and trusted verification remain authoritative. Any future conversion must be a separate reviewed feature with explicit field mapping and contract tests.

## Explicit mapping validation

After manual mapping, validate a mapping JSON without importing or writing it:

```bash
sf --db ~/.software-factory/factory.sqlite3 spec-kit validate-mapping \
  --root ./spec-kit-project \
  --feature-dir specs/001-booking-validation \
  --mapping-file ./spec-kit-mapping.json
```

The mapping document pins the Spec Kit version, commit, feature directory, and SHA-256 digests for `spec.md`, `plan.md`, and `tasks.md`. It supplies Factory-owned Specification, Technical Plan, Task DAG, Analysis Report, and optional Decision Log, Verification Evidence, and Workforce Binding artifacts. A source crosswalk must map every upstream FR requirement, SC success criterion, and T task ID to an existing Factory artifact ID exactly once.

Validation recomputes the source inventory, rejects stale source digests and incomplete crosswalks, validates the Factory artifact contracts, and confirms the registered WorkItem/optional Workforce binding through read-only preview. It returns `manual_review_required: true`; it does not approve, persist, adopt, or dispatch the mapping. User stories and Given/When/Then scenarios still require explicit representation in Factory acceptance criteria and independent owner review.
