#!/usr/bin/env bash
set -Eeuo pipefail

APPLY=0
SUBSCRIPTION=""
LOCATION="uaenorth"
RESOURCE_GROUP="rg-software-factory-sandbox"
POOL_NAME="sfpythonpool"
POOL_CREATED=0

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
The script does not allocate a session. The separate canary command allocates
one session and requires explicit acknowledgement of one session-hour billing.
EOF
  exit 0
fi

rollback() {
  status=$?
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

az containerapp sessionpool create \
  --name "$POOL_NAME" \
  --resource-group "$RESOURCE_GROUP" \
  --location "$LOCATION" \
  --container-type PythonLTS \
  --max-sessions 1 \
  --ready-sessions 0 \
  --cooldown-period 300 \
  --lifecycle-type Timed \
  --network-status EgressDisabled \
  --output none \
  --only-show-errors
POOL_CREATED=1

POOL_ENDPOINT="$(az containerapp sessionpool show \
  --name "$POOL_NAME" --resource-group "$RESOURCE_GROUP" \
  --query properties.poolManagementEndpoint --output tsv --only-show-errors)"
[[ -n "$POOL_ENDPOINT" ]] || { echo "Azure did not return a pool management endpoint" >&2; exit 4; }

sf azure-session verify-pool --endpoint "$POOL_ENDPOINT"
POOL_CREATED=0
trap - EXIT

cat <<EOF
Pool created and ARM policy verified.

Endpoint: $POOL_ENDPOINT

Next step (billable): sf azure-session canary --endpoint "$POOL_ENDPOINT" --acknowledge-one-session-hour
EOF
