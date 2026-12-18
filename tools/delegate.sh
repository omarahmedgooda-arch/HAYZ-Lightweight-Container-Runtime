#!/usr/bin/env bash
set -euo pipefail

relative=$(awk -F: '$1 == "0" && $2 == "" {print $3}' /proc/self/cgroup)
if [[ $relative != */hayz-*.scope ]]; then
    echo "Start this script in a dedicated hayz-*.scope with Delegate=yes. See README.md." >&2
    exit 1
fi
base="/sys/fs/cgroup$relative"
mkdir -p "$base/manager"
printf '%s\n' "$$" > "$base/manager/cgroup.procs"
printf '%s\n' '+cpu +memory +pids' > "$base/cgroup.subtree_control"
export HAYZ_CGROUP="$base"
printf 'HAYZ delegated cgroup: %s\n' "$HAYZ_CGROUP"
exec bash --noprofile --norc "$@"
