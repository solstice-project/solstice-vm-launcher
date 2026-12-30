#!/usr/bin/env python3
"""Manage removable Solstice tape images without stopping running AS/400 VMs.

The emulator owns tape reads and writes.  This program creates only empty images,
uses ``solstice media --tape`` for changes, and never edits a running VM's files.
Requires Python 3.11+ and the existing solstice_launcher.py alongside this file.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import datetime
import os
from pathlib import Path
import re
import struct
import subprocess
import sys

try:
    import fcntl  # Solstice uses flock for machine locks on Linux and macOS.
except ImportError:  # pragma: no cover - Windows cannot use the Unix lock probe.
    fcntl = None

import solstice_launcher as launcher


NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,99}\.tap\Z", re.IGNORECASE)
TAPE_LINE = re.compile(r"^in the tape unit: (.+?) \(volume (.*?)\)$", re.MULTILINE)
NO_TAPE_LINE = "in the tape unit: no cartridge"


@dataclass(frozen=True)
class Tape:
    path: Path
    size: int
    volume: str


@dataclass(frozen=True)
class VM:
    path: Path
    port: int | None
    state: str
    tape_device: bool
    mounted: Path | None = None
    volume: str = ""
    issue: str = ""


def machine_state(vm: Path) -> str:
    """Use Solstice's actual .lock, not its persisted sessions/current pointer.

    A stale PID or a remembered launcher session is not evidence of a running VM.
    If the lock cannot be reliably inspected, fail closed ("unknown").
    """
    lock = vm / ".lock"
    if not lock.is_file():
        return "stopped"
    if fcntl is None:
        return "unknown"
    try:
        with lock.open("rb+") as handle:
            try:
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return "running"
            else:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
                return "stopped"
    except OSError:
        return "unknown"


def run_media(solstice: str, vm: Path, operation: str, tape: Path | None = None) -> str:
    """Call Solstice without a shell and require an acknowledged media operation."""
    if operation not in {"load", "eject", "status"}:
        raise ValueError(f"Invalid tape operation: {operation}")
    if operation == "load" and tape is None:
        raise ValueError("Loading a tape requires a filename")
    if operation != "load" and tape is not None:
        raise ValueError(f"{operation} takes no tape filename")
    if not solstice:
        raise ValueError("Solstice executable is not configured; use launcher Settings")
    command = [solstice, "media", str(vm.resolve()), "--tape", operation]
    if tape is not None:
        command.append(str(tape.resolve()))
    try:
        result = subprocess.run(command, capture_output=True, text=True,
                                timeout=45, check=False)
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(f"Solstice did not acknowledge {operation} within 45 seconds") from exc
    if result.returncode:
        reason = (result.stderr or result.stdout).strip()
        raise RuntimeError(f"Solstice rejected {operation}: {reason or f'exit {result.returncode}'}")
    return result.stdout.strip()


def run_optical(solstice: str, vm: Path, operation: str, image: Path | None = None) -> str:
    """Use the live optical control interface, never modify chassis or storage."""
    if operation not in {"load", "eject", "status"} or (operation == "load") != (image is not None):
        raise ValueError("Invalid optical operation or filename")
    if machine_state(vm) != "running" or not solstice:
        raise ValueError("Optical operations require a confirmed running VM and verified executable")
    if not launcher.read_chassis(vm).get("optical", {}).get("type"):
        raise ValueError("No configured optical drive")
    if operation != "status":
        launcher.require_mutable(vm)
    command = [solstice, "media", str(vm.resolve()), operation]
    if image is not None:
        image = image.expanduser().resolve(strict=True)
        if not image.is_file() or not image.name.lower().endswith((".iso", ".iso.gz", ".iso.bz2", ".udf", ".udf.gz", ".udf.bz2")):
            raise ValueError("Choose an existing ISO or UDF optical image")
        command.append(str(image))
    result = subprocess.run(command, capture_output=True, text=True, timeout=45)
    if result.returncode:
        raise RuntimeError("Solstice rejected optical operation: " + (result.stderr or result.stdout).strip())
    return result.stdout.strip()


@dataclass(frozen=True)
class OpticalStatus:
    path: str | None
    volume: str = ""
    line: str = ""


def parse_optical_status(output: str) -> OpticalStatus:
    """Use the named source for compressed images, not the private cache path."""
    for line in output.splitlines():
        if line == "in the drive: no media":
            return OpticalStatus(None, line=line)
        match = re.fullmatch(r"in the drive: (.+) \(volume (.*?), \d+ blocks, since step \d+\)(.*)", line)
        if match:
            path, volume, origin = match.groups()
            for prefix in ("  decompressed from ", "  fetched from "):
                if origin.startswith(prefix):
                    path = origin[len(prefix):]
                    break
            return OpticalStatus(path, volume, line)
    raise ValueError("Solstice did not report a recognized optical drive status")


@dataclass(frozen=True)
class DriveStatus:
    state: str
    executable: str
    tape: VM | None
    optical: OpticalStatus | None
    optical_issue: str = ""
    session: str = ""


def current_media_session(vm):
    try:
        return str((vm / "sessions/current").resolve(strict=True))
    except OSError:
        return ""


def live_drives(settings, vm):
    """Read only the live session. Never present a stopped VM's last media as mounted."""
    cfg = launcher.read_chassis(vm)
    state = machine_state(vm)
    session = current_media_session(vm) if state == "running" else ""
    exe = running_executable(settings, vm) if state == "running" else ""
    tape = inspect_vm(vm, exe) if cfg.get("tape", {}).get("type") else None
    optical, issue = None, ""
    if cfg.get("optical", {}).get("type") and state == "running":
        try:
            optical = parse_optical_status(run_optical(exe, vm, "status"))
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
            issue = str(exc)
    if state == "running" and (machine_state(vm) != "running" or current_media_session(vm) != session):
        raise ValueError("Running session changed during media inspection; retry.")
    return DriveStatus(state, exe, tape, optical, issue, session)


def verify_optical_change(status, operation, path=None):
    """Do not report success from the control acknowledgement alone."""
    if status is None:
        raise RuntimeError("Optical operation acknowledged, but status is unavailable.")
    if operation == "eject" and status.path is not None:
        raise RuntimeError("Optical eject not confirmed by current status.")
    if operation == "load" and (not status.path or
            Path(status.path).resolve() != Path(path).resolve()):
        raise RuntimeError("Optical load not confirmed by current status.")


def stage_startup_media(settings_path, vm, kind, operation, image=None):
    """Remember an image for the next IPL without contacting the emulator."""
    if kind not in ("Tape", "Optical") or operation not in ("load", "eject"):
        raise ValueError("Invalid startup media operation")
    launcher.require_mutable(vm)
    if machine_state(vm) != "stopped":
        raise ValueError("VM is no longer confirmed stopped; refresh media status.")
    cfg = launcher.read_chassis(vm)
    if not cfg.get(kind.lower(), {}).get("type"):
        raise ValueError("No configured drive")
    settings = launcher.load_settings(settings_path)
    key = "tape" if kind == "Tape" else "cdrom"
    path = ""
    if operation == "load":
        if not image:
            raise ValueError("Select an image")
        candidate = Path(image).expanduser().resolve(strict=True)
        if not candidate.is_file():
            raise ValueError("Select an existing media image")
        if kind == "Tape":
            root = Path(settings["media_root"]).expanduser().resolve()
            if candidate.suffix.lower() != ".tap" or not candidate.is_relative_to(root):
                raise ValueError("Select a .tap image inside the configured media directory")
        elif not candidate.name.lower().endswith((".iso", ".iso.gz", ".iso.bz2", ".udf", ".udf.gz", ".udf.bz2")):
            raise ValueError("Choose an existing ISO or UDF optical image")
        path = str(candidate)
    defaults = settings.setdefault("boot", {}).setdefault(str(vm.resolve()), {})
    defaults[key] = path
    if path:
        defaults["d_source"] = kind
    elif defaults.get("d_source") == kind:
        defaults.pop("d_source", None)
    if machine_state(vm) != "stopped":
        raise ValueError("VM started during media selection; refresh media status.")
    launcher.save_settings(settings_path, settings)
    return settings


def adjacent_volume(paths, mounted, direction):
    """No filename-based ordering or automatic wraparound."""
    if direction not in (-1, 1) or not mounted or paths.count(mounted) != 1:
        return None
    index = paths.index(mounted) + direction
    return paths[index] if 0 <= index < len(paths) else None


def parse_tape_status(output: str) -> tuple[Path | None, str]:
    if NO_TAPE_LINE in output:
        return None, ""
    match = TAPE_LINE.search(output)
    if match:
        return Path(match.group(1)).resolve(), match.group(2)
    raise ValueError("Solstice did not report its tape-unit status")


def inspect_vm(vm: Path, solstice: str) -> VM:
    try:
        chassis = launcher.read_chassis(vm)
        tape_device = bool(chassis.get("tape", {}).get("type"))
        port = launcher.console_port(chassis)
    except (OSError, ValueError) as exc:
        return VM(vm, None, "unknown", False, issue=f"Invalid chassis: {exc}")
    state = machine_state(vm)
    if state != "running" or not tape_device:
        return VM(vm, port, state, tape_device)
    try:
        mounted, volume = parse_tape_status(run_media(solstice, vm, "status"))
        return VM(vm, port, state, tape_device, mounted, volume)
    except (OSError, ValueError, RuntimeError) as exc:
        return VM(vm, port, state, tape_device, issue=str(exc))


def process_executable(pid, vm, allowed, proc_root=Path("/proc"), *, panel=False):
    """Identify a VM process by NUL-separated argv and executable identity."""
    if not isinstance(pid, int) or pid <= 0:
        return ""
    try:
        proc = proc_root / str(pid)
        cwd = (proc / "cwd").resolve(strict=True)
        executable = (proc / "exe").resolve(strict=True)
        if executable not in allowed or not executable.is_file():
            return ""
        if not os.path.samestat((proc / "exe").stat(), executable.stat()):
            return ""
        args = (proc / "cmdline").read_bytes().split(b"\x00")
        verb = args[1]
        if verb != b"boot" and not (panel and verb in (b"plugin", b"pluginpanel")):
            return ""
        index = 3 if verb == b"pluginpanel" and args[2] == b"--boot" else 2
        target = Path(os.fsdecode(args[index]))
        if (cwd / target).resolve() != vm.resolve():
            return ""
        return str(executable)
    except (OSError, ValueError, IndexError):
        return ""


def _darwin_argv(data):
    """Decode KERN_PROCARGS2: argc, executable path, padding, argv, environment."""
    if len(data) < 4:
        return []
    argc = struct.unpack_from("=i", data)[0]
    if not 2 <= argc <= len(data):
        return []
    _, separator, rest = data[4:].partition(b"\x00")
    if not separator:
        return []
    fields = rest.lstrip(b"\x00").split(b"\x00", argc)
    # Require a terminator for every argument and never consume environment
    # entries beyond argc. Paths containing spaces remain single arguments.
    return fields[:argc] if len(fields) == argc + 1 else []


def _darwin_process_path(pid):
    """Get the kernel-reported executable path, not the display name in ps."""
    import ctypes
    try:
        proc = ctypes.CDLL("/usr/lib/libproc.dylib", use_errno=True)
        proc.proc_pidpath.argtypes = [ctypes.c_int, ctypes.c_void_p, ctypes.c_uint32]
        proc.proc_pidpath.restype = ctypes.c_int
        buf = ctypes.create_string_buffer(4096)  # PROC_PIDPATHINFO_MAXSIZE
        if proc.proc_pidpath(pid, buf, len(buf)) > 0 and buf.value:
            return Path(os.fsdecode(buf.value)).resolve(strict=True)
    except (OSError, AttributeError, ValueError, RuntimeError):
        pass
    return None


def _darwin_process_argv(pid):
    """Get exact arguments from XNU; fail closed if the OS denies access."""
    import ctypes
    try:
        libc = ctypes.CDLL(None, use_errno=True)
        sysctl = libc.sysctl
        sysctl.argtypes = [ctypes.POINTER(ctypes.c_int), ctypes.c_uint,
                           ctypes.c_void_p, ctypes.POINTER(ctypes.c_size_t),
                           ctypes.c_void_p, ctypes.c_size_t]
        sysctl.restype = ctypes.c_int
        # CTL_KERN, KERN_PROCARGS2, PID (XNU sys/sysctl.h).
        mib = (ctypes.c_int * 3)(1, 49, pid)
        size = ctypes.c_size_t()
        if sysctl(mib, len(mib), None, ctypes.byref(size), None, 0) != 0:
            return []
        if not 4 <= size.value <= 4 * 1024 * 1024:
            return []
        buf = ctypes.create_string_buffer(size.value)
        if sysctl(mib, len(mib), buf, ctypes.byref(size), None, 0) != 0:
            return []
        return _darwin_argv(buf.raw[:size.value])
    except (OSError, AttributeError, ValueError, OverflowError):
        return []


def darwin_process_executable(pid, vm, allowed, *, panel=False):
    """Verify a macOS boot process from its kernel path and unambiguous argv."""
    if type(pid) is not int or not 0 < pid <= 2**31 - 1:
        return ""
    try:
        executable = _darwin_process_path(pid)
        if executable not in allowed or not executable.is_file():
            return ""
        args = _darwin_process_argv(pid)
        verb = args[1]
        if verb != b"boot" and not (panel and verb in (b"plugin", b"pluginpanel")):
            return ""
        index = 3 if verb == b"pluginpanel" and args[2] == b"--boot" else 2
        target = Path(os.fsdecode(args[index]))
        # Launcher boots always pass an absolute VM directory. Do not guess
        # another process's cwd for terminal launches with relative arguments.
        if not target.is_absolute() or target.resolve(strict=True) != vm.resolve():
            return ""
        if _darwin_process_path(pid) != executable:
            return ""
        return str(executable)
    except (OSError, ValueError, IndexError, RuntimeError):
        return ""


def _darwin_pids():
    try:
        result = subprocess.run(["/bin/ps", "-axo", "pid="], capture_output=True,
                                text=True, check=True, timeout=5)
        return [int(line.strip()) for line in result.stdout.splitlines()
                if line.strip().isdecimal()]
    except (OSError, subprocess.SubprocessError):
        return []


def _darwin_running_executable(settings, vm, *, panel=False):
    """Use recorded launches first; otherwise discover a unique registered boot."""
    import shutil
    if machine_state(vm) != "running":
        return ""
    for session in reversed(settings.get("sessions", [])):
        if session.get("vm") != str(vm) or not session.get("executable"):
            continue
        executable = Path(session["executable"]).expanduser().resolve()
        match = darwin_process_executable(session.get("pid"), vm, {executable}, panel=panel)
        if match:
            return match if machine_state(vm) == "running" else ""
    preference = settings.get("vm_builds", {}).get(str(vm), {})
    paths = [settings.get("solstice"), *settings.get("builds", {}).values()]
    if isinstance(preference, dict):
        paths.append(preference.get("executable"))
    allowed = {Path(shutil.which(p) or p).expanduser().resolve()
               for p in paths if isinstance(p, str) and p}
    if not allowed:
        return ""
    matches = [match for pid in _darwin_pids()
               if (match := darwin_process_executable(pid, vm, allowed, panel=panel))]
    return matches[0] if len(matches) == 1 and machine_state(vm) == "running" else ""


def running_executable(settings: dict, vm: Path, *, panel=False) -> str:
    vm = Path(vm).resolve()
    if sys.platform == "darwin":
        return _darwin_running_executable(settings, vm, panel=panel)
    if not sys.platform.startswith("linux"):
        return "" if settings.get("builds") or settings.get("vm_builds") else settings.get("solstice", "")
    # Verify recorded processes first. A PID alone is not enough.
    for session in reversed(settings.get("sessions", [])):
        if session.get("vm") != str(vm) or not session.get("executable"):
            continue
        executable = Path(session["executable"]).resolve()
        match = process_executable(session.get("pid"), vm, {executable}, panel=panel)
        if match:
            return match
    # A VM may have been launched from a terminal or another launcher instance.
    # Only consider executables explicitly registered in our settings.
    import shutil
    allowed = {Path(shutil.which(p) or p).expanduser().resolve()
               for p in [settings.get("solstice"), *settings.get("builds", {}).values()]
               if isinstance(p, str) and p}
    if not allowed or machine_state(vm) != "running":
        return ""
    matches = []
    try:
        for proc in Path("/proc").iterdir():
            if proc.name.isdecimal():
                match = process_executable(int(proc.name), vm, allowed, panel=panel)
                if match:
                    matches.append(match)
    except OSError:
        return ""
    return matches[0] if len(matches) == 1 else ""



@dataclass(frozen=True)
class StopTarget:
    pid: int
    executable: str
    start_ticks: str


def emergency_stop_unavailable():
    if sys.platform == "darwin":
        return ("Force Stop is disabled on macOS. A numeric PID can be reused "
                "between verification and signaling. Use guest shutdown.")
    return "Emergency stop requires Linux with pidfd support."


def emergency_stop_supported():
    import signal
    return (sys.platform.startswith("linux") and hasattr(os, "pidfd_open")
            and hasattr(signal, "pidfd_send_signal"))


def _start_ticks(proc):
    # The comm field can contain spaces and parentheses; starttime is field 22.
    return (proc / "stat").read_text().rsplit(")", 1)[1].split()[19]


def _owns_machine_lock(proc, vm):
    """Require the actual exclusive flock on this VM's lock inode."""
    try:
        lock = (vm / ".lock").stat()
        for fd in (proc / "fd").iterdir():
            try:
                if not os.path.samestat(fd.stat(), lock):
                    continue
                info = (proc / "fdinfo" / fd.name).read_text()
                for line in info.splitlines():
                    if line.startswith("lock:") and " FLOCK " in line and " WRITE " in line:
                        return True
            except OSError:
                continue
    except OSError:
        pass
    return False


def emergency_stop_target(settings, vm, proc_root=Path("/proc")):
    """Find exactly one verified boot process holding the selected VM lock."""
    import shutil
    if not emergency_stop_supported():
        raise ValueError(emergency_stop_unavailable())
    vm = Path(vm).resolve()
    if machine_state(vm) != "running":
        raise ValueError("VM is not confirmed running; refresh the inventory.")
    paths = [settings.get("solstice"), *settings.get("builds", {}).values()]
    paths += [s.get("executable") for s in settings.get("sessions", [])
              if s.get("vm") == str(vm)]
    allowed = {Path(shutil.which(p) or p).expanduser().resolve()
               for p in paths if isinstance(p, str) and p}
    matches = []
    for proc in proc_root.iterdir():
        if not proc.name.isdecimal():
            continue
        pid = int(proc.name)
        try:
            started = _start_ticks(proc)
            exe = process_executable(pid, vm, allowed, proc_root)
            if exe and _owns_machine_lock(proc, vm) and _start_ticks(proc) == started:
                matches.append(StopTarget(pid, exe, started))
        except (OSError, ValueError, IndexError):
            continue
    if len(matches) != 1:
        raise ValueError("Cannot uniquely verify the Solstice process holding this VM lock; no signal sent.")
    return matches[0]


def emergency_stop(settings, vm, expected, timeout=10):
    """Force only the confirmed process to exit, without PID reuse races."""
    import signal
    import select
    import time
    vm = Path(vm).resolve()
    if not emergency_stop_supported():
        raise ValueError(emergency_stop_unavailable())
    # Open the stable process handle before rechecking its identity.
    fd = os.pidfd_open(expected.pid)
    try:
        if emergency_stop_target(settings, vm) != expected:
            raise ValueError("VM process changed since confirmation; no signal sent.")
        signal.pidfd_send_signal(fd, signal.SIGKILL)
        poll = select.poll()
        poll.register(fd, select.POLLIN)
        if not poll.poll(int(timeout * 1000)):
            raise RuntimeError("Kill requested but process exit is not confirmed. Do not restart yet.")
        deadline = time.monotonic() + timeout
        while machine_state(vm) == "running" and time.monotonic() < deadline:
            time.sleep(0.1)
        if machine_state(vm) != "stopped":
            raise RuntimeError("Process exited but the VM lock is not confirmed released. Do not restart yet.")
        return f"{vm.name}: PID {expected.pid} terminated; VM lock released. Perform normal OS/400 recovery on next IPL."
    finally:
        os.close(fd)


def list_vms(settings: dict) -> list[VM]:
    root = Path(settings["vm_root"]).expanduser()
    return [inspect_vm(path, running_executable(settings, path))
            for path in launcher.list_vms(root)]


def volume_label(path: Path) -> str:
    """Read a standard 80-byte, EBCDIC VOL1 label from a SIMH .tap image."""
    try:
        with path.open("rb") as handle:
            header = handle.read(4)
            if not header:
                return "Blank"
            if len(header) != 4 or struct.unpack("<I", header)[0] != 80:
                return "Unlabeled"
            record = handle.read(80)
            tail = handle.read(4)
            if (len(record) != 80 or len(tail) != 4
                    or struct.unpack("<I", tail)[0] != 80
                    or record[:4] != "VOL1".encode("cp037")):
                return "Unlabeled"
            return record[4:10].decode("cp037", errors="replace").strip() or "Unlabeled"
    except OSError:
        return "Unreadable"


def list_tapes(media_root: Path) -> list[Tape]:
    """Use the launcher's media search, excluding symlinks and external paths."""
    root = media_root.expanduser().resolve()
    tapes = []
    for path in launcher.discover_media(root, "tapes"):
        if path.is_symlink() or not path.resolve().is_relative_to(root):
            continue
        try:
            size = path.stat().st_size
        except OSError:
            continue
        tapes.append(Tape(path.resolve(), size, volume_label(path)))
    return tapes


def create_blank(media_root: Path, filename: str) -> Tape:
    """Create a truly empty SIMH cartridge, never truncating an existing file."""
    if not NAME.fullmatch(filename) or filename in {".", ".."}:
        raise ValueError("Use a plain .tap filename (letters, digits, dots, dash or underscore)")
    root = media_root.expanduser().resolve(strict=True)
    if not root.is_dir():
        raise ValueError(f"Not a media directory: {root}")
    path = root / filename
    # O_EXCL also refuses a pre-existing symlink, including a dangling one.
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
    os.close(descriptor)
    return Tape(path, 0, "Blank")


def check_tape_sharing(target, tape, all_vms, solstice, executable_for=None):
    """Check before ejecting an existing volume and again before mounting."""
    # Re-enumerate in case another VM started since the menu was drawn.
    other_paths = {vm.path for vm in all_vms}
    other_paths.update(launcher.list_vms(target.path.parent))
    for path in sorted(other_paths):
        if path == target.path:
            continue
        fresh = inspect_vm(path, executable_for(path) if executable_for else solstice)
        if fresh.state == "unknown":
            raise ValueError(f"Cannot verify whether {path.name} is running")
        if fresh.state != "running":
            continue
        if fresh.issue:
            raise ValueError(f"Cannot verify tape use on {path.name}: {fresh.issue}")
        if fresh.mounted == tape:
            raise ValueError(f"{tape.name} is mounted by {path.name}; refusing shared use")

def mount_tape(target: VM, tape: Path, all_vms: list[VM], media_root: Path,
               solstice: str, executable_for=None) -> str:
    """Refuse unsafe combinations before asking the emulator to load a tape."""
    if target.state != "running" or machine_state(target.path) != "running":
        raise ValueError(f"{target.path.name} is not confirmed running")
    if not target.tape_device or target.issue:
        raise ValueError(f"{target.path.name} has no available tape unit: {target.issue}")
    root = media_root.expanduser().resolve()
    tape = tape.expanduser().resolve(strict=True)
    if not tape.is_file() or tape.suffix.lower() != ".tap" or not tape.is_relative_to(root):
        raise ValueError("Select a .tap image inside the configured media directory")
    if target.mounted is not None:
        raise ValueError(f"{target.path.name} already holds {target.mounted.name}; eject it first")
    # Reinspect before mounting: a menu's displayed state can have gone stale.
    latest = inspect_vm(target.path, solstice)
    if latest.state != "running" or latest.mounted or latest.issue:
        raise ValueError(f"Tape state changed on {target.path.name}; refresh before mounting")
    check_tape_sharing(target, tape, all_vms, solstice, executable_for)
    response = run_media(solstice, target.path, "load", tape)
    actual = inspect_vm(target.path, solstice)
    if actual.state != "running" or actual.issue or actual.mounted != tape:
        raise RuntimeError(f"Load was acknowledged but status has not confirmed {tape.name}: {response}")
    return response


def eject_tape(target: VM, solstice: str) -> str:
    if target.state != "running" or machine_state(target.path) != "running":
        raise ValueError(f"{target.path.name} is not confirmed running")
    latest = inspect_vm(target.path, solstice)
    if latest.state != "running" or latest.issue or not latest.tape_device:
        raise ValueError(f"Cannot inspect {target.path.name}'s tape: {latest.issue}")
    if latest.mounted is None:
        raise ValueError(f"{target.path.name}'s tape unit is already empty")
    if latest.mounted != target.mounted:
        raise ValueError("Mounted tape changed; refresh before ejecting")
    response = run_media(solstice, target.path, "eject")
    actual = inspect_vm(target.path, solstice)
    if actual.state != "running" or actual.issue or actual.mounted is not None:
        raise RuntimeError(f"Eject not yet confirmed by Solstice: {response}")
    return response


def choose_vm(vms: list[VM]) -> VM | None:
    usable = [vm for vm in vms if vm.state == "running" and vm.tape_device and not vm.issue]
    if not usable:
        print("No running VMs with a responding tape unit")
        return None
    for i, vm in enumerate(usable, 1):
        print(f" {i:2d}. {vm.path.name} (console {vm.port or '?'})"
              f" — {vm.mounted.name if vm.mounted else 'empty'}")
    choice = launcher.ask("VM number (Enter to cancel)")
    if choice.isdecimal() and 1 <= int(choice) <= len(usable):
        return usable[int(choice) - 1]
    return None


def show_tapes(tapes: list[Tape]) -> None:
    if not tapes:
        print("No .tap files found in the shared media directory")
        return
    for i, tape in enumerate(tapes, 1):
        print(f" {i:2d}. {tape.path.name:<37} {tape.size / 1048576:8.1f} MiB  {tape.volume}")


def choose_tape(tapes: list[Tape]) -> Tape | None:
    show_tapes(tapes)
    if not tapes:
        return None
    choice = launcher.ask("Tape number (Enter to cancel)")
    if choice.isdecimal() and 1 <= int(choice) <= len(tapes):
        return tapes[int(choice) - 1]
    return None


def print_inventory(vms: list[VM], tapes: list[Tape]) -> None:
    print("\n" + "=" * 74)
    print("Solstice Media Manager — running VMs and virtual tapes")
    if not vms:
        print("No configured VMs found")
    for vm in vms:
        held = vm.mounted.name if vm.mounted else "empty"
        if vm.state != "running":
            held = "—"
        elif not vm.tape_device:
            held = "no tape unit"
        elif vm.issue:
            held = "status unavailable"
        description = f"{held} (VOL {vm.volume})" if vm.volume and vm.mounted else held
        print(f" {vm.path.name:<33}  {vm.state:<8}  {description}")
        if vm.issue:
            print(f"     Warning: {vm.issue}")
    print(f"\nAvailable tapes: {len(tapes)}")
    print(" M. Mount tape    E. Eject tape    N. New blank tape")
    print(" L. List tapes    R. Refresh       Q. Return / Quit")


def media_menu(settings: dict) -> None:
    media_root = Path(settings.get("media_root") or launcher.default_media_root()).expanduser()
    while True:
        vms = list_vms(settings)
        tapes = list_tapes(media_root)
        print_inventory(vms, tapes)
        action = launcher.ask("Action").strip().lower()
        if action in {"q", "", "b"}:
            return
        if action == "r":
            continue
        try:
            if action == "l":
                print(f"\nShared media directory: {media_root}")
                show_tapes(tapes)
            elif action == "m":
                vm = choose_vm(vms)
                if vm is None:
                    continue
                tape = choose_tape(tapes)
                if tape is None:
                    continue
                print(f"Mount {tape.path.name} on {vm.path.name}?")
                if launcher.confirm("Proceed with the tape mount?"):
                    print(mount_tape(vm, tape.path, vms, media_root, running_executable(settings, vm.path), executable_for=lambda p: running_executable(settings, p)))
            elif action == "e":
                vm = choose_vm(vms)
                if vm is None:
                    continue
                print("Ensure OS/400 has finished reading/writing this tape.")
                if launcher.confirm(f"Eject {vm.mounted.name if vm.mounted else 'tape'} from {vm.path.name}?"):
                    print(eject_tape(vm, running_executable(settings, vm.path)))
            elif action == "n":
                suggestion = "blank-" + datetime.now().strftime("%Y%m%d-%H%M%S") + ".tap"
                name = launcher.ask("New blank tape filename", suggestion)
                if not name:
                    continue
                print(f"Create new empty .tap in {media_root}? Existing files are never replaced.")
                if not launcher.confirm("Create this blank tape?"):
                    continue
                tape = create_blank(media_root, name)
                print(f"Created {tape.path} (0 bytes; initialize and label in OS/400 with INZTAP)")
                if launcher.confirm("Mount this new tape on a running VM now?"):
                    vm = choose_vm(vms)
                    if vm:
                        print(mount_tape(vm, tape.path, vms, media_root, running_executable(settings, vm.path), executable_for=lambda p: running_executable(settings, p)))
            else:
                continue
        except (OSError, ValueError, RuntimeError) as exc:
            print(f"Error: {exc}")
        launcher.pause()


def run() -> int:
    parser = argparse.ArgumentParser(description="Live virtual tape manager for Solstice VMs")
    parser.add_argument("--config", type=Path, default=launcher.default_settings_path())
    parser.add_argument("--vm-root", type=Path, help="Override the launcher VM directory")
    parser.add_argument("--media-root", type=Path, help="Override the shared tape directory")
    parser.add_argument("--solstice", help="Override the Solstice executable")
    args = parser.parse_args()
    settings = launcher.load_settings(args.config.expanduser())
    if args.vm_root:
        settings["vm_root"] = str(args.vm_root.expanduser().resolve())
    if args.media_root:
        settings["media_root"] = str(args.media_root.expanduser().resolve())
    if args.solstice:
        settings["solstice"] = args.solstice
    media_menu(settings)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(run())
    except KeyboardInterrupt:
        print("\nMedia Manager interrupted; running VMs are unchanged")
        sys.exit(130)
