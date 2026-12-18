"""Persistent container management for the native HAYZ launcher."""

import argparse
import contextlib
import errno
import json
import os
from pathlib import Path
import re
import selectors
import shutil
import stat
import struct
import subprocess
import sys
import tempfile
import time
import uuid

BASE = Path(__file__).resolve().parent
NAME = re.compile(r"[a-z][a-z0-9-]{0,39}\Z")
LOG_SIZE = 65536
# cpu.weight values for the CPU priority levels (Linux default weight is 100).
# Under CPU contention the kernel shares CPU time in proportion to these weights.
PRIORITY_WEIGHTS = {"low": 25, "normal": 100, "high": 400}
NETWORKS = ("isolated", "bridge")
SUBNET = "10.88"
NAMESPACES = ("pid", "uts", "mnt", "net", "ipc", "user", "cgroup")


def valid_name(name):
    if not isinstance(name, str) or not NAME.fullmatch(name):
        raise ValueError("Use 1–40 lowercase letters, digits or hyphens, starting with a letter.")
    return name


def save(path, value):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as output:
        temporary = Path(output.name)
        output.write(json.dumps(value, ensure_ascii=False).encode())
    try:
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def load(path):
    return json.loads(path.read_text(encoding="utf-8"))


def keys(path):
    return {key: int(value) for key, value in
            (line.split() for line in path.read_text().splitlines())}


def require_static_busybox(path):
    message = f"{path} must be a static Linux BusyBox executable. Set HAYZ_BUSYBOX to its absolute path."
    with path.open("rb") as binary:
        ident = binary.read(16)
        if len(ident) != 16 or ident[:4] != b"\x7fELF" or ident[4] not in (1, 2) or ident[5] not in (1, 2):
            raise ValueError(message)
        endian = "<" if ident[5] == 1 else ">"
        layout = struct.Struct(endian + ("HHIIIIIHHHHHH" if ident[4] == 1 else "HHIQQQIHHHHHH"))
        try:
            header = layout.unpack(binary.read(layout.size))
            offset, entry_size, count = header[4], header[8], header[9]
            if not offset or entry_size < 4 or not count:
                raise ValueError(message)
            for index in range(count):
                binary.seek(offset + index * entry_size)
                if struct.unpack(endian + "I", binary.read(4))[0] == 3:
                    raise ValueError(message + " The selected binary has an ELF interpreter.")
        except struct.error as error:
            raise ValueError(message) from error


class Manager:
    def __init__(self):
        import fcntl

        self.fcntl = fcntl
        default = "/var/lib/hayz" if os.geteuid() == 0 else Path.home() / ".local/state/hayz"
        self.home = Path(os.environ.get("HAYZ_HOME", default)).absolute()
        self.home.mkdir(parents=True, exist_ok=True, mode=0o700)
        metadata = self.home.lstat()
        if not stat.S_ISDIR(metadata.st_mode) or metadata.st_uid != os.geteuid() or metadata.st_mode & 0o077:
            raise ValueError("HAYZ_HOME must be a private directory owned by the current account.")
        self.cgroups = Path(os.environ.get("HAYZ_CGROUP", "/sys/fs/cgroup/hayz")).absolute()
        self.templates = self.home / "templates"
        self.containers = self.home / "containers"
        for path in (self.templates, self.containers):
            path.mkdir(exist_ok=True, mode=0o700)

    @contextlib.contextmanager
    def lock(self):
        with (self.home / "lock").open("a") as lock:
            self.fcntl.flock(lock, self.fcntl.LOCK_EX)
            yield

    def event(self, name, action, detail=""):
        with (self.home / "activity.jsonl").open("a", encoding="utf-8") as log:
            log.write(json.dumps(dict(time=time.time(), name=name, action=action, detail=detail)) + "\n")

    def activity(self):
        path = self.home / "activity.jsonl"
        if not path.exists():
            return []
        with path.open("rb") as log:
            start = max(0, log.seek(0, os.SEEK_END) - 262144)
            log.seek(start)
            if start:
                log.readline()
            return [json.loads(line) for line in log if line.endswith(b"\n")][-100:][::-1]

    def directory(self, name):
        return self.containers / valid_name(name)

    def config(self, name):
        path = self.directory(name) / "config.json"
        if not path.is_file():
            raise ValueError(f"Unknown container {name}")
        return load(path)

    def group(self, name):
        return self.cgroups / ("hayz-" + self.config(name)["id"])

    def run_dir(self, name):
        directory = self.directory(name)
        current = directory / "current"
        return directory / load(current) if current.exists() else None

    def active(self, name):
        try:
            return bool(keys(self.group(name) / "cgroup.events")["populated"])
        except FileNotFoundError:
            return False

    def create(self, name, cpu=50, ram=128, mode=None, command=None, template=None,
               network=None, priority=None):
        directory = self.directory(name)
        if directory.exists():
            raise ValueError(f"Container {name} already exists.")
        if template:
            config = load(self.templates / (valid_name(template) + ".json"))
            cpu, ram, mode, command = (config[key] for key in ("cpu", "ram", "mode", "command"))
            network = config.get("network", "isolated")
            priority = config.get("priority", "normal")
        mode = mode or ("rootful" if os.geteuid() == 0 else "rootless")
        network = network or "isolated"
        priority = priority or "normal"
        if network not in NETWORKS:
            raise ValueError("Network must be isolated or bridge.")
        if priority not in PRIORITY_WEIGHTS:
            raise ValueError("Priority must be low, normal or high.")
        if network == "bridge" and mode != "rootful":
            raise ValueError("Bridge networking needs a rootful container (creating veth links requires root).")
        slot = self.free_slot() if network == "bridge" else None
        command = ["/bin/sh", "-i"] if not command else command
        if type(cpu) is not int or type(ram) is not int or not 1 <= cpu <= 6400 or not 8 <= ram <= 1048576:
            raise ValueError("CPU must be 1–6400% of one core and RAM must be 8–1048576 MiB.")
        if mode not in ("rootless", "rootful") or not isinstance(command, list) or any(
            not isinstance(arg, str) or "\0" in arg for arg in command
        ):
            raise ValueError("Invalid execution mode or command.")
        busybox = Path(os.environ.get("HAYZ_BUSYBOX", "/usr/bin/busybox"))
        require_static_busybox(busybox)
        applets = subprocess.check_output([str(busybox), "--list"], text=True).splitlines()
        if "sh" not in applets:
            raise ValueError(f"{busybox} has no sh applet. Install busybox-static or set HAYZ_BUSYBOX.")
        with tempfile.TemporaryDirectory(dir=self.containers, prefix=".create-") as temporary:
            staging = Path(temporary) / "container"
            root = staging / "rootfs"
            for folder in ("bin", "proc", "tmp", "etc", "dev"):
                (root / folder).mkdir(parents=True)
            shutil.copyfile(busybox, root / "bin/busybox")
            (root / "bin/busybox").chmod(0o755)
            (root / "tmp").chmod(0o1777)
            for applet in applets:
                if applet != "busybox" and re.fullmatch(r"[\w.+\-\[\]]+", applet):
                    (root / "bin" / applet).symlink_to("busybox")
            (root / "etc/hostname").write_text(name + "\n")
            save(staging / "config.json", dict(id=uuid.uuid4().hex, cpu=cpu, ram=ram,
                                                mode=mode, command=command,
                                                network=network, priority=priority, slot=slot))
            staging.rename(directory)
        self.event(name, "create")

    def run(self, name):
        config = self.config(name)
        if self.active(name):
            raise ValueError(f"{name} is already running.")
        if config["mode"] == "rootful" and os.geteuid() != 0:
            raise ValueError("Rootful containers require a root session.")
        binary = BASE / "hayz-runtime"
        if not os.access(binary, os.X_OK):
            raise ValueError("Build the native launcher with make.")
        group = self.group(name)
        if not (self.cgroups / "cgroup.subtree_control").is_file():
            raise ValueError("Set HAYZ_CGROUP to a writable, prepared cgroups v2 parent.")
        limits = {
            "cpu.max": f"{config['cpu'] * 1000} 100000",
            "cpu.weight": str(PRIORITY_WEIGHTS[config.get("priority", "normal")]),
            "memory.max": str(config["ram"] * 1048576),
            "memory.swap.max": "0",
            "memory.oom.group": "1",
            "pids.max": "128",
        }
        group.mkdir(exist_ok=True)
        try:
            if not (group / "cgroup.kill").exists():
                raise ValueError("The kernel must expose cgroup.kill.")
            for key, value in limits.items():
                (group / key).write_text(value + "\n")
        except (OSError, ValueError):
            with contextlib.suppress(OSError):
                group.rmdir()
            raise
        directory = self.directory(name)
        previous = self.run_dir(name)
        if previous and (previous / "exit").exists():
            shutil.rmtree(previous)
        run = directory / ("run-" + uuid.uuid4().hex)
        run.mkdir()
        os.mkfifo(run / "input", 0o600)
        save(directory / "current", run.name)
        with (run / "worker.log").open("wb") as errors:
            worker = subprocess.Popen(
                [sys.executable, str(BASE / "manager.py"), "_worker", str(run), str(group),
                 config["mode"], str(directory / "rootfs"), name, *config["command"]],
                stdin=subprocess.DEVNULL, stdout=errors, stderr=errors, start_new_session=True,
            )
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            if (run / "ready").exists():
                if config.get("network") == "bridge":
                    try:
                        self.connect(name)
                    except (OSError, ValueError, subprocess.SubprocessError) as error:
                        (run / "stopping").touch()
                        (group / "cgroup.kill").write_text("1\n")
                        raise ValueError(f"Network setup failed: {error}") from error
                self.event(name, "run")
                return
            if worker.poll() is not None:
                detail = self.console(name).strip() or (run / "worker.log").read_text(errors="replace").strip()
                raise ValueError(detail or f"Runtime exited ({worker.returncode}).")
            time.sleep(0.025)
        worker.kill()
        worker.wait()
        (group / "cgroup.kill").write_text("1\n")
        raise ValueError("Runtime did not become ready within eight seconds.")

    def host_subnets(self):
        """Bridge subnets already configured on this host, e.g. by another HAYZ_HOME."""
        ip = shutil.which("ip")
        if not ip:
            return set()
        output = subprocess.run((ip, "-4", "-o", "addr", "show"), capture_output=True, text=True).stdout
        return {int(match) for match in re.findall(re.escape(SUBNET) + r"\.(\d+)\.1/", output)}

    def free_slot(self):
        used = self.host_subnets()
        for path in self.containers.glob("*/config.json"):
            with contextlib.suppress(OSError, ValueError):
                used.add(load(path).get("slot"))
        for slot in range(1, 251):
            if slot not in used:
                return slot
        raise ValueError("No free bridge subnet is left (maximum 250 bridged containers).")

    def addresses(self, config):
        slot = config.get("slot")
        if config.get("network") != "bridge" or not slot:
            return None
        return dict(host=f"{SUBNET}.{slot}.1", container=f"{SUBNET}.{slot}.2",
                    host_interface="hz" + config["id"][:8])

    def init_pid(self, name):
        """Host PID of the process that is PID 1 inside the container."""
        deadline = time.monotonic() + 2
        while True:
            for pid in (self.group(name) / "cgroup.procs").read_text().split():
                with contextlib.suppress(OSError):
                    for line in Path(f"/proc/{pid}/status").read_text().splitlines():
                        if line.startswith("NSpid:"):
                            ids = line.split()[1:]
                            if len(ids) >= 2 and ids[-1] == "1":
                                return int(pid)
            if time.monotonic() >= deadline:
                raise ValueError(f"{name} has no running init process.")
            time.sleep(0.05)

    def connect(self, name):
        """Give a bridged container a veth link: host side 10.88.N.1, container eth0 10.88.N.2."""
        config = self.config(name)
        net = self.addresses(config)
        tools = {tool: shutil.which(tool) for tool in ("ip", "nsenter")}
        if not all(tools.values()):
            raise ValueError("Bridge networking needs the ip (iproute2) and nsenter (util-linux) commands.")
        ip, nsenter = tools["ip"], tools["nsenter"]
        pid = str(self.init_pid(name))
        host_if, peer = net["host_interface"], "hc" + config["id"][:8]

        def run(*command):
            subprocess.run(command, check=True, capture_output=True, text=True, timeout=10)

        inside = (nsenter, "-t", pid, "-n", ip)
        subprocess.run((ip, "link", "del", host_if), capture_output=True, timeout=10)
        if config["slot"] in self.host_subnets():
            raise ValueError(f"{net['host']} is already used on this host. Recreate the container to get a free subnet.")
        run(ip, "link", "add", host_if, "type", "veth", "peer", "name", peer)
        run(ip, "link", "set", peer, "netns", pid)
        run(ip, "addr", "add", net["host"] + "/24", "dev", host_if)
        run(ip, "link", "set", host_if, "up")
        run(*inside, "link", "set", peer, "name", "eth0")
        run(*inside, "addr", "add", net["container"] + "/24", "dev", "eth0")
        run(*inside, "link", "set", "eth0", "up")
        run(*inside, "route", "add", "default", "via", net["host"])
        self.event(name, "network", f"eth0 {net['container']} via {net['host_interface']} {net['host']}")

    def isolation(self, name):
        """Compare the container's namespaces and cgroup files with the host, for the demo."""
        if not self.active(name):
            raise ValueError("Start the container to inspect its isolation.")
        pid = self.init_pid(name)
        namespaces = []
        for kind in NAMESPACES:
            try:
                host = os.readlink(f"/proc/self/ns/{kind}")
                inside = os.readlink(f"/proc/{pid}/ns/{kind}")
            except OSError:
                continue
            namespaces.append(dict(type=kind, host=host, container=inside, isolated=host != inside))
        group = self.group(name)
        files = {}
        for key in ("cpu.max", "cpu.weight", "memory.max", "memory.swap.max", "pids.max",
                    "memory.current", "pids.current"):
            with contextlib.suppress(OSError):
                files[key] = (group / key).read_text().strip()
        with contextlib.suppress(OSError, ValueError):
            stat_values = keys(group / "cpu.stat")
            files["cpu.stat throttled_usec"] = str(stat_values.get("throttled_usec", 0))
        return dict(name=name, host_pid=pid, namespaces=namespaces, cgroup=str(group), files=files,
                    network=self.addresses(self.config(name)))

    def stop(self, name):
        if not self.active(name):
            raise ValueError(f"{name} is already stopped.")
        run = self.run_dir(name)
        if run:
            (run / "stopping").touch()
        (self.group(name) / "cgroup.kill").write_text("1\n")
        deadline = time.monotonic() + 5
        while self.active(name):
            if time.monotonic() >= deadline:
                raise ValueError("Container processes have not exited.")
            time.sleep(0.025)
        self.wait_for_log(run)
        self.event(name, "stop")

    def wait_for_log(self, run):
        if run and (run / "ready").exists():
            deadline = time.monotonic() + 2
            while not (run / "exit").exists() and time.monotonic() < deadline:
                time.sleep(0.025)

    def restart(self, name):
        if self.active(name):
            self.stop(name)
        self.run(name)
        self.event(name, "restart")

    def delete(self, name):
        group = self.group(name)
        if self.active(name):
            raise ValueError("Stop the container before deleting it.")
        self.wait_for_log(self.run_dir(name))
        if group.exists():
            group.rmdir()
        shutil.rmtree(self.directory(name))
        self.event(name, "delete")

    def list(self):
        return [self.inspect(path.name) for path in sorted(self.containers.iterdir())
                if NAME.fullmatch(path.name) and (path / "config.json").is_file()]

    def inspect(self, name):
        config = self.config(name)
        group = self.group(name)
        run = self.run_dir(name)
        running = self.active(name)
        info = dict(name=name, running=running, cpu=config["cpu"], ram=config["ram"], mode=config["mode"],
                    command=config["command"], uptime=0, cpu_usec=0, cpu_throttled_usec=0,
                    memory=0, oom_kills=0, exit=None,
                    started=None, priority=config.get("priority", "normal"),
                    weight=PRIORITY_WEIGHTS[config.get("priority", "normal")],
                    network=config.get("network", "isolated"), address=None)
        net = self.addresses(config)
        if net:
            info["address"] = net["container"]
        if run and (run / "exit").exists():
            info["exit"] = load(run / "exit")
        if (group / "memory.events").exists():
            info["oom_kills"] = (keys(group / "memory.events").get("oom_kill", 0)
                                 - (load(run / "oom_baseline") if run and (run / "oom_baseline").exists() else 0))
        if running:
            cpu = keys(group / "cpu.stat")
            info["cpu_usec"] = cpu["usage_usec"]
            info["cpu_throttled_usec"] = cpu.get("throttled_usec", 0)
            info["memory"] = int((group / "memory.current").read_text())
            if run and (run / "ready").exists():
                info["started"] = load(run / "ready")
                info["uptime"] = max(0, time.time() - info["started"])
        return info

    def processes(self, name):
        if not self.active(name):
            return []
        group = self.group(name)
        output = []
        for pid in (group / "cgroup.procs").read_text().split():
            try:
                status = Path(f"/proc/{pid}/status").read_text(errors="replace")
                fields = dict(line.split(":\t", 1) for line in status.splitlines() if ":\t" in line)
                ids = fields.get("NSpid", "").split()
                if len(ids) >= 2 and pid in (group / "cgroup.procs").read_text().split():
                    output.append(dict(pid=int(ids[-1]), name=fields.get("Name", "?"),
                                       state=fields.get("State", "?")))
            except (FileNotFoundError, ProcessLookupError, PermissionError):
                continue
        return sorted(output, key=lambda row: row["pid"])

    def files(self, name, path="/"):
        self.config(name)
        components = [part for part in path.split("/") if part]
        if any(part in (".", "..") or "\0" in part for part in components):
            raise ValueError("Browse a directory within the root filesystem.")
        flags = os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY
        fd = os.open(self.directory(name) / "rootfs", flags)
        try:
            for part in components:
                child = os.open(part, flags, dir_fd=fd)
                os.close(fd)
                fd = child
            output = []
            with os.scandir(fd) as entries:
                for entry in entries:
                    try:
                        metadata = entry.stat(follow_symlinks=False)
                    except FileNotFoundError:
                        continue
                    kind = ("directory" if stat.S_ISDIR(metadata.st_mode) else
                            "symlink" if stat.S_ISLNK(metadata.st_mode) else
                            "file" if stat.S_ISREG(metadata.st_mode) else "special")
                    output.append(dict(name=entry.name, kind=kind, size=metadata.st_size))
            return sorted(output, key=lambda row: (row["kind"] != "directory", row["name"]))
        finally:
            os.close(fd)

    def save_template(self, name, source):
        destination = self.templates / (valid_name(name) + ".json")
        if destination.exists():
            raise ValueError("Template already exists.")
        config = self.config(source)
        del config["id"]
        config.pop("slot", None)
        save(destination, config)
        self.event(source, "template", name)

    def list_templates(self):
        return [dict(name=path.stem, **load(path)) for path in sorted(self.templates.glob("*.json"))]

    def console(self, name):
        self.config(name)
        run = self.run_dir(name)
        path = run / "output" if run else None
        return path.read_bytes().decode("utf-8", errors="replace") if path and path.exists() else ""

    def send(self, name, data):
        if not self.active(name):
            raise ValueError("Start the container to send terminal input.")
        if not data or len(data) > 4096:
            raise ValueError("Terminal input must be 1–4096 bytes.")
        fd = os.open(self.run_dir(name) / "input", os.O_WRONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
        try:
            os.write(fd, data)
        finally:
            os.close(fd)


def worker(run, group, mode, root, name, command):
    import pty

    master, slave = pty.openpty()
    ready, notify = os.pipe()
    os.set_blocking(master, False)
    fifo = os.open(run / "input", os.O_RDWR | os.O_NONBLOCK)
    save(run / "oom_baseline", keys(group / "memory.events").get("oom_kill", 0))
    process = subprocess.Popen(
        [str(BASE / "hayz-runtime"), mode, root, name, str(group / "cgroup.procs"),
         str(notify), *command],
        stdin=slave, stdout=slave, stderr=slave, pass_fds=(notify,),
    )
    os.close(notify)
    os.close(slave)
    history = b""
    readiness = b""
    pending = bytearray()
    try:
        with selectors.DefaultSelector() as watch:
            watch.register(master, selectors.EVENT_READ)
            watch.register(ready, selectors.EVENT_READ)
            watch.register(fifo, selectors.EVENT_READ)
            while True:
                for key, events in watch.select(0.1):
                    if key.fd == ready:
                        message = os.read(ready, 2)
                        if message:
                            readiness += message
                        else:
                            if readiness == b"1":
                                save(run / "ready", time.time())
                            watch.unregister(ready)
                    elif key.fd == fifo:
                        pending.extend(os.read(fifo, 4096))
                        if len(pending) >= 65536:
                            watch.unregister(fifo)
                    else:
                        if events & selectors.EVENT_READ:
                            try:
                                chunk = os.read(master, 8192)
                            except OSError as error:
                                if error.errno != errno.EIO:
                                    raise
                                watch.unregister(master)
                                continue
                            history = (history + chunk)[-LOG_SIZE:]
                            temporary = run / ".output"
                            temporary.write_bytes(history)
                            temporary.replace(run / "output")
                        if events & selectors.EVENT_WRITE and pending:
                            try:
                                del pending[:os.write(master, pending)]
                            except BlockingIOError:
                                pass
                            except OSError as error:
                                if error.errno != errno.EIO:
                                    raise
                                pending.clear()
                if process.poll() is not None and all(
                    fd not in watch.get_map() for fd in (master, ready)
                ):
                    break
                if master in watch.get_map():
                    watch.modify(master, selectors.EVENT_READ | (selectors.EVENT_WRITE if pending else 0))
                if fifo not in watch.get_map() and len(pending) < 65536:
                    watch.register(fifo, selectors.EVENT_READ)
    finally:
        for descriptor in (master, ready, fifo):
            os.close(descriptor)
        if process.poll() is None:
            (group / "cgroup.kill").write_text("1\n")
            process.kill()
        status = process.wait()
        with contextlib.suppress(FileNotFoundError):
            code = status if status >= 0 else 128 - status
            if (run / "ready").exists() and not (run / "stopping").exists():
                Manager().event(name, "error" if code else "exit", f"Runtime exited with status {code}.")
            save(run / "exit", code)
    return status


def attach(manager, name):
    import termios
    import tty

    if not os.isatty(0):
        for line in sys.stdin.buffer:
            manager.send(name, line)
        return
    print("Ctrl+] detaches from the console.", flush=True)
    original = termios.tcgetattr(0)
    run = manager.run_dir(name)
    previous = ""
    try:
        tty.setraw(0)
        with selectors.DefaultSelector() as watch:
            watch.register(0, selectors.EVENT_READ)
            while True:
                current = manager.console(name)
                if current != previous:
                    if current.startswith(previous):
                        print(current[len(previous):], end="", flush=True)
                    else:
                        print("\r\n" + current, end="", flush=True)
                    previous = current
                if not run or (run / "exit").exists() or manager.run_dir(name) != run:
                    break
                if watch.select(0.1):
                    data = os.read(0, 4096)
                    if not data or b"\x1d" in data:
                        break
                    manager.send(name, data)
    finally:
        termios.tcsetattr(0, termios.TCSADRAIN, original)
        print()


def main():
    parser = argparse.ArgumentParser(prog="hayz")
    actions = parser.add_subparsers(dest="action", required=True)
    create = actions.add_parser("create")
    create.add_argument("name")
    create.add_argument("--cpu", type=int, default=50)
    create.add_argument("--ram", type=int, default=128)
    create.add_argument("--mode", choices=("rootless", "rootful"))
    create.add_argument("--template")
    create.add_argument("--network", choices=NETWORKS, help="isolated = loopback only, bridge = veth link")
    create.add_argument("--priority", choices=tuple(PRIORITY_WEIGHTS), help="CPU share under contention")
    create.add_argument("--command", nargs=argparse.REMAINDER, help="Workload and arguments (put last)")
    for action in ("run", "stop", "restart", "delete", "inspect", "processes", "attach", "console", "files",
                   "isolation"):
        command = actions.add_parser(action)
        command.add_argument("name")
        if action == "files":
            command.add_argument("path", nargs="?", default="/")
    for action in ("list", "activity", "list-templates"):
        actions.add_parser(action)
    template = actions.add_parser("save-template")
    template.add_argument("name")
    template.add_argument("source")
    dashboard = actions.add_parser("dashboard")
    dashboard.add_argument("--port", type=int, default=8765)
    args = vars(parser.parse_args())
    action = args.pop("action").replace("-", "_")
    if sys.platform != "linux":
        parser.exit(1, "HAYZ requires a Linux host. See README.md for setup.\n")
    try:
        manager = Manager()
        if action == "dashboard":
            from dashboard import serve
            serve(manager, args["port"])
        elif action == "attach":
            attach(manager, args["name"])
        else:
            with manager.lock():
                try:
                    result = getattr(manager, action)(**args)
                except (OSError, ValueError, subprocess.SubprocessError) as error:
                    if action in {"create", "run", "stop", "restart", "delete", "save_template"}:
                        manager.event(args.get("name", ""), "error", f"{action}: {error}")
                    raise
            if isinstance(result, str):
                print(result, end="")
            elif result is not None:
                print(json.dumps(result, indent=2, ensure_ascii=True))
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        parser.exit(1, f"HAYZ: {error}\n")
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    if len(sys.argv) >= 8 and sys.argv[1] == "_worker":
        _, _, run_path, cgroup, run_mode, root_path, hostname, *workload = sys.argv
        sys.exit(worker(Path(run_path), Path(cgroup), run_mode, root_path, hostname, workload))
    main()
