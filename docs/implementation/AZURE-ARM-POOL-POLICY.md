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
- ARM verification needs read access to the exact session-pool resource.
- Data-plane upload/execute/download/delete calls require the Azure ContainerApps Session Executor role scoped to that pool; the provisioning script assigns only this role to the signed-in user when it is not already inherited.
- No Azure resource provisioning or mutation is performed by this verifier.

## Integration boundary

Inject this verifier into AzureCodeInterpreterClient with a trusted Entra
token provider and the shared HTTP transport. The client continues to verify
the pool before every execution and file operation. This verifier does not
qualify the Azure platform isolation claims by itself; the G-A canary must
still test network denial, session cleanup, artifact limits, and the protected
Factory/verifier boundary before any project Worker is enabled.


## Local verification command

After installing Azure CLI and signing in with the subscription that owns the
pool, run:

    az login
    az account set --subscription <subscription-id>
    sf azure-session verify-pool --endpoint <pool-management-endpoint>

The command requests a short-lived token for the subscription in the endpoint,
calls ARM with GET only, and prints the verified policy fields. It does not
create or modify resources. The caller needs read access to the exact session
pool. Token values and Azure CLI stderr are never printed. If Azure CLI is not
installed or the user is not signed in, the command fails closed.

This command only verifies a pool that already exists. It does not provision
one, and successful pool verification alone does not enable Worker execution.
