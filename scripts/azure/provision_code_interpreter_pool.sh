#!/usr/bin/env bash
set -Eeuo pipefail

APPLY=0
SUBSCRIPTION=""
LOCATION="uaenorth"
RESOURCE_GROUP="rg-software-factory-sandbox"
POOL_NAME="sfpythonpool"
RUN_CANARY=0
ACKNOWLEDGE_SESSION_HOUR=0
POOL_CREATED=0
ROLE_ASSIGNMENT_CREATED=0
ROLE_ASSIGNMENT_ID=""

usage() {
  cat <<'EOF'
Provision the one-session Azure PythonLTS Code Interpreter pool.

Dry-run is the default. Mutations require --apply.
Options:
  --apply                  Create the resource group (if absent) and session pool
  --subscription ID        Azure subscription UUID (defaults to current az account)
  --location REGION        Allowed: uaenorth, francecentral, germanywestcentral,
                           austriaeast, denmarkeast (default: uaenorth)
  --resource-group NAME    Resource group (default: rg-software-factory-sandbox)
  --pool-name NAME         Session pool (default: sfpythonpool)
  --run-canary             Run the fixed integration canary after provisioning
  --acknowledge-one-session-hour  Acknowledge the canary billing increment
  -h, --help               Show this help
EOF
}

while (($#)); do
  case "$1" in
    --apply) APPLY=1; shift ;;
    --subscription) SUBSCRIPTION="${2:?missing subscription UUID}"; shift 2 ;;
    --location) LOCATION="${2:?missing region}"; shift 2 ;;
    --resource-group) RESOURCE_GROUP="${2:?missing resource group}"; shift 2 ;;
    --pool-name) POOL_NAME="${2:?missing pool name}"; shift 2 ;;
    --run-canary) RUN_CANARY=1; shift ;;
    --acknowledge-one-session-hour) ACKNOWLEDGE_SESSION_HOUR=1; shift ;;
    -h|--help) usage; exit 0 ;;
    *) echo "Unknown argument: $1" >&2; usage >&2; exit 2 ;;
  esac
done

case "$LOCATION" in
  uaenorth|francecentral|germanywestcentral|austriaeast|denmarkeast) ;;
  *) echo "Region is not in the approved Software Factory allowlist: $LOCATION" >&2; exit 2 ;;
esac

[[ "$RESOURCE_GROUP" =~ ^[A-Za-z0-9_.()-]{1,90}$ ]] || {
  echo "Invalid resource group name" >&2; exit 2;
}
[[ "$POOL_NAME" =~ ^[a-z][a-z0-9]{2,62}$ ]] || {
  echo "Invalid session pool name" >&2; exit 2;
}

if [[ "$RUN_CANARY" == "1" && "$ACKNOWLEDGE_SESSION_HOUR" != "1" ]]; then
  echo "--run-canary requires --acknowledge-one-session-hour" >&2; exit 2
fi
if [[ "$ACKNOWLEDGE_SESSION_HOUR" == "1" && "$RUN_CANARY" != "1" ]]; then
  echo "--acknowledge-one-session-hour is valid only with --run-canary" >&2; exit 2
fi

command -v az >/dev/null 2>&1 || { echo "Azure CLI (az) is required" >&2; exit 2; }
command -v sf >/dev/null 2>&1 || { echo "Install Software Factory CLI (sf) before provisioning" >&2; exit 2; }

if [[ -n "$SUBSCRIPTION" ]]; then
  az account set --subscription "$SUBSCRIPTION" --only-show-errors
fi
ACTIVE_SUBSCRIPTION="$(az account show --query id --output tsv --only-show-errors)"
[[ -n "$ACTIVE_SUBSCRIPTION" ]] || { echo "No active Azure subscription; run az login" >&2; exit 2; }

if [[ "$APPLY" != "1" ]]; then
  cat <<EOF
DRY RUN — no Azure resources changed.

Subscription: $ACTIVE_SUBSCRIPTION
Region:       $LOCATION
Resource RG:  $RESOURCE_GROUP
Pool:         $POOL_NAME
Pool type:    PythonLTS
Max sessions: 1
Ready pool:   0
Egress:       Disabled
Identity:     None assigned
Cooldown:     300 seconds

To create this pool, rerun with --apply.
The script does not allocate a session unless --run-canary and
--acknowledge-one-session-hour are both supplied.
EOF
  exit 0
fi

rollback() {
  status=$?
  if [[ "$status" -ne 0 && "$ROLE_ASSIGNMENT_CREATED" == "1" && -n "$ROLE_ASSIGNMENT_ID" ]]; then
    az role assignment delete --ids "$ROLE_ASSIGNMENT_ID" --only-show-errors >/dev/null 2>&1 || true
  fi
  if [[ "$status" -ne 0 && "$POOL_CREATED" == "1" ]]; then
    echo "Provisioning/verification failed; deleting the pool created by this run." >&2
    az containerapp sessionpool delete \
      --name "$POOL_NAME" --resource-group "$RESOURCE_GROUP" --yes \
      --only-show-errors >/dev/null 2>&1 || true
  fi
}
trap rollback EXIT

az extension add --name containerapp --upgrade --allow-preview true -y --only-show-errors
az provider register --namespace Microsoft.App --wait --only-show-errors

if [[ "$(az group exists --name "$RESOURCE_GROUP" --output tsv)" != "true" ]]; then
  az group create --name "$RESOURCE_GROUP" --location "$LOCATION" --output none --only-show-errors
fi

if az containerapp sessionpool show \
  --name "$POOL_NAME" --resource-group "$RESOURCE_GROUP" \
  --output none --only-show-errors >/dev/null 2>&1; then
  echo "Pool already exists; refusing to overwrite it: $RESOURCE_GROUP/$POOL_NAME" >&2
  exit 3
fi

POOL_CREATED=1
az containerapp sessionpool create \
  --name "$POOL_NAME" \
  --resource-group "$RESOURCE_GROUP" \
  --location "$LOCATION" \
  --container-type PythonLTS \
  --max-sessions 1 \
  --cooldown-period 300 \
  --network-status EgressDisabled \
  --output none \
  --only-show-errors
POOL_RESOURCE_ID="/subscriptions/$ACTIVE_SUBSCRIPTION/resourceGroups/$RESOURCE_GROUP/providers/Microsoft.App/sessionPools/$POOL_NAME"
USER_OBJECT_ID="$(az ad signed-in-user show --query id --output tsv --only-show-errors)"
[[ -n "$USER_OBJECT_ID" ]] || { echo "Could not determine the signed-in Entra user object ID" >&2; exit 5; }
EXISTING_EXECUTOR_ROLE="$(az role assignment list --scope "$POOL_RESOURCE_ID" --assignee-object-id "$USER_OBJECT_ID" --include-inherited --query "[?roleDefinitionName=='Azure ContainerApps Session Executor'].id | [0]" --output tsv --only-show-errors)"
if [[ -z "$EXISTING_EXECUTOR_ROLE" ]]; then
  ROLE_ASSIGNMENT_ID="$(az role assignment create \
    --role "Azure ContainerApps Session Executor" \
    --assignee-object-id "$USER_OBJECT_ID" \
    --assignee-principal-type User \
    --scope "$POOL_RESOURCE_ID" \
    --query id --output tsv --only-show-errors)"
  [[ -n "$ROLE_ASSIGNMENT_ID" ]] || { echo "Failed to assign the session executor role" >&2; exit 6; }
  ROLE_ASSIGNMENT_CREATED=1
fi
sleep 10

POOL_ENDPOINT="$(az containerapp sessionpool show \
  --name "$POOL_NAME" --resource-group "$RESOURCE_GROUP" \
  --query properties.poolManagementEndpoint --output tsv --only-show-errors)"
[[ -n "$POOL_ENDPOINT" ]] || { echo "Azure did not return a pool management endpoint" >&2; exit 4; }

sf azure-session verify-pool --endpoint "$POOL_ENDPOINT"
if [[ "$RUN_CANARY" == "1" ]]; then
  sf azure-session canary --endpoint "$POOL_ENDPOINT" --acknowledge-one-session-hour
fi
POOL_CREATED=0
trap - EXIT

if [[ "$RUN_CANARY" == "1" ]]; then
  cat <<EOF
Pool created, ARM policy verified, and fixed Azure canary passed.

Endpoint: $POOL_ENDPOINT
Session deletion: verified
EOF
else
  cat <<EOF
Pool created and ARM policy verified.

Endpoint: $POOL_ENDPOINT
Next step (billable): sf azure-session canary --endpoint "$POOL_ENDPOINT" --acknowledge-one-session-hour
EOF
fi
