# Project manifests (schema v1)

Software Factory uses a strict JSON manifest as the declarative registration record for each project.

## Rules

- Unknown fields fail validation; update the schema version before extending the contract.
- Unknown project facts remain `null` or empty. Do not infer a stack or invent build/test commands.
- Commands are represented as argument arrays (`argv`), never shell command strings. The manifest validator does not execute them.
- Schema v1 fixes network access to `deny` and secret access to `none`.
- Workspace roots and protected paths must be relative paths and may not traverse upward.
- A valid manifest is descriptive metadata, not permission to execute code or a qualification of any runtime.

## Validate

```bash
sf project validate-manifest --file projects/transitx/project.json
```

## Diagnose onboarding readiness

```bash
sf project diagnose --file projects/transitx/project.json
```

The command emits a JSON report with blocking, warning, and informational findings. It reads only the manifest; it does not clone repositories, inspect source files, execute commands, or grant execution permission. A `needs_discovery` status means required project facts are still unknown.

The repository root may be represented by `workspace.root: "."`. Use `null` only when the workspace root has not yet been established.

## TransitX discovery snapshot

The TransitX manifest records the verified GitHub repository identity and its empty state. Its stack, workspace root, and commands are deliberately unspecified. Update the manifest only after inspecting real project source and establishing evidence for each value.

The factory repository stores this manifest as onboarding metadata; it does not create files in the TransitX repository.
