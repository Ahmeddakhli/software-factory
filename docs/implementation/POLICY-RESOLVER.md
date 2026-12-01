# Layered policy resolver (experimental)

The resolver applies a default-deny rule across six independent layers:

1. Factory
2. Project
3. Role
4. Task
5. Environment
6. Skill

An action is allowed only when every granting layer (Factory, Project, Role, Task, Environment) explicitly lists that exact action in `allow`. An explicit `deny` at any layer always wins. Missing grants deny by default. Skills cannot grant permissions; they may only add a deny.

## Policy document

The default template at `policies/default.json` denies all actions because its allow lists are empty.

```json
{
  "factory": {"allow": ["worker.execute"], "deny": []},
  "project": {"allow": ["worker.execute"], "deny": []},
  "role": {"allow": ["worker.execute"], "deny": []},
  "task": {"allow": ["worker.execute"], "deny": []},
  "environment": {"allow": ["worker.execute"], "deny": []},
  "skill": {"allow": [], "deny": []}
}
```

Only exact action identifiers are accepted; wildcards and unknown layers/rules are rejected.

## Resolve

```bash
sf policy resolve --file policies/default.json --action worker.execute
```

The JSON result includes the decision, reason code, explicit deny layers, missing grants, and a deterministic SHA-256 digest of the normalized policy document.

## Enforcement boundary

This is a deterministic policy decision component, not yet an enforcement boundary. It does not intercept filesystem/process/network/model/GitHub calls. The future Tool Gateway must call the resolver immediately before every operation and enforce the returned decision. Approval consumption must also be bound to the resolved policy digest and exact operation scope. A Worker or Skill must never be able to edit the active policy document or bypass the Gateway.
