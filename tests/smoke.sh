#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
[[ -n "${HAYZ_CGROUP:-}" ]] || { echo "Start a delegated shell as described in README.md." >&2; exit 1; }
export HAYZ_HOME
HAYZ_HOME=$(mktemp -d)
hayz() { python3 hayz "$@"; }
cleanup() {
    for name in cedar cedar-copy burner memory-test bad-command; do
        hayz stop "$name" >/dev/null 2>&1 || true
        hayz delete "$name" >/dev/null 2>&1 || true
    done
    rmdir "$HAYZ_HOME"/containers "$HAYZ_HOME"/templates 2>/dev/null || true
    rm -f -- "$HAYZ_HOME"/{lock,activity.jsonl,host-marker} "$HAYZ_HOME"/templates/quiet.json
    rmdir "$HAYZ_HOME"/templates "$HAYZ_HOME" 2>/dev/null || true
}
trap cleanup EXIT
mode=rootful
if (( EUID != 0 )); then mode=rootless; fi
touch "$HAYZ_HOME/host-marker"
hayz create cedar --cpu 25 --ram 64 --mode "$mode"
hayz save-template quiet cedar
hayz create cedar-copy --template quiet
hayz inspect cedar-copy | python3 -c 'import json,sys; x=json.load(sys.stdin); assert (x["cpu"],x["ram"]) == (25,64)'
hayz create bad-command --mode "$mode" --command /no-such-program
if hayz run bad-command; then exit 1; fi
hayz inspect bad-command | python3 -c 'import json,sys; assert not json.load(sys.stdin)["running"]'
hayz delete bad-command
hayz run cedar
printf 'echo HOST=$(hostname); echo INIT=$(cat /proc/1/comm); test ! -e "%s" && echo ISOLATED=yes; ip -o link show; echo data > /tmp/marker\n' \
    "$HAYZ_HOME/host-marker" | hayz attach cedar
for _ in {1..60}; do
    if [[ -f "$HAYZ_HOME/containers/cedar/rootfs/tmp/marker" ]]; then break; fi
    sleep .1
done
output=$(hayz console cedar | tr -d '\r')
grep -Fx 'HOST=cedar' <<< "$output"
grep -Fx 'INIT=hayz-runtime' <<< "$output"
grep -Fx 'ISOLATED=yes' <<< "$output"
grep -Eq '^1: lo:' <<< "$output"
[[ $(grep -Ec '^[0-9]+: ' <<< "$output") == 1 ]]
hayz processes cedar | python3 -c 'import json,sys; x=json.load(sys.stdin); assert any(p["pid"] == 1 for p in x)'
hayz files cedar /tmp | python3 -c 'import json,sys; assert any(f["name"] == "marker" for f in json.load(sys.stdin))'
ln -s / "$HAYZ_HOME/containers/cedar/rootfs/tmp/outside"
if hayz files cedar /tmp/outside; then exit 1; fi
if hayz files cedar /tmp/..; then exit 1; fi
hayz create burner --cpu 10 --ram 32 --mode "$mode" --command /bin/sh -c 'while :; do :; done'
hayz run burner
started=$(hayz inspect cedar | python3 -c 'import json,sys; print(json.load(sys.stdin)["started"])')
group="$HAYZ_CGROUP/hayz-$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["id"])' "$HAYZ_HOME/containers/burner/config.json")"
[[ $(cat "$group/cpu.max") == '10000 100000' ]]
[[ $(cat "$group/memory.max") == '33554432' ]]
[[ $(cat "$group/memory.swap.max") == 0 ]]
sleep 1
hayz inspect burner | python3 -c 'import json,sys; x=json.load(sys.stdin); assert x["running"] and x["memory"] > 0 and x["cpu_throttled_usec"] > 0'
hayz create memory-test --cpu 50 --ram 32 --mode "$mode" --command /bin/awk 'BEGIN { s="bound"; while (1) s=s s }'
hayz run memory-test
for _ in {1..80}; do
    if hayz inspect memory-test | python3 -c 'import json,sys; x=json.load(sys.stdin); sys.exit(not (x["oom_kills"] and not x["running"]))'; then
        break
    fi
    sleep .1
done
hayz inspect memory-test | python3 -c 'import json,sys; x=json.load(sys.stdin); assert x["oom_kills"] and not x["running"]'
hayz restart cedar
hayz inspect cedar | python3 -c 'import json,sys; x=json.load(sys.stdin); assert x["started"] > float(sys.argv[1])' "$started"
hayz stop cedar
hayz stop burner
hayz delete cedar
hayz delete cedar-copy
hayz delete burner
hayz delete memory-test
hayz list | python3 -c 'import json,sys; assert json.load(sys.stdin) == []'
hayz activity | python3 -c 'import json,sys; assert "restart" in {x["action"] for x in json.load(sys.stdin)}'
printf 'HAYZ %s smoke test passed\n' "$mode"
