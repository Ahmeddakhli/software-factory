# Azure Code Interpreter Dynamic Sessions client (T-018 candidate)

The Factory now contains a dependency-free HTTP client for Azure Container Apps Code Interpreter sessions. It is a transport client only and is not wired into RuntimeSupervisor.

## Required trusted pool policy verifier

Before execution, upload, download, or file listing, the client calls an injected PoolPolicyVerifier. It must confirm all of:
- sessionNetworkConfiguration.status is EgressDisabled
- no managed identity is available inside the session
- maxConcurrentSessions is exactly 1
- container type is PythonLTS

No concrete Azure Resource Manager verifier is included yet. A test fake is not suitable for production. Until a trusted verifier and real pool exist, the client must not be used to run Worker code.

## API behavior

- Uses the Microsoft Entra audience https://dynamicsessions.io.
- Uses API version 2025-10-02-preview for execution and file operations.
- Uses API version 2025-02-02-preview for session metadata and deletion.
- Enforces the 220-second per-execution maximum.
- Enforces the documented 128 MiB file upload ceiling and a 512 KiB inline-code limit.
- Generates a random UUID-hex session identifier; it never returns the identifier from execute_scoped.
- Keeps the Entra token in the Factory-side TokenProvider; it is never passed into session code.
- execute_scoped always attempts to delete its session after execution and artifact retrieval.
- Does not clone Git, install packages, access project files, or call a model automatically.

## CLI

    sf azure-session status

The status command currently reports that no session pool is provisioned and RuntimeSupervisor integration is disabled.

## Cost

Microsoft's pricing page meters built-in Dynamic Sessions per session-hour but does not expose a fixed price in its static pricing table. A recent third-party extraction of the Azure Retail Prices API reported approximately USD 0.03 per session-hour in East US as of 2026-11-30. This is not a UAE North quote. Confirm the exact region price and any environment/logging costs before provisioning.

## Official references

- Code Interpreter sessions and REST API: https://learn.microsoft.com/en-us/azure/container-apps/sessions-code-interpreter
- Dynamic Sessions security and network behavior: https://learn.microsoft.com/en-us/azure/container-apps/sessions-usage
- Azure Container Apps pricing: https://azure.microsoft.com/en-us/pricing/details/container-apps/
- East US price extraction (secondary source): https://www.devzero.io/blog/azure-container-apps-pricing
