"""Read-only SSH import from a stopped Linux Solstice VM.

Only the remote Python standard library and rsync are required. SSH uses the
user's existing OpenSSH configuration, known_hosts and key/agent; no password
is captured or stored. The remote rsync sender runs under the source lock.
"""
from dataclasses import dataclass
from pathlib import Path
import base64
import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tomllib

import solstice_import as local
import solstice_launcher as core


REMOTE = r'''
import base64, contextlib, fcntl, hashlib, json, os, re, stat, subprocess, sys
from pathlib import Path

def regular(path):
    return not path.is_symlink() and path.is_file()

@contextlib.contextmanager
def guard(path):
    lock = path / ".lock"
    if lock.is_symlink() or (lock.exists() and not regular(lock)):
        raise ValueError("Invalid source lock")
    if not lock.exists():
        yield
        if lock.exists() or lock.is_symlink():
            raise ValueError("Source was started during transfer")
        return
    fd = os.open(str(lock), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise ValueError("Invalid source lock")
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError("Source VM is running; shut it down first")
        if not os.path.samestat(info, lock.lstat()):
            raise ValueError("Source lock changed")
        yield
        if not os.path.samestat(info, lock.lstat()):
            raise ValueError("Source lock changed")
    finally:
        os.close(fd)

def snapshot(path):
    if not regular(path / "chassis.toml"):
        raise ValueError("Missing regular chassis.toml")
    for line in Path("/proc/self/mountinfo").read_text().splitlines():
        mount = Path(re.sub(r"\\([0-7]{3})", lambda m: chr(int(m[1], 8)), line.split()[4]))
        if mount != path and path in mount.parents:
            raise ValueError("Nested mount point: " + str(mount))
    digest = hashlib.sha256()
    total = 0
    for directory, dirs, files in os.walk(str(path), followlinks=False):
        dirs.sort()
        for name in sorted(dirs + files):
            item = Path(directory) / name
            rel = str(item.relative_to(path))
            if rel == ".lock":
                continue
            st = item.lstat()
            link = None
            if stat.S_ISLNK(st.st_mode):
                link = os.readlink(str(item))
                if os.path.isabs(link) or path not in item.resolve().parents and item.resolve() != path:
                    raise ValueError("External symbolic link: " + rel)
            elif stat.S_ISREG(st.st_mode):
                total += st.st_size
            elif not stat.S_ISDIR(st.st_mode):
                raise ValueError("Special file: " + rel)
            digest.update(json.dumps([rel, st.st_dev, st.st_ino, st.st_mode, st.st_size,
                                      st.st_mtime_ns, st.st_ctime_ns, link]).encode() + b"\n")
    def small(name):
        p = path / name
        if not p.exists() and not p.is_symlink():
            return None
        if not regular(p) or p.stat().st_size > 4*1024*1024:
            raise ValueError("Invalid metadata: " + name)
        return base64.b64encode(p.read_bytes()).decode()
    st = path.stat()
    return dict(path=str(path), identity=[st.st_dev, st.st_ino],
                fingerprint=digest.hexdigest(), bytes=total,
                chassis=small("chassis.toml"), lineage=small("vm-lineage.json"),
                protected=(path / ".solstice-template").exists() or (path / ".solstice-template").is_symlink())

def archive_records():
    # Archive is host-local launcher metadata, keyed by resolved VM path.
    config = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    settings = config / "solstice-launcher" / "settings.json"
    try:
        data = json.loads(settings.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or not isinstance(data.get("archived_vms", {}), dict):
            raise ValueError("Invalid archive metadata")
        return data.get("archived_vms", {}), ""
    except (OSError, ValueError) as exc:
        return None, "Remote archive status unavailable (" + str(settings) + "): " + str(exc)

def main():
    mode, raw = sys.argv[1:3]
    path = Path(raw).expanduser().resolve(strict=True)
    if mode == "list":
        archived, warning = archive_records()
        rows = []
        for p in sorted(path.iterdir()):
            if p.is_symlink() or p.name.startswith(".") or not p.is_dir() or not regular(p / "chassis.toml"):
                continue
            try:
                with guard(p):
                    state = "stopped"
            except (OSError, ValueError):
                state = "running or unavailable"
            rows.append([p.name, str(p), state, None if archived is None else str(p.resolve()) in archived])
        print(json.dumps({"rows": rows, "warning": warning}))
    elif mode == "inspect":
        with guard(path):
            data = snapshot(path)
        print(json.dumps(data))
    elif mode == "send":
        expected = sys.argv[3]
        args = sys.argv[4:]
        if "--server" not in args or "--sender" not in args:
            raise ValueError("Only read-only rsync sender mode is supported")
        with guard(path):
            if snapshot(path)["fingerprint"] != expected:
                raise ValueError("Source changed; inspect again")
            rc = subprocess.call(["rsync"] + args)
            if rc:
                return rc
            if snapshot(path)["fingerprint"] != expected:
                raise ValueError("Source changed during transfer")
    else:
        raise ValueError("Unknown remote operation")
    return 0

try:
    sys.exit(main())
except Exception as exc:
    print("Solstice SSH import: " + str(exc), file=sys.stderr)
    sys.exit(1)
'''


@dataclass(frozen=True)
class Connection:
    host: str
    port: int = 22

    def __post_init__(self):
        # An OpenSSH alias or user@host; no options, shell syntax or passwords.
        if not re.fullmatch(r"(?:[A-Za-z0-9_][A-Za-z0-9_.-]*@)?[A-Za-z0-9_][A-Za-z0-9_.-]*", self.host):
            raise ValueError("Enter an SSH host alias or user@hostname")
        if type(self.port) is not int or not 1 <= self.port <= 65535:
            raise ValueError("Invalid SSH port")

    def ssh(self):
        return ["ssh", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes",
                "-o", "ConnectTimeout=10", "-o", "ServerAliveInterval=15",
                "-o", "ServerAliveCountMax=3", "-p", str(self.port)]

    def command(self, mode, path, *args):
        return self.ssh() + [self.host, remote_command(mode, path, *args)]


def remote_command(mode, path, *args):
    return shlex.join(["python3", "-c", REMOTE, mode, str(path), *args])


def request(connection, mode, path):
    if not shutil.which("ssh"):
        raise ValueError("Install OpenSSH client")
    result = subprocess.run(connection.command(mode, path), capture_output=True,
                            text=True, timeout=60)
    if result.returncode:
        raise ValueError("SSH request failed: " + (result.stderr.strip() or str(result.returncode)))
    return json.loads(result.stdout)


def browse(connection, directory):
    return request(connection, "list", directory)


def inspect(connection, path):
    return request(connection, "inspect", path)


def make_plan(snapshot, root, name, console_port=None):
    root = Path(root).resolve(strict=True)
    if not root.is_dir() or not core.NAME_PATTERN.fullmatch(name):
        raise ValueError("Invalid destination name or VM root")
    target = root / name
    if target.exists() or target.is_symlink():
        raise FileExistsError("Destination already exists: " + str(target))
    chassis = base64.b64decode(snapshot["chassis"], validate=True)
    cfg = tomllib.loads(chassis.decode())
    if not isinstance(cfg.get("machine"), dict):
        raise ValueError("Missing [machine] chassis declaration")
    raw = snapshot.get("lineage")
    data = json.loads(base64.b64decode(raw, validate=True)) if raw else {}
    return local.Plan(Path(snapshot["path"]), target, tuple(snapshot["identity"]),
                      chassis, local.map_ports(cfg, root, console_port),
                      str(cfg["machine"].get("model", "Unknown")),
                      str(data.get("target_os400_release") or ""),
                      bool(snapshot["protected"]), str(cfg.get("lan", {}).get("tap") or ""))


def rsync_command(connection, snapshot, staged):
    return ["rsync", "-rtlp", "--sparse", "--partial", "--checksum", "--protect-args",
            "--safe-links", "--no-specials", "--no-devices", "--exclude=/.lock", "--delete",
            "--info=progress2", "--outbuf=L", "-e", shlex.join(connection.ssh()),
            "--rsync-path=" + remote_command("send", snapshot["path"], snapshot["fingerprint"]),
            "--", connection.host + ":" + snapshot["path"].rstrip("/") + "/", str(staged) + "/"]


def import_remote(connection, snapshot, plan, progress=lambda value: None):
    """Resume the same unchanged snapshot into a private hidden directory."""
    if not sys.platform.startswith("linux"):
        raise ValueError("SSH import currently requires a Linux destination")
    import fcntl
    if not shutil.which("rsync") or not shutil.which("ssh"):
        raise ValueError("Install openssh-client and rsync on this computer")
    if inspect(connection, snapshot["path"]) != snapshot:
        raise ValueError("Remote VM changed since inspection; browse again")
    if make_plan(snapshot, plan.target.parent, plan.target.name,
                 local.planned_console_port(plan)) != plan:
        raise ValueError("Destination or listener mapping changed; review again")
    identity = json.dumps([connection.host, connection.port, snapshot, str(plan.target)], sort_keys=True)
    token = hashlib.sha256(identity.encode()).hexdigest()[:20]
    staging = plan.target.parent / ("." + plan.target.name + ".ssh-import-" + token)
    staging.mkdir(mode=0o700, exist_ok=True)
    st = staging.lstat()
    if staging.is_symlink() or not staging.is_dir() or st.st_uid != os.getuid() or st.st_mode & 0o077:
        raise ValueError("Unsafe SSH staging directory: " + str(staging))
    fd = os.open(staging / "transfer.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    try:
        import stat
        lock_info = os.fstat(fd)
        if not stat.S_ISREG(lock_info.st_mode) or lock_info.st_nlink != 1:
            raise ValueError("Invalid transfer lock")
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        staged = staging / "vm"
        staged.mkdir(exist_ok=True)
        if staged.is_symlink() or not staged.is_dir():
            raise ValueError("Unsafe staging VM")
        local.check_tree(staged)
        progress("Transferring VM over SSH (resuming any matching partial copy)…")
        with subprocess.Popen(rsync_command(connection, snapshot, staged), stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, text=True, errors="replace", bufsize=1) as proc:
            tail = []
            for line in proc.stdout:
                line = line.strip()
                if line:
                    tail = (tail + [line])[-10:]
                    progress(line[:300])
            if proc.wait():
                raise RuntimeError("rsync failed: " + "\n".join(tail))
        progress("Verifying source snapshot and validating imported VM…")
        if inspect(connection, snapshot["path"]) != snapshot:
            raise ValueError("Remote VM changed during transfer; copy not published")
        local.finish_import(staged, plan, remote_host=connection.host + ":" + str(connection.port))
        (staging / "transfer.lock").unlink()
        staging.rmdir()
        return plan.target
    except Exception as exc:
        raise RuntimeError(f"SSH import incomplete. Partial files retained at {staging}; "
                           f"retry the same unchanged source and destination to resume: {exc}") from exc
    finally:
        os.close(fd)
