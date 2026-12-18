#!/usr/bin/env bash
# Quick start for the discussion: one double-click (the "Start HAYZ" icon) or
#   bash tools/hayz-start.sh
# Builds what is missing, opens a delegated HAYZ shell (asks for sudo once),
# starts cedar + atlas and the dashboard, and opens the dashboard in Firefox.
set -euo pipefail
cd "$(dirname "$0")/.."
need=()
for tool in cc python3 ip nsenter ipcmk; do command -v "$tool" >/dev/null || need+=("$tool"); done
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
if [[ ! -x hayz-runtime || runtime.c -nt hayz-runtime ]]; then
    if [[ -f Makefile ]]; then make; else cc -O2 -Wall -Wextra -Werror -std=c11 -o hayz-runtime runtime.c; fi
fi
# Not in /tmp: root may not write a user-owned file there (fs.protected_regular).
mkdir -p "$HOME/.cache/hayz"
log="$HOME/.cache/hayz/dashboard-$(date +%s).log"
: > "$log"
# Open the dashboard as this user as soon as the server prints its address.
(
    for _ in $(seq 90); do
        url=$(grep -o 'http://127\.0\.0\.1:[0-9]*/#[A-Za-z0-9_-]*' "$log" 2>/dev/null | tail -n1 || true)
        if [[ -n $url ]]; then (xdg-open "$url" >/dev/null 2>&1 || firefox "$url" >/dev/null 2>&1) & break; fi
        sleep 1
    done
) &
clear
printf '\e[1;92m  HAYZ  -  Define Your Space\e[0m\n\n'
echo "Asking sudo once to open a delegated cgroup scope..."
sudo systemctl stop 'hayz-[0-9]*.scope' 2>/dev/null || true   # an older demo still running
sudo systemd-run --quiet --scope --unit="hayz-$(date +%s)" -p Delegate=yes \
    env HAYZ_BUSYBOX="$busybox" HAYZ_LOG="$log" HAYZ_DIR="$PWD" \
    bash tools/delegate.sh -c 'source tools/demo-shell.sh'
