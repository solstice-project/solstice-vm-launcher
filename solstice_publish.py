"""Publish a stopped VM over SSH. No root operations or service starts.

The source is locked during transfer; remote data stays in a private staging
directory until the checksums, listener mapping, chassis and build are verified.
Service unit drafts are data, not installed or executed.
"""
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shlex
import shutil
import stat
import subprocess
import sys
import tomllib
from uuid import uuid4

import solstice_import as local
import solstice_launcher as core
import solstice_hardware as hw
import solstice_lineage as lineage
from solstice_editor import set_value
import solstice_remote_hosts as hosts
from solstice_remote_import import Connection

EXCLUDED = (".lock", ".solstice-template", "cache", "sessions", "launcher-logs", ".launcher-deployment")
SAFE_PATH = re.compile(r"/[A-Za-z0-9_./-]+")
SAFE_ACCOUNT = re.compile(r"[A-Za-z_][A-Za-z0-9_-]*")
SAFE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
SAFE_TAP = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,14}")


def sha256(path):
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def manifest(root, exclude=()):
    """List exact copied files and relative symlinks, not runtime directories."""
    rows = {}
    for folder, dirs, files in os.walk(root, followlinks=False):
        here = Path(folder)
        if here == root:
            dirs[:] = [name for name in dirs if name not in exclude]
            files = [name for name in files if name not in exclude]
        for name in sorted(dirs + files):
            path = here / name
            relative = path.relative_to(root).as_posix()
            info = path.lstat()
            if stat.S_ISLNK(info.st_mode):
                target = os.readlink(path)
                if Path(target).is_absolute() or not path.resolve().is_relative_to(root):
                    raise ValueError("Unsafe symlink: " + relative)
                if path.resolve().relative_to(root).parts[:1] in [(x,) for x in exclude]:
                    raise ValueError("Symlink targets omitted runtime data: " + relative)
                rows[relative] = {"link": target}
            elif stat.S_ISREG(info.st_mode):
                rows[relative] = {"size": info.st_size, "sha256": sha256(path)}
            elif stat.S_ISDIR(info.st_mode):
                rows[relative] = {"directory": True}
            else:
                raise ValueError("Unsupported file: " + relative)
    return rows


def safe_path(value):
    if not isinstance(value, str) or not SAFE_PATH.fullmatch(value) or ".." in PurePosixPath(value).parts:
        raise ValueError("This publishing milestone requires simple absolute remote paths (no spaces or special characters)")
    return value


def service_names(name):
    if not SAFE_NAME.fullmatch(name) or name.startswith("tap-"):
        raise ValueError("Choose a safe remote VM name, not starting with tap-")
    return "solstice-" + name + ".service", "solstice-tap-" + name + ".service"


def source_config(source):
    cfg = local.check_source(source)
    local.check_tree(source, allow_linked_cache=True)
    # Refuse absolute declarations rather than silently reusing host paths.
    def check(value):
        if isinstance(value, dict):
            for item in value.values():
                check(item)
        elif isinstance(value, list):
            for item in value:
                check(item)
        elif isinstance(value, str) and (value.startswith("/") or value.startswith("~/") or ".." in PurePosixPath(value).parts):
            raise ValueError("Absolute, home-relative or parent-traversing chassis value requires manual review: " + value)
    check(cfg)
    for disk in cfg.get("disk_unit", {}).values():
        if (source / disk["image"]).resolve().relative_to(source).parts[0] in EXCLUDED:
            raise ValueError("Disk image is inside an omitted runtime directory")
    if not cfg.get("disk_unit"):
        raise ValueError("VM has no configured disks")
    return cfg


@dataclass(frozen=True)
class Plan:
    source: Path
    source_identity: tuple
    source_chassis: bytes
    profile: hosts.HostProfile
    root: str
    target: str
    name: str
    executable: str
    remote_sha256: str
    remote_version: str
    username: str
    group: str
    uid: int
    home: str
    ip: str
    ports: tuple
    tap: str
    bridge: str
    listen_all: bool
    local_build: dict

    @property
    def service(self):
        return service_names(self.name)[0]

    @property
    def tap_service(self):
        return service_names(self.name)[1] if self.tap else None


def suggest_tap(report, name):
    used = {link["name"] for link in report.get("interfaces", [])}
    used |= {vm.get("tap") for vm in report.get("vms", [])}
    for n in range(100):
        candidate = "sol" + hashlib.sha256((name + ":" + str(n)).encode()).hexdigest()[:8]
        if candidate not in used:
            return candidate
    raise ValueError("No unused TAP name found")


def make_plan(source, profile, report, name, first_port, tap, listen_all, local_build=None):
    source = Path(source).resolve(strict=True)
    cfg = source_config(source)
    if hw.udp_endpoints(cfg) or cfg.get("meridian"):
        raise ValueError("Publishing UDP or Meridian connections requires separate remote network review")
    service, tap_service = service_names(name)
    if profile.service_mode != "system":
        raise ValueError("Initial publishing supports system-level systemd unit drafts only")
    if report.get("configured_profile") != profile.record():
        raise ValueError("Discovery report does not match selected host profile")
    if not report.get("vm_inventory_complete") or report.get("listening_tcp_ports") is None:
        raise ValueError("Complete VM and listener discovery is required")
    root_info = report["vm_root"]
    if not root_info.get("writable"):
        raise ValueError("Remote VM root must already exist and be writable")
    root = safe_path(root_info["path"])
    target = root.rstrip("/") + "/" + name
    if any(vm["name"] == name for vm in report["vms"]):
        raise ValueError("Remote VM name already exists")
    emulator = report["emulator"]
    if not emulator.get("available") or not emulator.get("version", {}).get("ok"):
        raise ValueError("Configure an available remote Solstice executable")
    digest = emulator.get("sha256", "")
    if not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise ValueError("Remote executable SHA-256 unavailable")
    lines = emulator["version"].get("output", "").splitlines()
    version = lines[0] if lines else ""
    if not version.startswith("solstice "):
        raise ValueError("Remote executable did not identify itself as Solstice")
    if not report["tools"].get("rsync") or not report["tools"].get("systemctl") or not report["tools"].get("ss"):
        raise ValueError("Remote rsync and systemd are required")
    user, group = report.get("username", ""), report.get("group", "")
    if not SAFE_ACCOUNT.fullmatch(user) or not SAFE_ACCOUNT.fullmatch(group):
        raise ValueError("Remote service account could not be verified")
    used = set(report["configured_or_listening_ports"])
    console = hw.console_toml_section(cfg)
    declared = sorted(local.endpoints(cfg), key=lambda x: x[0] != console)
    if not any(section == console for section, _, _ in declared):
        raise ValueError("Publishing requires a declared console listener")
    kind, address, sdlc_port = hw.sdlc_endpoint(cfg.get("mfiop", {}).get("line"))
    if kind == "listen":
        if address not in ("127.0.0.1", "[::1]") and not listen_all:
            raise ValueError("The 6152 listener binds separately. Configure a loopback 6152 address or approve network exposure.")
        if sdlc_port in used:
            raise ValueError("Remote 6152 listener port is occupied; review the configured line endpoint")
        used.add(sdlc_port)
    if type(first_port) is not int or not profile.port_start <= first_port <= profile.port_end or first_port in used:
        raise ValueError("Requested console port is outside the range or already occupied")
    ports = []
    for section, key, old in declared:
        if type(old) is not int or not 1 <= old <= 65535:
            raise ValueError("Invalid source listener port")
        new = first_port if not ports else next((n for n in range(profile.port_start, profile.port_end + 1)
                                                  if n not in used), None)
        if new is None:
            raise ValueError("Not enough unused ports in the profile range")
        ports.append(local.Port(section, key, old, new))
        used.add(new)
    bridge = profile.bridge if tap else ""
    if tap:
        if not cfg.get("lan", {}).get("type") or not SAFE_TAP.fullmatch(tap) or not bridge:
            raise ValueError("A dedicated TAP requires a configured LAN adapter, valid TAP name and selected bridge")
        if not any(link["name"] == bridge and link["kind"] == "bridge" and link["up"] for link in report["interfaces"]):
            raise ValueError("Selected remote bridge is unavailable")
        if any(link["name"] == tap for link in report["interfaces"]) or any(vm.get("tap") == tap for vm in report["vms"]):
            raise ValueError("Remote TAP name is already used")
        if not report["tools"].get("ip"):
            raise ValueError("Remote ip utility is unavailable")
    units = report["services"]["system"]["unit_files"]
    if not units.get("ok"):
        raise ValueError("System service inventory unavailable")
    occupied = {line.split()[0] for line in units["output"].splitlines() if line.split()}
    if service in occupied or (tap and tap_service in occupied):
        raise ValueError("Remote service name already exists")
    info = source.stat()
    return Plan(source, (info.st_dev, info.st_ino), (source / "chassis.toml").read_bytes(),
                profile, root, target, name, safe_path(emulator["path"]), digest, version,
                user, group, report["uid"], safe_path(report["home"]),
                safe_path(report["tools"]["ip"]) if tap else "", tuple(ports), tap, bridge, bool(listen_all),
                dict(local_build or {}))


def chassis_text(plan):
    text = plan.source_chassis.decode("utf-8")
    for port in plan.ports:
        text = set_value(text, port.section, port.key, port.new)
    text = set_value(text, "listen", "addresses", ["0.0.0.0"] if plan.listen_all else ["127.0.0.1"])
    if "lan" in tomllib.loads(text):
        text = set_value(text, "lan", "tap", plan.tap)
        if "create" in tomllib.loads(text)["lan"]:
            text = set_value(text, "lan", "create", False)
    return text


def units(plan):
    """Draft root-installable units using only validated names and simple paths."""
    tap_dependency = ("Requires=" + plan.tap_service + "\nAfter=" + plan.tap_service + "\n") if plan.tap else ""
    vm_unit = (
        "[Unit]\nDescription=Solstice AS/400 " + plan.name + "\n"
        "Wants=network-online.target\nAfter=network-online.target\n" + tap_dependency +
        "\n[Service]\nType=simple\nUser=" + plan.username + "\nGroup=" + plan.group +
        "\nWorkingDirectory=" + plan.target + "\nEnvironment=HOME=" + plan.home +
        "\nExecStart=" + plan.executable + " boot " + plan.target + " --ipl A --keyswitch N --lan-trace quiet"
        "\nRestart=no\nTimeoutStopSec=30\n\n[Install]\nWantedBy=multi-user.target\n")
    result = {plan.service: vm_unit}
    if plan.tap:
        # Fail closed if the TAP already exists. No address flushing, physical
        # NIC changes or deletion of a possibly active TAP.
        result[plan.tap_service] = (
            "[Unit]\nDescription=Dedicated Solstice TAP " + plan.tap +
            "\nWants=network-online.target\nAfter=network-online.target systemd-networkd.service\n"
            "\n[Service]\nType=oneshot\nRemainAfterExit=yes\n"
            "ExecStartPre=/usr/bin/test -d /sys/class/net/" + plan.bridge + "/bridge\n"
            "ExecStart=" + plan.ip + " tuntap add dev " + plan.tap + " mode tap user " + plan.username + "\n"
            "ExecStart=" + plan.ip + " link set dev " + plan.tap + " master " + plan.bridge + "\n"
            "ExecStart=" + plan.ip + " link set dev " + plan.tap + " up\n"
            "\n[Install]\nWantedBy=multi-user.target\n")
    return result


REMOTE = r'''
import ctypes, hashlib, json, os, pwd, re, shutil, socket, stat, subprocess, sys, tomllib
from pathlib import Path
d = json.load(sys.stdin)
root = Path(d["root"])
target = root / d["name"]
stage = root / (".publish-" + d["token"])
vm = stage / "vm"
def fail(message):
    raise ValueError(message)
def digest(path):
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()
def exists(path):
    return path.exists() or path.is_symlink()
def endpoints(config):
    ports = []
    for group in ("station", "twinax_station", "work_station"):
        for item in config.get(group, {}).values():
            if "port" in item:
                ports.append(item["port"])
    if "control_port" in config.get("listen", {}):
        ports.append(config["listen"]["control_port"])
    line = config.get("mfiop", {}).get("line", "").split()
    if line and line[0] == "listen":
        ports.append(int(line[1].rsplit(":", 1)[1]))
    return ports
def check():
    if root.resolve() != root or not root.is_dir() or not os.access(root, os.W_OK | os.X_OK):
        fail("Remote root changed or is not writable")
    if exists(target):
        fail("Remote destination already exists")
    if os.getuid() != d["uid"] or pwd.getpwuid(os.getuid()).pw_name != d["username"]:
        fail("Remote SSH user changed")
    exe = Path(d["executable"])
    if not exe.is_file() or not os.access(exe, os.X_OK) or digest(exe) != d["remote_sha256"]:
        fail("Remote emulator changed since review")
    for path in root.iterdir():
        if path.name.startswith(".") or path.is_symlink() or not path.is_dir():
            continue
        chassis = path / "chassis.toml"
        if not chassis.is_file():
            continue
        if chassis.is_symlink():
            fail("Cannot verify remote inventory: symbolic link chassis")
        with chassis.open("rb") as f:
            cfg = tomllib.load(f)
        if set(endpoints(cfg)) & set(d["ports"]):
            fail("Remote configured TCP port collision: " + path.name)
        if d["tap"] and cfg.get("lan", {}).get("tap") == d["tap"]:
            fail("Remote configured TAP collision: " + path.name)
    listening = subprocess.run(["ss", "-H", "-ltn"], capture_output=True, text=True, check=True, timeout=10)
    for line in listening.stdout.splitlines():
        fields = line.split()
        if len(fields) >= 4:
            port = re.search(r":(\d+)$", fields[3])
            if port and int(port.group(1)) in d["ports"]:
                fail("Remote listener port collision: " + port.group(1))
    if d["tap"]:
        if exists(Path("/sys/class/net") / d["tap"]):
            fail("Remote TAP already exists")
        bridge = Path("/sys/class/net") / d["bridge"]
        if not (bridge / "bridge").is_dir() or not int((bridge / "flags").read_text().strip(), 0) & 1:
            fail("Remote bridge no longer exists or is down")
    for name in d["units"]:
        result = subprocess.run(["systemctl", "show", "--property=LoadState", "--value", name],
                                capture_output=True, text=True, timeout=10)
        if result.stdout.strip() != "not-found":
            fail("Remote service exists or cannot be checked: " + name)
def manifest():
    rows = {}
    for folder, dirs, files in os.walk(vm, followlinks=False):
        here = Path(folder)
        for name in dirs + files:
            p = here / name
            rel = p.relative_to(vm).as_posix()
            st = p.lstat()
            if stat.S_ISLNK(st.st_mode):
                link = os.readlink(p)
                if Path(link).is_absolute() or not p.resolve().is_relative_to(vm):
                    fail("Unsafe copied link: " + rel)
                rows[rel] = {"link": link}
            elif stat.S_ISREG(st.st_mode):
                rows[rel] = {"size": st.st_size, "sha256": digest(p)}
            elif stat.S_ISDIR(st.st_mode):
                rows[rel] = {"directory": True}
            else:
                fail("Special copied file: " + rel)
    return rows
def move():
    fn = ctypes.CDLL(None, use_errno=True).renameat2
    fn.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
    fn.restype = ctypes.c_int
    if fn(-100, os.fsencode(vm), -100, os.fsencode(target), 1):
        errno = ctypes.get_errno()
        raise OSError(errno, os.strerror(errno), str(target))
try:
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}", d["name"]) or not re.fullmatch(r"[0-9a-f]{32}", d["token"]):
        fail("Invalid deployment identifier")
    check()
    if sys.argv[1] == "prepare":
        if shutil.disk_usage(root).free < d["logical_bytes"]:
            fail("Insufficient disk space for conservative logical-size estimate")
        stage.mkdir(mode=0o700)
        vm.mkdir(mode=0o700)
        print(json.dumps({"stage": str(vm)}))
    elif sys.argv[1] == "finalize":
        for path in (stage, vm):
            info = path.lstat()
            if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
                fail("Unsafe staging directory")
        if manifest() != d["manifest"]:
            fail("Transferred file manifest differs; no VM published")
        # Replace the verified regular file in staging, even if the original
        # was read-only. Never follow a symbolic link or modify source permissions.
        def write_new(path, text):
            temp = path.with_name("." + path.name + ".publish-new")
            with temp.open("x", encoding="utf-8") as f:
                f.write(text)
            os.replace(temp, path)
        write_new(vm / "chassis.toml", d["chassis"])
        cfg = tomllib.loads(d["chassis"])
        if sorted(endpoints(cfg)) != sorted(d["ports"]):
            fail("Final chassis ports differ from reviewed mapping")
        result = subprocess.run([d["executable"], "config", "--config", str(vm / "chassis.toml")],
                                cwd=vm, capture_output=True, text=True, timeout=60)
        if result.returncode:
            fail("Remote Solstice rejected chassis: " + (result.stderr or result.stdout)[-4000:])
        write_new(vm / "vm-lineage.json", json.dumps(d["lineage"], indent=2) + "\n")
        drafts = vm / ".launcher-deployment"
        drafts.mkdir(mode=0o700)
        for name, contents in d["units"].items():
            if not re.fullmatch(r"solstice-[A-Za-z0-9._-]+\.service", name):
                fail("Invalid unit filename")
            (drafts / name).write_text(contents, encoding="utf-8")
        record = {k: v for k, v in d.items() if k not in ("units", "chassis", "lineage")}
        record.update(final_chassis_sha256=digest(vm / "chassis.toml"), service_installed=False)
        (drafts / "manifest.json").write_text(json.dumps(record, indent=2) + "\n")
        check()
        move()
        stage.rmdir()
        print(json.dumps({"target": str(target), "drafts": str(target / ".launcher-deployment"),
                          "services": sorted(d["units"]), "installed": False}))
    else:
        fail("Unknown publish operation")
except Exception as exc:
    print(str(exc), file=sys.stderr)
    sys.exit(1)
'''


def request(profile, mode, data, timeout=120):
    conn = Connection(profile.host, profile.ssh_port)
    command = conn.ssh() + [conn.host, shlex.join(["python3", "-c", REMOTE, mode])]
    result = subprocess.run(command, input=json.dumps(data), capture_output=True,
                            text=True, timeout=timeout)
    if result.returncode:
        raise RuntimeError(result.stderr.strip() or "Remote publish operation failed")
    return json.loads(result.stdout)


def rsync_command(plan, stage):
    conn = Connection(plan.profile.host, plan.profile.ssh_port)
    return ["rsync", "-rtlp", "--sparse", "--partial", "--protect-args", "--safe-links",
            "--no-specials", "--no-devices", "--chmod=D0700", "--info=progress2", "--outbuf=L",
            *["--exclude=/" + name for name in EXCLUDED],
            "-e", shlex.join(conn.ssh()), "--", str(plan.source) + "/", conn.host + ":" + stage + "/"]


def publish(plan, progress=lambda value: None):
    if not sys.platform.startswith("linux") or not shutil.which("rsync") or not shutil.which("ssh"):
        raise ValueError("Publishing requires Linux, OpenSSH and rsync locally")
    fresh = hosts.probe(plan.profile)
    if make_plan(plan.source, plan.profile, fresh, plan.name, plan.ports[0].new, plan.tap,
                 plan.listen_all, plan.local_build) != plan:
        raise ValueError("Deployment plan changed; review it again")
    token = uuid4().hex
    stage = plan.root.rstrip("/") + "/.publish-" + token + "/vm"
    chassis = chassis_text(plan)
    data = {"root": plan.root, "name": plan.name, "token": token,
            "uid": plan.uid, "username": plan.username, "executable": plan.executable,
            "remote_sha256": plan.remote_sha256, "remote_version": plan.remote_version,
            "source_build": plan.local_build, "source_name": plan.source.name,
            "ports": hw.listener_ports(tomllib.loads(chassis)), "tap": plan.tap, "bridge": plan.bridge,
            "units": units(plan), "chassis": chassis}
    try:
        with local.source_lock(plan.source):
            info = plan.source.stat()
            if (info.st_dev, info.st_ino) != plan.source_identity or (plan.source / "chassis.toml").read_bytes() != plan.source_chassis:
                raise ValueError("Source changed before transfer")
            progress("Hashing source VM files (source remains locked)…")
            rows = manifest(plan.source, EXCLUDED)
            data["manifest"] = rows
            data["logical_bytes"] = sum(x.get("size", 0) for x in rows.values())
            original = lineage.read(plan.source) or {}
            new = lineage.record(plan.name, "published VM")
            new.update(parent_id=original.get("id"), parent_name=original.get("name") or plan.source.name,
                       notes=original.get("notes", ""), published_from={"name": plan.source.name,
                       "id": original.get("id"), "host": os.uname().nodename},
                       published_at=datetime.now(timezone.utc).isoformat(),
                       evidence="Launcher verified SSH publication")
            for field in ("target_os400_release", "disk_provenance", "hardware_template", "component_provenance", "qa_run"):
                if field in original:
                    new[field] = original[field]
            data["lineage"] = new
            progress("Preparing private remote staging directory…")
            prepared = request(plan.profile, "prepare", {k: v for k, v in data.items() if k not in ("manifest", "chassis", "lineage")})
            if prepared.get("stage") != stage:
                raise RuntimeError("Unexpected remote staging path")
            progress("Transferring sparse VM files over SSH…")
            with subprocess.Popen(rsync_command(plan, stage), stdout=subprocess.PIPE,
                                  stderr=subprocess.STDOUT, text=True, errors="replace", bufsize=1) as proc:
                tail = []
                for line in proc.stdout:
                    if line.strip():
                        tail = (tail + [line.strip()])[-10:]
                        progress(line.strip()[:300])
                if proc.wait():
                    raise RuntimeError("rsync failed: " + "\n".join(tail))
            progress("Rechecking source manifest…")
            if manifest(plan.source, EXCLUDED) != rows:
                raise ValueError("Source files changed during transfer")
        progress("Verifying remote checksums and validating chassis…")
        return request(plan.profile, "finalize", data, timeout=7200)
    except Exception as exc:
        raise RuntimeError(f"Publication not confirmed. Inspect {stage} and {plan.target} on {plan.profile.host}. "
                           f"No services were installed or started; source was retained. {exc}") from exc
