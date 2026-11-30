# ADR-0007: Risk-Based Autonomy and Scoped Approval

**Status:** Accepted  
**Date:** 2026-12-01

## Context

The product goal is full autonomy, including deployment, but uncontrolled autonomy would undermine project safety and owner authority.

## Decision

Provide Supervised, Balanced, and Autonomous modes. Balanced is the MVP default. Autonomy changes which policy-approved actions can proceed without a per-action prompt; it never expands capabilities or overrides policy.

High-risk actions are denied by default or require action-specific authorization. Approval is bound to action, project, environment, scope or patch digest, actor, and expiry. Relevant policy/scope changes invalidate it.

A policy may pre-authorize bounded future actions, including deployment after qualification, without turning that policy into unrestricted authority.

## Alternatives considered

- **Autonomous mode grants all permissions:** rejected.
- **Ask for approval for every low-risk action:** rejected as unnecessary friction.
- **Permanent unscoped approval:** rejected because it can be reused outside its intent.

## Consequences

Positive:
- Supports increasing autonomy without weakening governance.
- Approval history remains auditable.

Negative:
- Policy evaluation and authorization binding require careful implementation.
- User experience must clearly explain blockers and expiry.

## Follow-up

Define risk taxonomy, policy precedence, approval digest, expiry/revocation, and test cases for changed actions.
