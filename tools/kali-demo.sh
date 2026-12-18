#!/usr/bin/env bash
# One command for the discussion on Kali / Debian / Ubuntu:
#   bash tools/kali-demo.sh
# 1. installs what is missing, 2. gets a static BusyBox, 3. builds the C runtime,
# 4. runs all tests, 5. creates the demo containers and opens the dashboard.
set -euo pipefail
cd "$(dirname "$0")/.."
need=()
for tool in cc make python3 ip nsenter ipcmk; do command -v "$tool" >/dev/null || need+=("$tool"); done
if (( ${#need[@]} )); then
    echo "Installing missing tools: ${need[*]}"
    sudo apt-get update -qq
    sudo apt-get install -y build-essential python3 iproute2 util-linux
fi
busybox=$(find "$PWD/.dependencies/root" -type f -name busybox -print -quit 2>/dev/null || true)
if [[ -z $busybox ]]; then
    mkdir -p .dependencies
    (cd .dependencies && apt-get download busybox-static && dpkg-deb -x ./busybox-static_*.deb root)
    busybox=$(find "$PWD/.dependencies/root" -type f -name busybox -print -quit)
fi
test -n "$busybox"
if [[ -f Makefile ]]; then make; else cc -O2 -Wall -Wextra -Werror -std=c11 -o hayz-runtime runtime.c; fi
echo "Starting a delegated cgroup scope (asks for sudo)..."
sudo systemd-run --scope --unit="hayz-demo-$(date +%s)" -p Delegate=yes \
    env HAYZ_BUSYBOX="$busybox" bash tools/delegate.sh -c '
        set -e
        bash tests/smoke.sh
        bash tests/phase2.sh
        export HAYZ_HOME=$(mktemp -d)
        python3 hayz create cedar --cpu 25 --ram 64 --priority high --network bridge
        python3 hayz create atlas --cpu 50 --ram 128 --priority low
        python3 hayz run cedar
        python3 hayz run atlas
        echo
        echo "Demo ready: cedar (high priority, eth0 10.88.x.2) and atlas (low priority, loopback only)."
        echo "Open the URL below in Firefox. Keep this terminal open."
        python3 hayz dashboard'
