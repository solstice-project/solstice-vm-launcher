"""Saved deployment destinations and read-only SSH host discovery.

No credentials, sudo, service changes, directory creation or transfer.
Remote paths are interpreted on the remote host, not the local filesystem.
"""
from dataclasses import asdict, dataclass
import json
import re
import shlex
import shutil
import subprocess

from solstice_remote_import import Connection

REMOTE = r'''
import datetime, grp, hashlib, json, os, platform, pwd, re, shutil, socket, subprocess, sys
from pathlib import Path
try:
    import tomllib
except ImportError:
    tomllib = None

profile = json.loads(sys.argv[1])
warnings = []

def run(args, timeout=5):
    try:
        p = subprocess.run(args, capture_output=True, text=True, errors="replace",
                           timeout=timeout, env={**os.environ, "LC_ALL": "C", "SYSTEMD_PAGER": "cat"})
        return {"ok": p.returncode == 0, "output": p.stdout.strip(),
                "error": p.stderr.strip() if p.returncode else ""}
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {"ok": False, "output": "", "error": str(exc)}

def resolved(value):
    return Path(value).expanduser().resolve()

root = resolved(profile["vm_root"])
exe = resolved(profile["executable"])
out = {"schema": 1, "observed_utc": datetime.datetime.now(datetime.timezone.utc).isoformat(),
       "ssh_destination": profile["host"], "configured_profile": profile,
       "hostname": socket.gethostname(), "architecture": platform.machine(),
       "kernel": platform.release(), "uid": os.getuid(), "home": str(Path.home()),
       "username": pwd.getpwuid(os.getuid()).pw_name, "group": grp.getgrgid(os.getgid()).gr_name,
       "python": platform.python_version(), "cpu_count": os.cpu_count(),
       "tools": {name: shutil.which(name) for name in ("rsync", "systemctl", "nmcli", "ip", "ss", "sudo")},
       "warnings": warnings}
try:
    out["os_release"] = platform.freedesktop_os_release().get("PRETTY_NAME", "")
except (OSError, AttributeError):
    out["os_release"] = "Unknown"
try:
    mem = {}
    for line in Path("/proc/meminfo").read_text().splitlines():
        key, value = line.split(":", 1)
        if key in ("MemTotal", "MemAvailable"):
            mem[key] = int(value.split()[0]) * 1024
    out["memory_bytes"] = mem
except (OSError, ValueError):
    warnings.append("Host memory unavailable")
out["vm_root"] = {"path": str(root), "exists": root.is_dir(),
                  "writable": root.is_dir() and os.access(root, os.W_OK | os.X_OK)}
try:
    space = shutil.disk_usage(root if root.is_dir() else next(p for p in root.parents if p.is_dir()))
    out["vm_root"].update(total_bytes=space.total, free_bytes=space.free)
except (OSError, StopIteration):
    warnings.append("Disk space unavailable")
if not root.is_dir():
    warnings.append("VM root does not exist; probe does not create it")
if not out["vm_root"]["writable"]:
    warnings.append("VM root is not currently writable by SSH user")
out["emulator"] = {"path": str(exe), "available": exe.is_file() and os.access(exe, os.X_OK)}
if out["emulator"]["available"]:
    version = run([str(exe), "--version"], 10)
    out["emulator"]["version"] = version
    if not version["ok"]:
        warnings.append("Remote executable did not report a version")
    try:
        before = exe.stat()
        h = hashlib.sha256()
        with exe.open("rb") as f:
            for chunk in iter(lambda: f.read(1024 * 1024), b""):
                h.update(chunk)
        after = exe.stat()
        if (before.st_ino, before.st_size, before.st_mtime_ns) == (after.st_ino, after.st_size, after.st_mtime_ns):
            out["emulator"]["sha256"] = h.hexdigest()
        else:
            warnings.append("Executable changed while hashing")
    except OSError as exc:
        warnings.append("Executable hash unavailable: " + str(exc))
else:
    warnings.append("Configured remote Solstice executable unavailable")
qa = exe.with_name("solstice-qa")
out["emulator"]["qa_runner_available"] = qa.is_file() and os.access(qa, os.X_OK)

links = []
try:
    for path in sorted(Path("/sys/class/net").iterdir()):
        try:
            kind = "bridge" if (path / "bridge").is_dir() else "other"
            if (path / "tun_flags").exists():
                kind = "tap" if int((path / "tun_flags").read_text().strip(), 0) & 2 else "tun"
            flags = int((path / "flags").read_text().strip(), 0)
            links.append({"name": path.name, "kind": kind, "up": bool(flags & 1),
                          "master": (path / "master").resolve().name if (path / "master").exists() else ""})
        except (OSError, ValueError):
            continue
except OSError:
    warnings.append("Network interface inventory unavailable")
out["interfaces"] = links
if profile["bridge"] and not any(x["name"] == profile["bridge"] and x["kind"] == "bridge" and x["up"] for x in links):
    warnings.append("Configured bridge is missing or down")
if not profile["bridge"]:
    warnings.append("No deployment bridge selected")
out["networkmanager"] = run(["nmcli", "-t", "-f", "RUNNING", "general"]) if out["tools"]["nmcli"] else None
out["networkmanager_active_profiles"] = run(["nmcli", "-t", "-f", "UUID,TYPE,DEVICE", "connection", "show", "--active"]) if out["tools"]["nmcli"] else None

# Do not take/create a VM lock merely to inspect it. Probe is observational.
def state(vm):
    lock = vm / ".lock"
    if lock.is_symlink():
        return "unknown"
    if not lock.exists():
        return "no lock observed"
    try:
        import fcntl
        import stat
        fd = os.open(lock, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                return "unknown"
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return "running"
            return "not locked"
        finally:
            os.close(fd)
    except OSError:
        return "unknown"

vms = []
if root.is_dir() and tomllib:
    try:
        for vm in sorted(root.iterdir()):
            if vm.name.startswith(".") or vm.is_symlink() or not vm.is_dir():
                continue
            chassis = vm / "chassis.toml"
            if chassis.is_symlink() or not chassis.is_file():
                continue
            try:
                if chassis.stat().st_size > 1024 * 1024:
                    raise ValueError("Chassis exceeds inspection limit")
                with chassis.open("rb") as f:
                    config = tomllib.load(f)
                machine = config.get("machine", {})
                ports = [station.get("port") for group in ("station", "twinax_station", "work_station")
                         for station in config.get(group, {}).values()
                         if isinstance(station, dict) and type(station.get("port")) is int]
                control = config.get("listen", {}).get("control_port")
                if type(control) is int:
                    ports.append(control)
                line = config.get("mfiop", {}).get("line", "").split()
                if len(line) == 2 and line[0] == "listen":
                    ports.append(int(line[1].rsplit(":", 1)[1]))
                vms.append({"name": vm.name, "model": machine.get("model"), "main_store_mb": machine.get("main_store"),
                            "ports": ports, "tap": config.get("lan", {}).get("tap"),
                            "state_observed": state(vm), "template": (vm / ".solstice-template").exists()})
            except (OSError, ValueError, TypeError, AttributeError) as exc:
                vms.append({"name": vm.name, "error": str(exc)})
    except OSError as exc:
        warnings.append("VM inventory incomplete: " + str(exc))
elif not tomllib:
    warnings.append("Remote Python 3.11+ needed for chassis inventory")
out["vms"] = vms
out["vm_inventory_complete"] = bool(root.is_dir() and tomllib and os.access(root, os.R_OK | os.X_OK)
                                    and not any("error" in vm for vm in vms)
                                    and not any(w.startswith("VM inventory incomplete") for w in warnings))
listeners = run(["ss", "-H", "-ltn"])
ports = set()
if listeners["ok"]:
    for line in listeners["output"].splitlines():
        parts = line.split()
        if len(parts) >= 4:
            match = re.search(r":(\d+)$", parts[3])
            if match:
                ports.add(int(match.group(1)))
else:
    warnings.append("Listening TCP port inventory unavailable")
reserved = ports | {p for vm in vms for p in vm.get("ports", [])}
out["listening_tcp_ports"] = sorted(ports) if listeners["ok"] else None
out["configured_or_listening_ports"] = sorted(reserved)
out["candidate_console_ports"] = [p for p in range(profile["port_start"], profile["port_end"] + 1)
                                  if p not in reserved][:20] if listeners["ok"] and out["vm_inventory_complete"] else []
if not out["candidate_console_ports"]:
    warnings.append("No verified candidate console ports; inspect inventory and range")
services = {}
for mode in ("system", "user"):
    args = ["systemctl"] + (["--user"] if mode == "user" else [])
    result = run(args + ["list-unit-files", "--type=service", "--no-legend", "--no-pager", "solstice*.service"])
    active = run(args + ["list-units", "--all", "--type=service", "--no-legend", "--no-pager", "solstice*.service"])
    services[mode] = {"unit_files": result, "units": active}
out["services"] = services
out["service_install_authorization"] = "Not tested; probe does not invoke sudo or modify systemd"
out["user_linger"] = run(["loginctl", "show-user", str(os.getuid()), "-p", "Linger", "--value"])
print(json.dumps(out))
'''


def remote_path(value):
    if not isinstance(value, str) or not (value.startswith("/") or value.startswith("~/")):
        raise ValueError("Remote paths must be absolute or start with ~/")
    if any(ord(c) < 32 or ord(c) == 127 for c in value):
        raise ValueError("Control characters are not allowed in remote paths")
    return value


@dataclass(frozen=True)
class HostProfile:
    name: str
    host: str
    ssh_port: int = 22
    vm_root: str = "~/solstice-vms"
    executable: str = "~/.local/bin/solstice"
    bridge: str = ""
    port_start: int = 9500
    port_end: int = 9599
    service_mode: str = "system"
    direct_lan: bool = False
    console_host: str = ""

    def __post_init__(self):
        if not isinstance(self.name, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_. -]{0,63}", self.name):
            raise ValueError("Enter a profile name of 1–64 safe characters")
        Connection(self.host, self.ssh_port)
        remote_path(self.vm_root)
        remote_path(self.executable)
        if self.bridge and not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,14}", self.bridge):
            raise ValueError("Invalid Linux bridge name")
        if (type(self.port_start) is not int or type(self.port_end) is not int
                or not 1024 <= self.port_start <= self.port_end <= 65535):
            raise ValueError("Console port range must be 1024–65535")
        if type(self.direct_lan) is not bool:
            raise ValueError("Invalid direct LAN preference")
        if self.console_host and not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.-]{0,252}", self.console_host):
            raise ValueError("Enter a direct console DNS name or IPv4 address")
        if self.service_mode not in ("system", "user"):
            raise ValueError("Choose system or user systemd services")

    def record(self):
        data = asdict(self)
        data.pop("name")
        return data

    @classmethod
    def from_record(cls, name, data):
        return cls(name=name, **data)


def probe_command(profile):
    connection = Connection(profile.host, profile.ssh_port)
    payload = json.dumps(profile.record(), ensure_ascii=True)
    return connection.ssh() + [connection.host, shlex.join(["python3", "-c", REMOTE, payload])]


def probe(profile):
    if not shutil.which("ssh"):
        raise ValueError("Install OpenSSH client")
    try:
        result = subprocess.run(probe_command(profile), capture_output=True, text=True, timeout=120)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise RuntimeError("SSH discovery failed: " + str(exc)) from exc
    if result.returncode:
        raise RuntimeError("SSH discovery failed: " + (result.stderr.strip() or str(result.returncode)))
    try:
        report = json.loads(result.stdout)
        if not isinstance(report, dict) or report.get("schema") != 1:
            raise ValueError("Unexpected discovery schema")
    except ValueError as exc:
        raise RuntimeError("Remote discovery returned invalid JSON: " + str(exc)) from exc
    return report


def update_profiles(settings, original, proposed):
    """Merge only the profile field; do not overwrite concurrent edits."""
    if settings.get("remote_hosts", {}) != original:
        raise ValueError("Remote host profiles changed externally; reopen the dialog")
    validated = {}
    for name, data in proposed.items():
        profile = HostProfile.from_record(name, data)
        validated[name] = profile.record()
    settings["remote_hosts"] = validated
