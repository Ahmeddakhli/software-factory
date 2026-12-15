#!/usr/bin/env bash
# Read-only laptop resource preflight. No installs, downloads, writes, or network calls.
set -euo pipefail

echo "=== Local AI preflight (read-only) ==="
echo "Date: $(date -Is)"
echo "Host: $(hostname)"
echo
echo "--- OS ---"
. /etc/os-release 2>/dev/null && printf '%s\n' "${PRETTY_NAME:-unknown}" || true
echo
echo "--- CPU ---"
grep -m1 'model name' /proc/cpuinfo 2>/dev/null | cut -d: -f2- | sed 's/^ *//' || true
printf 'Logical CPUs: '; getconf _NPROCESSORS_ONLN 2>/dev/null || true
echo
echo "--- Memory ---"
awk '
/MemTotal:/ {total=$2}
/MemAvailable:/ {avail=$2}
/SwapTotal:/ {st=$2}
/SwapFree:/ {sf=$2}
END {
  printf "RAM total: %.2f GiB\n", total/1048576
  printf "RAM available: %.2f GiB\n", avail/1048576
  printf "Swap total: %.2f GiB\n", st/1048576
  printf "Swap used: %.2f GiB\n", (st-sf)/1048576
  if (avail < 5*1048576) print "GATE: STOP — less than 5 GiB RAM available"
  else print "GATE: RAM precheck passed (still inspect swap and system responsiveness)"
}' /proc/meminfo
echo
echo "--- Disk (home filesystem) ---"
df -h "$HOME"
echo
echo "--- GPU visibility ---"
if command -v lspci >/dev/null 2>&1; then
  lspci 2>/dev/null | grep -Ei 'VGA|3D|Display' || true
else
  echo "lspci not installed; no package will be installed by this script."
fi
echo
echo "--- Swap activity snapshot ---"
if [ -r /proc/vmstat ]; then
  grep -E '^(pswpin|pswpout) ' /proc/vmstat || true
fi
echo
echo
echo "--- Disk gate ---"
avail_kb=$(df -Pk "$HOME" | awk 'NR==2 {print $4}')
if [ -n "${avail_kb:-}" ]; then
  avail_gib=$(awk -v k="$avail_kb" 'BEGIN {printf "%.2f", k/1048576}')
  echo "Free disk: ${avail_gib} GiB"
  awk -v k="$avail_kb" 'BEGIN {if (k < 12*1048576) {print "GATE: STOP — less than 12 GiB free"; exit 1} else print "GATE: disk precheck passed"}' || true
fi
echo "This script is read-only. It does not install or launch a model."
