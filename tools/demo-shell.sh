# Sourced inside the delegated scope by tools/hayz-start.sh (runs as root).
export HAYZ_HOME=/root/.hayz-demo
rm -rf "$HAYZ_HOME"            # every start is a clean demo
mkdir -p -m 700 "$HAYZ_HOME"
hayz() { python3 "$HAYZ_DIR/hayz" "$@"; }
export -f hayz
hayz create cedar --cpu 25 --ram 64 --priority high --network bridge >/dev/null
hayz create atlas --cpu 50 --ram 128 --priority low >/dev/null
hayz run cedar >/dev/null && hayz run atlas >/dev/null
nohup python3 "$HAYZ_DIR/hayz" dashboard >>"$HAYZ_LOG" 2>&1 &
sleep 1
url=$(grep -o 'http://127\.0\.0\.1:[0-9]*/#[A-Za-z0-9_-]*' "$HAYZ_LOG" | tail -n1 || true)
cat <<BANNER

  cedar  running  25% CPU · 64 MiB · high priority · eth0 $(hayz inspect cedar 2>/dev/null | python3 -c 'import json,sys; print(json.load(sys.stdin).get("address") or "")' 2>/dev/null)
  atlas  running  50% CPU · 128 MiB · low priority · loopback only

  Dashboard: ${url:-see $HAYZ_LOG}

  Try:  hayz attach cedar        (inside: hostname, ps, ls /, ip addr; leave with Ctrl+])
        hayz isolation cedar     (namespace IDs, host vs container)
        bash tools/priority-demo.sh   (gold vs iron on one core, about 94% / 6%)
        bash tests/smoke.sh && bash tests/phase2.sh   (all tests)

  Close this window to stop everything.
BANNER
cd "$HAYZ_DIR"
export PS1='\[\e[1;92m\]hayz\[\e[0m\]:\w# '
exec bash --norc -i
