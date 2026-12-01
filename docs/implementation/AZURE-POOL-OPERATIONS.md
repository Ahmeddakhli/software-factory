# Azure Pool Operations

## Provisioning

The repository includes a guarded script for the built-in PythonLTS code
interpreter pool:

    bash scripts/azure/provision_code_interpreter_pool.sh

This is a dry run and makes no Azure changes. To create the pool:

    az login
    az account set --subscription <subscription-id>
    bash scripts/azure/provision_code_interpreter_pool.sh --apply

To provision and run the one-shot canary in the same operation (billable):

    bash scripts/azure/provision_code_interpreter_pool.sh --apply --run-canary --acknowledge-one-session-hour

Defaults:
- Region: UAE North (also restricts choices to the approved subscription region allowlist)
- Pool type: PythonLTS
- Maximum concurrent sessions: 1
- No pre-warmed session instances requested (built-in Code Interpreter pool)
- Network egress: Disabled
- Managed identity: none assigned
- Lifecycle: Timed, 300-second cooldown

The script refuses to overwrite an existing pool, assigns the signed-in user
only the Azure ContainerApps Session Executor role scoped to this pool (unless
that role is already inherited), checks the ARM policy after creation, and
deletes the role assignment and pool it created if verification fails. Role
assignment requires permission to create role assignments at the pool scope.
By default, the script does not allocate a session. With both --run-canary and
--acknowledge-one-session-hour, it runs the fixed one-shot canary after ARM
verification. If the canary fails, the script deletes the pool and any role
assignment it created. An empty resource group can remain after a failed run;
it does not contain the pool if rollback succeeded.

## Billable canary

Microsoft bills Code Interpreter sessions by allocated duration in one-hour
increments. Do not run the canary until you have checked the regional price and
have credit or budget coverage. The canary requires an explicit flag:

    sf azure-session canary --endpoint <pool-management-endpoint> --acknowledge-one-session-hour

The canary performs one short fixed test, uploads/downloads a tiny fixture,
probes a few fixed public TCP endpoints, deletes the session, and verifies that
the session is no longer visible. The network probe is supplemental evidence,
not a proof of every possible egress path.

## Cleanup

Delete only the pool created for this pilot when it is no longer needed:

    az containerapp sessionpool delete --name sfpythonpool --resource-group rg-software-factory --yes

If the resource group was created solely for this pilot and is empty after pool
deletion, it can also be removed:

    az group delete --name rg-software-factory-sandbox --yes --no-wait

Never delete a resource group if it contains resources belonging to another
project or workload.
