#!/usr/bin/env bash
# Phase 2 checks: IPC isolation, CPU priority (cpu.weight), namespace report and veth networking.
# Run it from the delegated shell, the same way as tests/smoke.sh.
set -euo pipefail
cd "$(dirname "$0")/.."
[[ -n "${HAYZ_CGROUP:-}" ]] || { echo "Start a delegated shell as described in README.md." >&2; exit 1; }
export HAYZ_HOME
HAYZ_HOME=$(mktemp -d)
hayz() { python3 hayz "$@"; }
host_ipc=""
cleanup() {
    for name in pine web; do
        hayz stop "$name" >/dev/null 2>&1 || true
        hayz delete "$name" >/dev/null 2>&1 || true
    done
    [[ -n $host_ipc ]] && ipcrm -m "$host_ipc" >/dev/null 2>&1 || true
    rm -rf -- "$HAYZ_HOME"
}
trap cleanup EXIT
mode=rootful
if (( EUID != 0 )); then mode=rootless; fi
field() { python3 -c 'import json,sys; print(json.load(sys.stdin)[sys.argv[1]])' "$1"; }
wait_for() {  # wait_for NAME TEXT: wait until TEXT appears in the console of NAME
    for _ in {1..60}; do
        if hayz console "$1" | tr -d '\r' | grep -Fq "$2"; then return 0; fi
        sleep .1
    done
    hayz console "$1" >&2; return 1
}

# 1. IPC namespace: a shared memory segment made on the host is invisible inside the container.
if command -v ipcmk >/dev/null; then
    host_ipc=$(ipcmk -M 4096 | grep -Eo '[0-9]+$')
fi
host_segments=$(( $(wc -l < /proc/sysvipc/shm) - 1 ))
hayz create pine --cpu 50 --ram 64 --mode "$mode" --priority high
hayz run pine
printf 'echo SHM=$(( $(wc -l < /proc/sysvipc/shm) - 1 ))\n' | hayz attach pine
wait_for pine "SHM="
inside=$(hayz console pine | tr -d '\r' | grep -Eo '^SHM=[0-9]+' | tail -1)
echo "IPC: host has $host_segments shared memory segment(s), container reports ${inside#SHM=}"
[[ $inside == SHM=0 ]]
(( host_segments >= 1 )) || echo "note: ipcmk not found, host had no segment to compare" >&2

# 2. CPU priority is written to cpu.weight.
group="$HAYZ_CGROUP/hayz-$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["id"])' "$HAYZ_HOME/containers/pine/config.json")"
[[ $(cat "$group/cpu.weight") == 400 ]]
[[ $(hayz inspect pine | field priority) == high ]]
echo "Priority: pine is high, cpu.weight = $(cat "$group/cpu.weight")"

# 3. The namespace report shows pid, uts, mnt, net and ipc as isolated.
hayz isolation pine | python3 -c '
import json, sys
report = json.load(sys.stdin)
isolated = {row["type"] for row in report["namespaces"] if row["isolated"]}
missing = {"pid", "uts", "mnt", "net", "ipc"} - isolated
assert not missing, missing
print("Namespaces isolated:", ", ".join(sorted(isolated)))'
hayz stop pine

# 4. veth networking (rootful only): container eth0 gets 10.88.N.2 and talks to the host at 10.88.N.1.
if [[ $mode == rootful ]] && command -v ip >/dev/null && command -v nsenter >/dev/null; then
    hayz create web --cpu 50 --ram 64 --network bridge
    hayz run web
    address=$(hayz inspect web | field address)
    gateway=${address%.2}.1
    printf 'ip -4 -o addr show eth0; echo hayz-web > /tmp/index.html; httpd -p 8080 -h /tmp; echo NET-READY\n' | hayz attach web
    wait_for web "NET-READY"
    hayz console web | tr -d '\r' | grep -F "inet $address/24"
    ping -c 1 -W 2 "$address" >/dev/null
    python3 -c 'import sys, urllib.request as u; assert u.build_opener(u.ProxyHandler({})).open(sys.argv[1], timeout=5).read().strip() == b"hayz-web"' \
        "http://$address:8080/"
    echo "Network: host $gateway <-> container $address (ping and HTTP passed)"
    hayz stop web
else
    echo "Network: bridge test skipped (needs root, ip and nsenter)"
fi
printf 'HAYZ %s phase 2 test passed\n' "$mode"
