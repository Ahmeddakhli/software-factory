# Azure ARM Pool Policy Verifier

## Purpose

The Azure Code Interpreter client requires a trusted pool policy verifier. This
module implements a read-only Azure Resource Manager (ARM) verifier; it does
not create, update, or delete Azure resources.

## Checks performed on every verification

- Fetches the exact session pool resource by subscription, resource group, and
  pool name derived from the configured *.dynamicsessions.io endpoint.
- Requires the returned ARM resource ID and management endpoint to match the
  configured endpoint exactly.
- Requires provisioningState=Succeeded and poolManagementType=Dynamic.
- Requires containerType=PythonLTS.
- Requires sessionNetworkConfiguration.status=EgressDisabled.
- Requires scaleConfiguration.maxConcurrentSessions=1.
- Rejects system-assigned and user-assigned managed identities and any
  non-empty managedIdentitySettings.

The verifier requests the pool using the Azure Container Apps Session Pools
GET API version 2026-01-01, as documented in the current Microsoft REST API reference. A failed request, missing field, malformed
response, endpoint mismatch, or policy mismatch fails closed.

## Credentials and network

- The Factory-side token provider must request the ARM audience
  https://management.azure.com/.
- The token is sent only in the Factory's ARM request and is never returned to
  or passed into the execution session.
- Use a read-only Azure RBAC role scoped to the single session-pool resource.
- No Azure resource provisioning or mutation is performed by this verifier.

## Integration boundary

Inject this verifier into AzureCodeInterpreterClient with a trusted Entra
token provider and the shared HTTP transport. The client continues to verify
the pool before every execution and file operation. This verifier does not
qualify the Azure platform isolation claims by itself; the G-A canary must
still test network denial, session cleanup, artifact limits, and the protected
Factory/verifier boundary before any project Worker is enabled.
