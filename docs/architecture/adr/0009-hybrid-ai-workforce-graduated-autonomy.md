# ADR-0009: Hybrid AI Workforce with Graduated Autonomy

**Status:** Accepted for v1 planning implementation  
**Date:** 2026-12-02

## Context

The Gemini Coordinator experiment proved a narrow, approval-gated model-to-dispatch path. It did not prove multi-agent collaboration, general Worker qualification, runtime isolation, or safe autonomous execution. The existing Factory already owns WorkItems, policy, approvals, dispatch, leases, context assembly, model routing, verification, review, and delivery.

The next capability should organize specialized Agents and Workers without creating a parallel control plane or expanding execution permissions.

## Decision

1. Adopt a **hybrid team**: stable role contracts may be fulfilled by replaceable Agents, Workers, or deterministic Tools.
2. Adopt **graduated autonomy** levels L0–L4. Risk ceilings are low→L2, medium→L1, high/critical→L0 for the v1 planner.
3. Implement v1 as a deterministic planning layer: role catalogue, task-type team composition, executor-candidate matching through an injected trusted qualification verifier, and a digest-bound task DAG.
4. Keep v1 execution disabled. Workforce planning cannot invoke models, execute processes, dispatch attempts, grant capabilities, mutate WorkItem state, or perform Git/deployment operations.
5. Keep Factory Core, Policy Resolver, Approval Ledger, Coordinator, Context Builder, Resource-Aware Inference, Runtime, Verification, Review, and Delivery as the sole owners of their existing responsibilities.
6. Require independent QA and review; one executor cannot both implement and review/verify the same change.
7. Do not treat self-asserted qualification, experimental_unisolated runtime, or successful toy tests as production trust evidence.

## Alternatives considered

- **One autonomous Agent owns planning, execution, policy, and delivery:** rejected because it couples authority and execution and defeats least privilege.
- **Unbounded agent swarm with peer-created tasks:** rejected due to uncontrolled delegation, cost, loops, and unclear ownership.
- **Hard-code one provider/CLI per role:** rejected due to vendor lock-in and inability to use deterministic/local Workers.
- **Immediately enable multi-agent dispatch:** rejected until executor qualification, runtime isolation, capability enforcement, and Coordinator integration are proven.
- **Keep Workforce as documentation only:** rejected because a deterministic, testable planning core provides a useful contract without enabling unsafe execution.

## Consequences

Positive:
- Role responsibilities are independent of model/vendor identity.
- The team plan is deterministic, auditable, and testable.
- Existing Factory components remain the authority.
- Graduated autonomy can evolve without granting implicit permissions.
- The first implementation is local-first and adds no dependencies or paid services.

Negative:
- v1 creates plans but does not execute them.
- A trusted qualification verifier and registry must be supplied by a later integration.
- Sequential planning does not exploit safe parallelism.
- CLI, persistence, event integration, and real Agent adapters remain follow-up work.

## Follow-up

- Complete v1 planning core and tests.
- Define a bounded delegation protocol and Worker/Agent adapter contracts.
- Qualify runtime isolation and enforce approvals through the Tool Gateway/capability broker before enabling execution.
- Benchmark candidate Agents/Workers on identical tasks before selecting defaults.
- Revisit autonomy ceilings only with explicit evidence, policy tests, and owner approval.
