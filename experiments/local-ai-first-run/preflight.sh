#!/usr/bin/env bash
# Read-only resource preflight. No installs, downloads, writes, or network calls.
set -euo pipefail

MIN_RAM_KB=$((5 * 1024 * 1024))
MIN_DISK_KB=$((12 * 1024 * 1024))
SWAP_SAMPLE_SECONDS=2

echo "=== Local AI preflight (read-only) ==="
echo "Date: $(date -Is)"
echo "Host: $(hostname)"
echo
echo "--- OS ---"
. /etc/os-release 2>/dev/null && printf '%s\n' "${PRETTY_NAME:-unknown}" || true
echo
echo "--- CPU ---"
grep -m1 'model name' /proc/cpuinfo 2>/dev/null | cut -d: -f2- | sed 's/^ *//' || true
CPU_COUNT=$(getconf _NPROCESSORS_ONLN 2>/dev/null || echo 1)
printf 'Logical CPUs: %s\n' "$CPU_COUNT"
echo
echo "--- Memory ---"
read -r RAM_TOTAL_KB RAM_AVAIL_KB SWAP_TOTAL_KB SWAP_FREE_KB < <(
  awk '/MemTotal:/ {t=$2} /MemAvailable:/ {a=$2} /SwapTotal:/ {st=$2} /SwapFree:/ {sf=$2}
       END {printf "%d %d %d %d\n",t,a,st,sf}' /proc/meminfo
)
printf 'RAM total: %.2f GiB\n' "$(awk -v n="$RAM_TOTAL_KB" 'BEGIN{print n/1048576}')"
printf 'RAM available: %.2f GiB\n' "$(awk -v n="$RAM_AVAIL_KB" 'BEGIN{print n/1048576}')"
printf 'Swap total: %.2f GiB\n' "$(awk -v n="$SWAP_TOTAL_KB" 'BEGIN{print n/1048576}')"
printf 'Swap used: %.2f GiB\n' "$(awk -v t="$SWAP_TOTAL_KB" -v f="$SWAP_FREE_KB" 'BEGIN{print (t-f)/1048576}')"
RAM_OK=1
if (( RAM_AVAIL_KB < MIN_RAM_KB )); then
  echo "GATE: STOP — less than 5 GiB RAM available"
  RAM_OK=0
else
  echo "GATE: RAM precheck passed"
fi
echo
echo "--- Disk (home filesystem) ---"
df -h "$HOME"
DISK_AVAIL_KB=$(df -Pk "$HOME" | awk 'NR==2 {print $4}')
DISK_OK=1
if [[ -z "$DISK_AVAIL_KB" ]] || (( DISK_AVAIL_KB < MIN_DISK_KB )); then
  echo "GATE: STOP — less than 12 GiB free on the home filesystem (or unable to measure)"
  DISK_OK=0
else
  printf 'Free disk: %.2f GiB\n' "$(awk -v n="$DISK_AVAIL_KB" 'BEGIN{print n/1048576}')"
  echo "GATE: disk precheck passed"
fi
echo
echo "--- GPU visibility (informational only) ---"
if command -v lspci >/dev/null 2>&1; then
  lspci 2>/dev/null | grep -Ei 'VGA|3D|Display' || echo "No GPU device reported by lspci"
else
  echo "lspci not installed; no package will be installed by this script."
fi
echo
echo "--- Swap activity sample ---"
read -r SWAP_IN_BEFORE SWAP_OUT_BEFORE < <(awk '/^pswpin /{i=$2} /^pswpout /{o=$2} END{print i+0,o+0}' /proc/vmstat)
sleep "$SWAP_SAMPLE_SECONDS"
read -r SWAP_IN_AFTER SWAP_OUT_AFTER < <(awk '/^pswpin /{i=$2} /^pswpout /{o=$2} END{print i+0,o+0}' /proc/vmstat)
SWAP_IN_DELTA=$((SWAP_IN_AFTER-SWAP_IN_BEFORE))
SWAP_OUT_DELTA=$((SWAP_OUT_AFTER-SWAP_OUT_BEFORE))
printf 'Swap pages read in during %ss: %s\n' "$SWAP_SAMPLE_SECONDS" "$SWAP_IN_DELTA"
printf 'Swap pages written out during %ss: %s\n' "$SWAP_SAMPLE_SECONDS" "$SWAP_OUT_DELTA"
SWAP_OK=1
if (( SWAP_IN_DELTA > 0 || SWAP_OUT_DELTA > 0 )); then
  echo "GATE: CAUTION — swap activity detected; close apps and repeat preflight before downloading"
  SWAP_OK=0
else
  echo "GATE: no swap activity observed in this short sample (not a guarantee)"
fi
echo
echo "--- Load average ---"
read -r LOAD1 LOAD5 LOAD15 _ < /proc/loadavg
printf '1/5/15 min: %s %s %s (logical CPUs: %s)\n' "$LOAD1" "$LOAD5" "$LOAD15" "$CPU_COUNT"
echo
if (( RAM_OK == 1 && DISK_OK == 1 && SWAP_OK == 1 )); then
  echo "OVERALL: PRECHECK PASSED — still confirm the desktop is responsive before installing."
else
  echo "OVERALL: STOP — do not install or download a model yet."
  exit 2
fi
echo "This script is read-only. It does not install or launch a model."
