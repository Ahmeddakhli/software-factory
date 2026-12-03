#!/usr/bin/env bash
set -euo pipefail

SUPERVISOR_SETPRIV=/opt/software-factory/supervisor/setpriv
SUPERVISOR_PKILL=/opt/software-factory/supervisor/pkill
SUPERVISOR_CHOWN=/opt/software-factory/supervisor/chown

# Container starts as a dedicated non-root supervisor with only the shared
# project group as supplementary membership.
[[ "$(id -u)" == "10001" ]]
[[ "$(id -g)" == "10001" ]]
id -G | tr ' ' '\n' | grep -qx '10002'
[[ "$(id -u nobody)" == "65534" ]]
[[ "$(getent group sfproject | cut -d: -f3)" == "10002" ]]

for tool in prlimit timeout php composer node npm git; do
  command -v "$tool" >/dev/null
done

# File capabilities are scoped to three private helper binaries and are not
# ambient/effective in the long-running supervisor process.
getcap "$SUPERVISOR_SETPRIV" | grep -q 'cap_setuid'
getcap "$SUPERVISOR_SETPRIV" | grep -q 'cap_setgid'
getcap "$SUPERVISOR_PKILL" | grep -q 'cap_kill=ep'
getcap "$SUPERVISOR_CHOWN" | grep -q 'cap_chown=ep'
grep -q '^CapEff:[[:space:]]*0\+$' /proc/self/status
! command -v sudo >/dev/null 2>&1

# Project identity must not traverse the helper directory or supervisor-only
# runtime directory. The helper performs its own privilege drop.
! "$SUPERVISOR_SETPRIV" --reuid=65534 --regid=10002 --clear-groups --no-new-privs -- /bin/bash -c '[[ ! -x /opt/software-factory/supervisor/setpriv ]]'
! "$SUPERVISOR_SETPRIV" --reuid=65534 --regid=10002 --clear-groups --no-new-privs -- /bin/bash -c '[[ ! -r /run/sf-private ]]'

# Verify the project process sees the expected identity, no-new-privileges,
# and zero effective/permitted capabilities.
"$SUPERVISOR_SETPRIV" --reuid=65534 --regid=10002 --clear-groups --no-new-privs -- /bin/bash -euo pipefail -c '
  [[ "$(id -u)" == "65534" ]]
  [[ "$(id -g)" == "10002" ]]
  grep -q "^NoNewPrivs:[[:space:]]*1$" /proc/self/status
  grep -q "^CapEff:[[:space:]]*0\+$" /proc/self/status
  grep -q "^CapPrm:[[:space:]]*0\+$" /proc/self/status
'

# Project writes must remain group-writable so the trusted supervisor can
# inspect and collect files without running as root or taking ownership.
"$SUPERVISOR_SETPRIV" --reuid=65534 --regid=10002 --clear-groups --no-new-privs -- /bin/bash -euo pipefail -c '
  umask 0007
  mkdir /workspace/.sf-permission-check
  [[ -r /workspace/.sf-permission-check ]]
  [[ -w /workspace/.sf-permission-check ]]
  printf project > /workspace/.sf-permission-check/result.txt
  [[ -r /workspace/.sf-permission-check/result.txt ]]
  [[ -w /workspace/.sf-permission-check/result.txt ]]
'
[[ "$(cat /workspace/.sf-permission-check/result.txt)" == "project" ]]
printf -- "-supervisor" >> /workspace/.sf-permission-check/result.txt
"$SUPERVISOR_SETPRIV" --reuid=65534 --regid=10002 --clear-groups --no-new-privs -- /bin/bash -euo pipefail -c '
  [[ "$(cat /workspace/.sf-permission-check/result.txt)" == "project-supervisor" ]]
'
rm -rf /workspace/.sf-permission-check

# Verify the trusted Factory helper modules import from the image.
python3 -I -c "import software_factory.workspace_extract, software_factory.workspace, software_factory.artifacts"
