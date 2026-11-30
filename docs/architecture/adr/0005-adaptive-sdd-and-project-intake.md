# ADR-0005: Project Onboarding and Adaptive SDD

**Status:** Accepted  
**Date:** 2026-12-01

## Context

Projects and tasks vary in size and risk. Requiring a full specification for every trivial change slows work, while skipping analysis for high-impact changes hides risk.

## Decision

Onboard local, Git, and new projects through a Project Profile and discovery process. Record the source, repository revision, timestamp, and confidence of discovered facts. Readiness is Ready, Ready with Warnings, or Blocked.

Normalize all intake sources into WorkItem candidates. Choose SDD depth by task size and risk:
- Small clear task: Direct Task.
- Bounded bug: Investigation, Task, Verification.
- Medium feature: concise Specify, Plan, Tasks.
- Large feature: full Spec Kit-compatible SDD.
- Architecture/security: full SDD plus additional review and approval.

Material ambiguity blocks execution; safe reversible assumptions may be recorded for minor ambiguity.

## Alternatives considered

- **Full SDD for every task:** rejected as disproportionate.
- **No structured SDD:** rejected because assumptions and acceptance criteria become hidden.
- **Treat project discovery as trusted policy:** rejected because repository content is untrusted.

## Consequences

Positive:
- Process effort scales with risk and complexity.
- Project understanding is reusable and traceable.

Negative:
- Classification rules and readiness checks require tests and calibration.
- Project Knowledge needs freshness controls.

## Follow-up

Define task classification rules, discovery adapters, freshness metadata, and intake deduplication.
