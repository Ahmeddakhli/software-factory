# Azure Code Interpreter Dynamic Sessions adapter

## Current state

The Factory contains:
- A dependency-free Azure Dynamic Sessions HTTP client.
- A read-only Azure Resource Manager pool-policy verifier.
- An Azure CLI Entra token provider restricted to the ARM and Dynamic Sessions audiences.
- A fixed-code G-A canary with file round-trip, bounded public TCP probes, and verified session cleanup.
- A dry-run-first PythonLTS pool provisioner with egress disabled, one concurrent session, no managed identity, scoped Session Executor role, and rollback.

The adapter is **not connected to RuntimeSupervisor**. Worker execution remains disabled. No Azure resources have been provisioned by the Factory.

## Pool policy

Before any session operation, the client requires a trusted ARM verifier to confirm:
- The exact configured pool resource ID and management endpoint match.
- provisioningState=Succeeded and poolManagementType=Dynamic.
- containerType=PythonLTS.
- sessionNetworkConfiguration.status=EgressDisabled.
- scaleConfiguration.maxConcurrentSessions=1.
- No system-assigned or user-assigned managed identity is assigned, and managedIdentitySettings is empty.

See [Azure ARM Pool Policy](AZURE-ARM-POOL-POLICY.md) for API version, Entra audience, role boundaries, and verification behavior.

## API behavior

- Uses Microsoft Entra audience https://dynamicsessions.io for session operations.
- Uses Azure ARM audience https://management.azure.com/ for pool verification.
- Uses API version 2025-10-02-preview for execution and file operations.
- Uses API version 2025-02-02-preview for session metadata and deletion.
- Sends the current execution REST schema with codeInputType=Inline, executionType=Synchronous, and timeoutInSeconds.
- Enforces a maximum 220-second execution, 512 KiB inline code, 128 MiB per-file and combined artifact limits, 1 MiB JSON responses, and bounded HTTP response reads.
- Generates a random UUID-hex session identifier and never returns it from execute_scoped.
- Keeps Entra tokens in the Factory-side TokenProvider; tokens are not passed into session code.
- Deletes scoped sessions and verifies Azure reports 404/410 before reporting cleanup success.
- Does not clone Git, install packages, access project repositories, or call a model automatically.

## CLI

    sf azure-session status
    sf azure-session verify-pool --endpoint <pool-management-endpoint>
    sf azure-session canary --endpoint <pool-management-endpoint> --acknowledge-one-session-hour

The verification command is ARM GET-only and requires an existing pool and read access. The canary allocates one session and therefore requires the explicit billing acknowledgement.

## Provisioning

The guarded provisioner is dry-run by default:

    bash scripts/azure/provision_code_interpreter_pool.sh

To create the pool after Azure CLI login:

    az login
    az account set --subscription <subscription-id>
    bash scripts/azure/provision_code_interpreter_pool.sh --apply

It restricts locations to the approved region allowlist, refuses to overwrite an existing pool, assigns only Azure ContainerApps Session Executor to the signed-in user at the pool scope if not already inherited, verifies the resulting ARM policy, and rolls back the pool and any role assignment it created if verification fails. See [Azure Pool Operations](AZURE-POOL-OPERATIONS.md).

## Cost

Microsoft bills built-in Code Interpreter sessions from allocation until deallocation in one-hour increments. The pool provisioner does not allocate a session. The canary allocates one session; check the current regional price and subscription credit before running it. No fixed UAE North price is asserted here.

## Evidence limits

The canary verifies the configured ARM policy, one real code execution, file transfer, a narrow set of outbound TCP probes, and post-delete 404/410. The network probes are supporting evidence only and cannot prove every possible egress path.

The canary does not establish a complete hostile-code threat model, does not independently prove every Azure platform isolation property, does not create a trusted signed attestation, and does not enable RuntimeSupervisor. G-A/G-B qualification remains open until the remaining isolation and integrity evidence and a trusted attestation path are completed.
