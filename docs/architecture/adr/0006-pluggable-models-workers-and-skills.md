# ADR-0006: Pluggable Models, Workers, and Skills

**Status:** Accepted  
**Date:** 2026-12-01

## Context

Model providers and coding agents change quickly. The Factory must not be coupled to one vendor or agent product, and free-first operation must remain possible.

## Decision

Separate Model Provider, Coding Agent/Worker, and Factory Orchestrator. Define replaceable adapters and a qualification registry. OpenCode and Aider are candidate Worker adapters; Ollama is a local provider candidate; OpenRouter is optional. Benchmark candidates before selecting defaults.

Use Factory Skills, Project Skills, and Learning Skills with provenance, versioning, tests, review, approval, and rollback. Skills never grant permissions.

## Alternatives considered

- **One coding agent owns orchestration and policy:** rejected due to authority coupling.
- **Hard-code one provider:** rejected due to lock-in and changing terms.
- **Import large unqualified Skill libraries:** rejected due to provenance and instruction-injection risk.

## Consequences

Positive:
- Provider and Worker replacement without redesigning Factory Core.
- Qualification evidence informs routing.

Negative:
- Adapter contracts and benchmarks must be maintained.
- Local model capability may be constrained by available hardware.

## Follow-up

Define Worker and Model contracts, qualification tests, and reproducible same-task benchmarks.
