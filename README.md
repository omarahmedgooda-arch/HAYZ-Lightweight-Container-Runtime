<p align="center"><img src="docs/banner.png" alt="HAYZ — Define Your Space" width="100%"></p>

# HAYZ · حَيِّز

**A lightweight Linux container runtime, built from scratch in C on top of the kernel's own tools.**

HAYZ (Arabic for *a space*) gives every program its own space and its own budget:

- **Namespaces** decide what a program can **see**: its own process list, hostname, filesystem, network and IPC.
- **cgroups v2** decide how much it can **use**: CPU time, memory, number of processes and CPU priority.

A container starts in about **4 ms** from a **2.1 MB** BusyBox filesystem. There is no Docker and no second operating system: about 200 lines of C ask the Linux kernel to build the walls, and the kernel enforces them.

---

## Features

| Area | What HAYZ does |
| --- | --- |
| Isolation | `clone()` with `CLONE_NEWPID`, `CLONE_NEWUTS`, `CLONE_NEWNS`, `CLONE_NEWNET`, `CLONE_NEWIPC` (+ `CLONE_NEWUSER` in rootless mode) |
| Root filesystem | Static BusyBox root, private read-only `/proc`, `pivot_root()` and the old root detached |
| Least privilege | Capability bounding set dropped, `PR_SET_NO_NEW_PRIVS` set |
| Resource limits | `cpu.max`, `memory.max`, `memory.swap.max = 0`, `pids.max = 128` |
| CPU priority | `low` / `normal` / `high` → `cpu.weight` 25 / 100 / 400 |
| Networking | `isolated` (loopback only) or `bridge` (veth pair, container `eth0` on `10.88.N.2/24`) |
| Rootless mode | Runs as a normal user through a user namespace and a delegated systemd scope |
| Management | CLI and web dashboard: create, run, stop, restart, delete, templates, attach, processes, files, isolation report, alerts, activity log |

## Architecture

```
Dashboard (React) ─┐
                   ├─► Manager (Python) ──► Runtime (C) ──► Linux kernel
hayz CLI ──────────┘    builds the rootfs     system calls     enforces the
                        writes cgroup files   build the walls  walls and budgets
```

| Layer | File | Job |
| --- | --- | --- |
| Dashboard | `ui/app.jsx`, `dashboard.py` | Loopback-only HTTP server with a random bearer token; live cards, comparison table, terminal, processes, files, isolation tab |
| Manager | `manager.py`, `hayz` | Container state, cgroup files, veth setup, isolation report; a `flock` lock keeps commands mutually exclusive |
| Runtime | `runtime.c` | The six start steps below; stays as PID 1 inside the container |

### How a container starts

1. `clone()` creates the child in new PID, UTS, mount, network and IPC namespaces.
2. `sethostname()` gives it its own name.
3. Loopback comes up; nothing else unless a veth cable is added.
4. A private `/proc` is mounted, then `pivot_root()` switches to the BusyBox root.
5. Dangerous capabilities are dropped and `no_new_privs` is set.
6. `fork()` + `exec()` start the shell. The runtime stays PID 1; the shell is PID 2.

## Quick start (Kali / Debian / Ubuntu)

Requirements: Linux with cgroups v2 and systemd, Python 3.9+, a C compiler, `iproute2`, `util-linux`.

```bash
git clone https://github.com/omarahmedgooda-arch/HAYZ-Lightweight-Container-Runtime.git
cd HAYZ-Lightweight-Container-Runtime
bash tools/hayz-start.sh
```

`hayz-start.sh` builds the runtime, fetches a static BusyBox, opens a delegated cgroup scope (asks for `sudo` once), starts two demo containers and opens the dashboard. In the shell it leaves open:

```bash
hayz attach cedar              # enter the container (Ctrl+] to leave)
hayz isolation cedar           # host vs container namespace IDs
bash tools/priority-demo.sh    # two busy loops on one core: ~94% vs ~6%
bash tests/smoke.sh && bash tests/phase2.sh
```

### CLI

```bash
hayz create NAME [--cpu PERCENT] [--ram MIB] [--priority low|normal|high]
                 [--network isolated|bridge] [--mode rootless|rootful]
                 [--template NAME] [--command PROGRAM ARGS...]
hayz run | stop | restart | delete | inspect | processes | attach | isolation NAME
hayz files NAME [PATH]
hayz list | activity | list-templates
hayz save-template NAME SOURCE
hayz dashboard [--port 8765]
```

### Manual setup

```bash
sudo apt install build-essential python3 iproute2 util-linux
make
mkdir -p .dependencies && (cd .dependencies && apt-get download busybox-static && dpkg-deb -x ./busybox-static_*.deb root)
export HAYZ_BUSYBOX=$(find "$PWD/.dependencies/root" -type f -name busybox -print -quit)

# rootful (needed for bridge networking)
sudo systemd-run --scope -p Delegate=yes env HAYZ_BUSYBOX="$HAYZ_BUSYBOX" bash tools/delegate.sh
# or rootless, as your normal user
systemd-run --user --scope -p Delegate=yes env HAYZ_BUSYBOX="$HAYZ_BUSYBOX" bash tools/delegate.sh
```

Run `python3 hayz ...` from the delegated shell (`tools/hayz-start.sh` defines `hayz` as a shortcut for you).

## Evidence

| Check | Result |
| --- | --- |
| Isolation | Inside `cedar`: hostname `cedar` (host `vm`), PID 1 = `hayz-runtime`, `ls /` → `bin dev etc proc tmp`, a file made in `cedar` is absent in `atlas` |
| Namespace IDs | `pid`, `uts`, `mnt`, `net`, `ipc` differ between host and container |
| CPU limit | 10% `cpu.max` on an endless loop → `throttled_usec > 0` |
| Memory limit | 32 MiB, no swap → `oom_kill = 1` inside the container, host unaffected |
| CPU priority | weights 400 : 25 on one core → expected 94.1% / 5.9%, measured 94.0% / 6.0% |
| Network + IPC | veth: host ↔ container HTTP and ping work; host shared memory: 1 segment, inside: 0 |

`tests/smoke.sh` and `tests/phase2.sh` reproduce these checks.

<p align="center">
  <img src="docs/screenshots/containers.png" alt="Containers view" width="49%">
  <img src="docs/screenshots/isolation.png" alt="Isolation tab" width="49%">
</p>

## OS concepts in practice

| Concept | Where in HAYZ |
| --- | --- |
| System calls | `clone`, `pivot_root`, `mount`, `sethostname` |
| Processes, PID 1, fork/exec, IPC | runtime as PID 1, IPC namespace |
| Resource allocation, privilege separation | cgroup limits, dropped capabilities |
| Mutual exclusion | `flock` in the manager |
| CPU scheduling and priority | `cpu.max`, `cpu.weight` |

## Development

```bash
npm ci && npm run build          # rebuild ui/app.js after editing ui/app.jsx
python3 tests/dashboard_protocol.py
```

HAYZ is a learning-focused runtime: run it in a lab VM with trusted workloads. It has no seccomp filter, image layers or registry.

## Team

| Name | Role |
| --- | --- |
| Omar Ahmed Gooda | Team leader · runtime, namespaces, networking |
| Sana Mohamed Serag Eldeen | cgroups v2 limits, CPU priority |
| Youssef Maher Afifi | Dashboard |

## License

[MIT](LICENSE)
