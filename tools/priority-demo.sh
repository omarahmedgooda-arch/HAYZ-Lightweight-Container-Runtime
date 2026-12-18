#!/usr/bin/env bash
# CPU priority demo (priority scheduling, like nice for a whole container):
# two containers run a busy loop pinned to the SAME CPU core, so they compete.
# "gold" has high priority (cpu.weight 400), "iron" has low priority (cpu.weight 25).
# The kernel shares the core in proportion to the weights: about 94% vs 6%.
# Run it from the delegated shell, like tests/smoke.sh.
set -euo pipefail
cd "$(dirname "$0")/.."
[[ -n "${HAYZ_CGROUP:-}" ]] || { echo "Start a delegated shell as described in README.md." >&2; exit 1; }
hayz() { python3 hayz "$@"; }
seconds=${1:-5}
loop=(--command /bin/taskset -c 0 /bin/sh -c 'while :; do :; done')
for name in gold iron; do
    hayz stop "$name" >/dev/null 2>&1 || true
    hayz delete "$name" >/dev/null 2>&1 || true
done
hayz create gold --cpu 100 --ram 32 --priority high "${loop[@]}"
hayz create iron --cpu 100 --ram 32 --priority low "${loop[@]}"
hayz run gold
hayz run iron
usage() { hayz inspect "$1" | python3 -c 'import json,sys; print(json.load(sys.stdin)["cpu_usec"])'; }
g0=$(usage gold); i0=$(usage iron)
sleep "$seconds"
g1=$(usage gold); i1=$(usage iron)
python3 - "$g0" "$g1" "$i0" "$i1" <<'EOF'
import sys
g0, g1, i0, i1 = map(int, sys.argv[1:])
gold, iron = g1 - g0, i1 - i0
total = gold + iron or 1
print(f"gold (high, cpu.weight 400): {gold / 1e6:5.2f} s of CPU  = {100 * gold / total:5.1f}% of the shared core")
print(f"iron (low,  cpu.weight 25):  {iron / 1e6:5.2f} s of CPU  = {100 * iron / total:5.1f}% of the shared core")
print("Expected share from the weights: 400 / 425 = 94.1% and 25 / 425 = 5.9%")
EOF
echo "Leave them running to watch the dashboard, or stop them with: python3 hayz stop gold; python3 hayz stop iron"
