# Azure Code Interpreter G-A Canary

## Purpose

This is a fixed, non-project canary for an already-created Azure PythonLTS
Code Interpreter session pool. It validates the Factory-side ARM policy check,
one scoped execution, file upload/download, a small outbound-connectivity probe,
and verified session deletion.

## Cost gate

Microsoft bills each allocated Code Interpreter session in one-hour increments.
The CLI therefore requires the explicit flag
--acknowledge-one-session-hour before allocating a session. The canary uses
one session and never requests pre-warmed ready sessions. The actual regional
retail price must be checked in the Azure portal/Retail Prices API before use;
this documentation does not promise a fixed UAE North price.

## Run

After the pool is provisioned and the user has signed in with Azure CLI:

    az login
    az account set --subscription <subscription-id>
    sf azure-session verify-pool --endpoint <pool-management-endpoint>
    sf azure-session canary --endpoint <pool-management-endpoint> --acknowledge-one-session-hour

The canary performs no project checkout, source-code modification, Git action,
deployment, or model call. It uploads one constant text fixture, runs fixed
Python code, downloads one small JSON artifact, and verifies the session is
absent after deletion. The session identifier is never printed or returned.

## Evidence and limitations

A pass records:
- ARM confirmed EgressDisabled, PythonLTS, Dynamic, Succeeded, one maximum
  concurrent session, and no managed identity exposure.
- The fixed Python code ran and its stdout matched the downloaded artifact.
- The uploaded input file was read correctly.
- Azure returned 404/410 when the Factory checked the deleted session.

The canary tries TCP connections to three fixed public IP addresses. No
successful connection is supporting evidence only; it cannot prove every
possible network path is blocked. ARM's EgressDisabled setting remains the
authoritative pool configuration check.

This canary does not prove that arbitrary Factory Worker code is safe, does
not validate a complete hostile-code threat model, and does not enable
RuntimeSupervisor integration. G-A/G-B qualification and a separate review
are still required before project code or untrusted pull requests can run.
