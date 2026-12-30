#!/usr/bin/env python3
"""Portable, dependency-free, text-mode launcher for Solstice AS/400 VMs.

Requires Python 3.11+.  Does not modify Solstice, its disk images, or the
chassis format.  Console/listen/memory edits use backed-up chassis.toml files.
"""

from __future__ import annotations

import argparse
from collections import deque
from contextlib import closing
from datetime import datetime
import errno
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import socket
import sqlite3
import stat
from string import Formatter
from typing import NamedTuple
import subprocess
import sys
import tempfile
import time
import tomllib
import solstice_builds as build_info
import solstice_hardware as hw
import solstice_updater as updater
from uuid import uuid4


APP_NAME = "Solstice VM Manager"
STATION = "0.0"
NAME_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
SECTION_PATTERN = re.compile(r"^\s*\[([^\]]+)\]\s*(?:#.*)?$")
TTERM_MANAGED_MARKER = "Managed by Solstice VM Launcher"
# Observed on the user's working IBM 3179-2 profiles in TTerm for Linux.
TTERM_3179_2_MODE = "54"
AS400_CISC_SECTOR_BYTES = 520
QCOW2_MAGIC = bytes.fromhex("514649fb")
# Solstice's CISC_UNITS registry in crates/solstice-system/src/dasd.rs.
# Do not include the separate RISC/050 models, or unimplemented IBM disk types.
# Solstice uses the model's fixed geometry, not an arbitrary user-supplied size.
CISC_DISK_SECTORS = hw.CISC_DISKS


def default_settings_path() -> Path:
    if os.name == "nt" and os.environ.get("APPDATA"):
        return Path(os.environ["APPDATA"]) / "SolsticeLauncher" / "settings.json"
    config = os.environ.get("XDG_CONFIG_HOME")
    return (Path(config) if config else Path.home() / ".config") / "solstice-launcher" / "settings.json"


def default_media_root() -> Path:
    return Path.home() / "src" / "solstice" / "media"


def find_solstice() -> str:
    extension = ".exe" if os.name == "nt" else ""
    for candidate in (
        Path.home() / "src" / "solstice" / "crates" / "target" / "release" / ("solstice" + extension),
    ):
        if candidate.is_file():
            return str(candidate)
    return shutil.which("solstice") or ""


CONTROL_PANEL_DEFAULTS = {"launch_graphical": False, "auto_attach": True, "switch_after_ipl": True}


def control_panel_settings(settings: dict) -> dict:
    raw = settings.get("control_panel")
    if not isinstance(raw, dict):
        raw = {}
    return {key: raw[key] if type(raw.get(key)) is bool else default
            for key, default in CONTROL_PANEL_DEFAULTS.items()}


def load_settings(path: Path) -> dict:
    default = {"vm_root": str(Path.home() / "solstice-vms"), "solstice": find_solstice(),
               "media_root": str(default_media_root()),
               "follow_upstream": updater.supported(), "auto_update": updater.supported(), "builds": {}, "build_notes": {}, "remote_hosts": {}, "archived_vms": {}, "boot": {}, "sessions": [], "vm_builds": {}, "confirm_ipl": True, "dialog_prompts": {}, "terminal": {"name": "", "command": "", "auto_launch": False},
               "tterm": {"enabled": False, "db_path": "", "template": "", "prefix": "Solstice"},
               "terminal_profiles": {}, "plain_telnet": {}, "control_panel": dict(CONTROL_PANEL_DEFAULTS)}
    if not path.is_file():
        managed = updater.active_executable(path) if updater.supported() else None
        if managed:
            default["solstice"] = str(managed)
        return default
    try:
        loaded = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(loaded, dict):
            raise ValueError("expected a JSON object")
        for key in default:
            if isinstance(loaded.get(key), type(default[key])):
                default[key] = loaded[key]
    except (OSError, ValueError) as exc:
        print(f"Warning: cannot read {path}: {exc}; using defaults")
    if default["follow_upstream"] and updater.supported():
        managed = updater.active_executable(path)
        if managed:
            default["solstice"] = str(managed)
    default["control_panel"] = control_panel_settings(default)
    return default


def save_settings(path: Path, settings: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    staged = path.with_name(path.name + ".tmp-" + uuid4().hex[:8])
    try:
        staged.write_text(json.dumps(settings, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        os.replace(staged, path)
    finally:
        if staged.exists():
            staged.unlink()


def read_chassis(vm: Path) -> dict:
    with (vm / "chassis.toml").open("rb") as handle:
        return tomllib.load(handle)


def list_vms(root: Path) -> list[Path]:
    if not root.is_dir():
        return []
    return sorted(
        (entry for entry in root.iterdir()
         if entry.is_dir() and not entry.is_symlink() and not entry.name.startswith(".")
         and (entry / "chassis.toml").is_file()),
        key=lambda p: p.name.lower(),
    )


def partition_vms(root: Path, settings: dict) -> tuple[list[Path], list[Path]]:
    """Archive is a visibility preference, never a filesystem move."""
    archived = settings.get("archived_vms", {})
    active, hidden = [], []
    for vm in list_vms(root):
        (hidden if str(vm.resolve()) in archived else active).append(vm)
    return active, hidden


def set_vm_archived(vm: Path, settings: dict, path: Path, archived: bool) -> None:
    if vm not in list_vms(Path(settings["vm_root"]).expanduser()):
        raise ValueError("VM is not in the configured VM root")
    records = dict(settings.get("archived_vms", {}))
    key = str(vm.resolve())
    if archived:
        import solstice_media_manager
        if solstice_media_manager.machine_state(vm) != "stopped":
            raise ValueError("Shut down the VM before archiving; running or unknown state")
        records[key] = datetime.now().isoformat(timespec="seconds")
    else:
        records.pop(key, None)
    staged = dict(settings, archived_vms=records)
    save_settings(path, staged)
    settings["archived_vms"] = records


def deletion_supported() -> bool:
    if sys.platform == "darwin":
        return shutil.rmtree.avoids_symlink_attacks
    # Require Solstice's flock protocol, safe recursive unlink, and the Linux
    # mount table (including bind mounts, which ismount alone can miss).
    return (sys.platform.startswith("linux") and shutil.rmtree.avoids_symlink_attacks
            and Path("/proc/self/mountinfo").is_file())


def _reject_vm_mounts(vm: Path) -> None:
    if sys.platform == "darwin":
        def fail(error):
            raise error
        for directory, _, _ in os.walk(vm, onerror=fail, followlinks=False):
            path = Path(directory)
            if path.is_symlink() or path.stat().st_dev != path.parent.stat().st_dev or path.is_mount():
                raise ValueError("VM contains a mount point or changed directory: " + directory)
        return
    for line in Path("/proc/self/mountinfo").read_text().splitlines():
        mount = Path(re.sub(r"\\([0-7]{3})", lambda m: chr(int(m[1], 8)),
                            line.split()[4]))
        if mount == vm or mount.is_relative_to(vm):
            raise ValueError("VM contains a mount point; unmount it before deleting: " + str(mount))


def deletion_target(vm: Path, settings_path: Path) -> tuple[Path, tuple[int, int]]:
    """Check the exact inventory directory and capture its identity for confirmation."""
    import solstice_media_manager as media
    if not deletion_supported():
        raise ValueError("Safe VM deletion requires flock and mount inspection")
    settings = load_settings(settings_path)
    root = Path(settings["vm_root"]).expanduser().resolve()
    vm = Path(vm).absolute()
    if vm.parent != root or vm.is_symlink() or vm not in list_vms(root):
        raise ValueError("Deletion is restricted to a real VM directory directly under the configured VM root")
    if (vm / "chassis.toml").is_symlink():
        raise ValueError("VM chassis is a symbolic link; refusing deletion")
    for path in (settings_path.resolve(), Path(settings["media_root"]).expanduser().resolve()):
        if path.is_relative_to(vm):
            raise ValueError("VM contains the configured settings or shared media directory")
    require_mutable(vm)
    if media.machine_state(vm) != "stopped":
        raise ValueError("Shut down the VM before deleting; running or unknown state")
    _reject_vm_mounts(vm)
    info = vm.stat()
    return vm, (info.st_dev, info.st_ino)


def delete_vm(vm: Path, settings_path: Path, expected_identity: tuple[int, int]) -> str:
    """Delete only a confirmed, stopped, unprotected VM directory.

    Hold the emulator's exclusive lock during the operation. Rename into a
    private hidden staging directory before unlinking; never follow symlinks.
    A failed recursive removal leaves a clearly reported partial directory.
    """
    import fcntl
    vm, identity = deletion_target(vm, settings_path)
    if identity != expected_identity:
        raise ValueError("VM directory changed after confirmation; select it again")
    lock = vm / ".lock"
    fd = os.open(lock, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError("VM lock is not a private regular file")
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise ValueError("VM started or is locked; no files deleted") from exc
        # Recheck after acquiring the lock, without probing our own flock.
        current = vm.stat()
        if (current.st_dev, current.st_ino) != identity or vm.is_symlink():
            raise ValueError("VM directory changed; no files deleted")
        if not os.path.samestat(lock.lstat(), info):
            raise ValueError("VM lock changed; no files deleted")
        require_mutable(vm)
        _reject_vm_mounts(vm)
        staging = Path(tempfile.mkdtemp(prefix=".deleting-", dir=vm.parent))
        moved = staging / vm.name
        try:
            vm.rename(moved)
        except OSError:
            staging.rmdir()
            raise
        try:
            _reject_vm_mounts(moved)
            shutil.rmtree(moved)
            staging.rmdir()
        except Exception as exc:
            raise RuntimeError(f"Deletion incomplete; inspect remaining files at {staging}. "
                               f"The original VM name has been removed from inventory: {exc}") from exc
    finally:
        os.close(fd)
    # Prevent a future VM with this name inheriting the deleted VM's history.
    try:
        settings = load_settings(settings_path)
        key = str(vm)
        for field in ("archived_vms", "vm_builds", "boot"):
            settings[field].pop(key, None)
        settings["sessions"] = [s for s in settings["sessions"] if s.get("vm") != key]
        save_settings(settings_path, settings)
    except Exception as exc:
        raise RuntimeError(f"VM directory deleted, but launcher preference cleanup failed: {exc}") from exc
    return "Deleted " + str(vm)


def archive_menu(settings: dict, path: Path) -> None:
    while True:
        active, hidden = partition_vms(Path(settings["vm_root"]).expanduser(), settings)
        print(f"\nVM Archive: {len(hidden)} archived, {len(active)} active")
        for i, vm in enumerate(hidden, 1):
            print(f"{i:2d}. {vm_summary(vm)}")
        print("Enter an archived VM number to restore it.")
        print("A. Archive active VMs (multiple selection)   B. Back")
        choice = ask("Select").lower()
        if choice in {"b", "q", ""}:
            return
        if choice == "a":
            for i, vm in enumerate(active, 1):
                print(f"{i:2d}. {vm_summary(vm)}")
            selection = ask("VM numbers to archive (comma-separated; Enter cancels)")
            if not selection:
                continue
            parts = [p.strip() for p in selection.split(",")]
            if any(not p.isdecimal() or not 1 <= int(p) <= len(active) for p in parts):
                print("Invalid selection; no VMs archived.")
                continue
            selected = [active[i - 1] for i in sorted(set(map(int, parts)))]
            print("Archive: " + ", ".join(vm.name for vm in selected))
            if confirm("Hide these VMs without moving or deleting any files?"):
                for vm in selected:
                    try:
                        set_vm_archived(vm, settings, path, True)
                        print(f"Archived {vm.name}")
                    except (OSError, ValueError) as exc:
                        print(f"Skipped {vm.name}: {exc}")
        elif choice.isdecimal() and 1 <= int(choice) <= len(hidden):
            vm = hidden[int(choice) - 1]
            if confirm(f"Restore {vm.name} to the active VM list?"):
                set_vm_archived(vm, settings, path, False)
                print(f"Restored {vm.name}")
        else:
            print("Invalid selection")


def console_port(config: dict, station: str = STATION) -> int | None:
    group, station = hw.console_section(config) if station == STATION else ("station", station)
    stations = config.get(group, {})
    if not isinstance(stations, dict):
        return None
    details = stations.get(station, {})
    port = details.get("port") if isinstance(details, dict) else None
    return port if isinstance(port, int) and not isinstance(port, bool) else None


def vm_summary(vm: Path) -> str:
    try:
        config = read_chassis(vm)
        machine = config.get("machine", {})
        port = console_port(config)
        return (f"{vm.name:<34}  console={str(port) if port is not None else '?':<5} "
                f"RAM={machine.get('main_store', '?')} MB  model={machine.get('model', '?')}")
    except (OSError, tomllib.TOMLDecodeError, ValueError) as exc:
        return f"{vm.name:<34}  INVALID chassis.toml ({exc})"


def _comment_offset(line: str) -> int:
    """Find an inline TOML # comment while respecting quoted strings."""
    quote = None
    escaped = False
    for index, char in enumerate(line):
        if escaped:
            escaped = False
            continue
        if char == "\\" and quote == '"':
            escaped = True
            continue
        if quote:
            if char == quote:
                quote = None
        elif char in ('"', "'"):
            quote = char
        elif char == "#":
            return index
    return len(line)


def _get_field(config: dict, section: str, key: str):
    if section.startswith(('station."', 'twinax_station."')) and section.endswith('"'):
        group, _, address = section.partition(".")
        return config[group][json.loads(address)][key]
    return config[section][key]


def update_chassis(vm: Path, section: str, key: str, literal: str) -> Path:
    """Change one TOML key, preserving comments; back up and atomically replace."""
    source = vm / "chassis.toml"
    original = source.read_text(encoding="utf-8")
    tomllib.loads(original)  # never edit a malformed chassis
    desired = tomllib.loads("value = " + literal + "\n")["value"]
    lines = original.splitlines(keepends=True)
    start = end = None
    for index, line in enumerate(lines):
        match = SECTION_PATTERN.match(line.strip("\r\n"))
        if match:
            if start is not None:
                end = index
                break
            if match.group(1).strip() == section:
                start = index + 1
    if start is None:
        raise ValueError(f"Section [{section}] is missing; refusing to guess where to edit")
    if end is None:
        end = len(lines)
    assignment = re.compile(r"^(\s*" + re.escape(key) + r"\s*=\s*)(.*)$")
    matches = [index for index in range(start, end) if assignment.match(lines[index])]
    if len(matches) != 1:
        raise ValueError(f"Expected exactly one {key} in [{section}], found {len(matches)}")
    index = matches[0]
    match = assignment.match(lines[index])
    assert match is not None
    old_tail = match.group(2).rstrip("\r\n")
    comment_start = _comment_offset(old_tail)
    comment = old_tail[comment_start:].rstrip() if comment_start < len(old_tail) else ""
    newline = "\r\n" if lines[index].endswith("\r\n") else "\n"
    rendered = match.group(1) + literal + ("  " + comment if comment else "") + newline
    lines[index] = rendered
    candidate = "".join(lines)
    parsed = tomllib.loads(candidate)
    if _get_field(parsed, section, key) != desired:
        raise ValueError("The edited value failed TOML validation")
    if candidate == original:
        return source  # no change, no backup

    timestamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    backup = source.with_name("chassis.toml.bak-" + timestamp + "-" + uuid4().hex[:4])
    shutil.copy2(source, backup)
    temp_name = None
    try:
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", newline="", dir=vm, prefix=".chassis-", delete=False) as output:
            temp_name = Path(output.name)
            output.write(candidate)
        shutil.copymode(source, temp_name)
        os.replace(temp_name, source)
    finally:
        if temp_name is not None and temp_name.exists():
            temp_name.unlink()
    return backup


def port_is_available(port: int) -> bool:
    if not (1 <= port <= 65535):
        return False
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            if sys.platform.startswith("linux"):
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind(("127.0.0.1", port))
        return True
    except OSError:
        return False


def udp_port_is_available(host: str, port: int) -> bool:
    """Test the exact local UDP bind without reusing or leaving a socket open."""
    try:
        family = socket.AF_INET6 if ":" in host else socket.AF_INET
        with socket.socket(family, socket.SOCK_DGRAM) as sock:
            sock.bind((host, port))
        return True
    except (OSError, ValueError, OverflowError):
        return False


def configured_ports(root: Path, excluding: Path | None = None) -> set[int]:
    ports = set()
    for vm in list_vms(root):
        if excluding is not None and vm.resolve() == excluding.resolve():
            continue
        try:
            ports.update(hw.listener_ports(read_chassis(vm)))
        except (OSError, ValueError, tomllib.TOMLDecodeError):
            pass
    return ports


def suggest_port(root: Path, starting: int) -> int:
    reserved = configured_ports(root)
    for port in list(range(max(1024, starting), 65536)) + list(range(2325, max(1024, starting))):
        if port not in reserved and port_is_available(port):
            return port
    raise RuntimeError("No available console port found")


def validate_clone_storage(source: Path) -> None:
    """Prevent a test clone from silently sharing an external load-source disk."""
    config = read_chassis(source)
    if is_system38(config):
        import solstice_s38_storage as s38_storage
        s38_storage.private_images(source)
    root = source.resolve()
    for unit, details in config.get("disk_unit", {}).items():
        image = details.get("image")
        if not isinstance(image, str) or not image:
            raise ValueError(f"Disk unit {unit} has no image path")
        relative = Path(image)
        if relative.is_absolute():
            raise ValueError(f"Disk unit {unit} uses an absolute path ({image}); cannot make an isolated clone")
        candidate = source / relative
        if not candidate.resolve().is_relative_to(root):
            raise ValueError(f"Disk unit {unit} points outside the VM directory: {image}")
        for component in (source / relative).parents:
            if component == source.parent:
                break
            if component.is_symlink():
                raise ValueError(f"Disk unit {unit} uses a linked storage directory: {image}")
        if candidate.is_symlink():
            raise ValueError(f"Disk unit {unit} uses a linked disk image: {image}")
        if not candidate.is_file():
            raise ValueError(f"Disk unit {unit} image is missing: {candidate}")


TEMPLATE_MARKER = ".solstice-template"


def is_template(vm: Path) -> bool:
    marker = vm / TEMPLATE_MARKER
    return marker.exists() or marker.is_symlink()


def require_mutable(vm: Path) -> None:
    if is_template(vm):
        raise ValueError("Protected template: clone it for use, or explicitly remove protection")


def set_template(vm: Path, protected: bool) -> None:
    import solstice_media_manager
    if solstice_media_manager.machine_state(vm) != "stopped":
        raise ValueError("Shut down the VM before changing template protection")
    marker = vm / TEMPLATE_MARKER
    if protected:
        validate_clone_storage(vm)
        if not is_template(vm):
            with marker.open("x", encoding="utf-8") as stream:
                stream.write(datetime.now().isoformat(timespec="seconds") + "\n")
    else:
        marker.unlink(missing_ok=True)


def _mac_copy(source, destination):
    import ctypes
    import errno
    clone = ctypes.CDLL(None, use_errno=True).clonefile
    clone.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_int]
    if clone(os.fsencode(source), os.fsencode(destination), 1) == 0:  # CLONE_NOFOLLOW
        return destination
    code = ctypes.get_errno()
    if code not in (errno.ENOTSUP, errno.EXDEV, errno.ENOSYS, errno.EINVAL):
        raise OSError(code, os.strerror(code), str(destination))
    return shutil.copy2(source, destination)


def clone_vm(source: Path, target: Path, new_port: int | None, prefer_reflink: bool = True) -> Path:
    """Copy a powered-off VM to a new directory; never replace an existing VM."""
    if not (source / "chassis.toml").is_file():
        raise ValueError("Source does not contain chassis.toml")
    if target.exists() or target.is_symlink():
        raise FileExistsError(f"Destination already exists: {target}")
    if source.resolve() == target.resolve() or target.is_relative_to(source):
        raise ValueError("Cannot clone a VM into itself")
    validate_clone_storage(source)
    temp = target.parent / ("." + target.name + ".partial-" + uuid4().hex[:8])
    try:
        if prefer_reflink and sys.platform.startswith("linux") and shutil.which("cp"):
            subprocess.run(["cp", "-a", "--reflink=auto", "--", str(source), str(temp)], check=True)
        else:
            copy = _mac_copy if prefer_reflink and sys.platform == "darwin" else shutil.copy2
            shutil.copytree(source, temp, symlinks=True, copy_function=copy)
        (temp / TEMPLATE_MARKER).unlink(missing_ok=True)
        if new_port is not None:
            update_chassis(temp, hw.console_toml_section(read_chassis(temp)), "port", str(new_port))
        import solstice_lineage
        solstice_lineage.clone_record(source, temp, target.name)
        if sys.platform == "darwin":
            import solstice_rename
            solstice_rename._move(temp, target)
        else:
            temp.rename(target)
        return target
    except Exception as exc:
        if temp.exists():
            raise RuntimeError(f"Clone failed; partial copy was left untouched at {temp}: {exc}") from exc
        raise


def inspect_cisc_disk(path: Path) -> dict:
    """Read-only inspection. CISC raw sectors must retain all 520 bytes."""
    if not path.is_file():
        raise FileNotFoundError(f"Disk image not found: {path}")
    if not stat.S_ISREG(path.stat().st_mode):
        raise ValueError(f"Not a regular disk image: {path}")
    with path.open("rb") as handle:
        magic = handle.read(4)
    if magic == QCOW2_MAGIC:
        qemu_img = shutil.which("qemu-img")
        if not qemu_img:
            raise ValueError("qemu-img is required to inspect QCOW2 disk capacity (install qemu-utils)")
        result = subprocess.run([qemu_img, "info", "--output=json", str(path)],
                                capture_output=True, text=True, check=True)
        info = json.loads(result.stdout)
        if info.get("format") != "qcow2":
            raise ValueError(f"Unexpected disk format reported for {path}")
        byte_count = info.get("virtual-size")
        fmt = "qcow2"
    else:
        byte_count = path.stat().st_size
        fmt = "raw"
    if not isinstance(byte_count, int) or byte_count <= 0:
        raise ValueError(f"Disk has no usable virtual capacity: {path}")
    if byte_count % AS400_CISC_SECTOR_BYTES:
        raise ValueError(f"{path.name}: {byte_count:,} virtual bytes is not a multiple of "
                         f"{AS400_CISC_SECTOR_BYTES}. Do not truncate or pad an archival image automatically.")
    return {"format": fmt, "bytes": byte_count,
            "sectors": byte_count // AS400_CISC_SECTOR_BYTES}


def _rewrite_new_chassis(source_text: str, port: int, disks: list[dict],
                         memory_mb: int | None = None) -> str:
    """Use a known machine template; replace only console port and disk-unit sections."""
    parsed = tomllib.loads(source_text)
    if console_port(parsed) is None:
        raise ValueError("Hardware template must define a console listener")
    console_section = hw.console_toml_section(parsed)
    if not isinstance(parsed.get("disk_unit"), dict) or not parsed["disk_unit"]:
        raise ValueError("Hardware template must include at least one disk-unit definition")
    if not parsed.get("tape", {}).get("type"):
        raise ValueError("Hardware template has no tape device; an installation tape cannot be mounted")
    result_lines = []
    section = ""
    port_edits = 0
    memory_edits = 0
    old_disk_blocks = {}
    for line in source_text.splitlines(keepends=True):
        match = SECTION_PATTERN.match(line.strip("\r\n"))
        if match:
            section = match.group(1).strip()
        if section.startswith("disk_unit."):
            unit_match = re.fullmatch(r"disk_unit\.([1-9][0-9]*)", section)
            if not unit_match:
                raise ValueError(f"Nested disk configuration [{section}] needs manual review")
            old_disk_blocks.setdefault(unit_match.group(1), []).append(line)
            continue
        key = ("port" if section == console_section
               else "main_store" if memory_mb is not None and section == "machine" else None)
        if key is not None:
            assignment = re.match(r"^(\s*" + key + r"\s*=\s*)(.*)$", line)
            if assignment:
                tail = assignment.group(2).rstrip("\r\n")
                offset = _comment_offset(tail)
                comment = tail[offset:].rstrip() if offset < len(tail) else ""
                line = (assignment.group(1) + str(port if key == "port" else memory_mb) +
                        ("  " + comment if comment else "") + "\n")
                if key == "port":
                    port_edits += 1
                else:
                    memory_edits += 1
        result_lines.append(line)
    if port_edits != 1:
        raise ValueError("Hardware template must have exactly one console port assignment")
    if memory_mb is not None and memory_edits != 1:
        raise ValueError("Hardware template must have exactly one main_store assignment")
    text = "".join(result_lines).rstrip() + "\n"
    for disk in disks:
        image = f"storage/dasd{disk['unit']}.{disk['extension']}"
        fields = {"type": json.dumps(disk["type"]), "image": json.dumps(image),
                  "load_source": "true" if disk["load_source"] else "false"}
        block = old_disk_blocks.get(disk["unit"], [f"[disk_unit.{disk['unit']}]\n"])
        changed = {name: 0 for name in fields}
        rendered = []
        for line in block:
            found = re.match(r"^(\s*([A-Za-z_][A-Za-z0-9_]*)\s*=\s*)(.*)$", line)
            if found and found.group(2) in fields:
                name = found.group(2)
                changed[name] += 1
                if changed[name] > 1:
                    raise ValueError(f"Duplicate {name} in disk unit {disk['unit']}")
                tail = found.group(3).rstrip("\r\n")
                pos = _comment_offset(tail)
                comment = tail[pos:].rstrip() if pos < len(tail) else ""
                line = found.group(1) + fields[name] + ("  " + comment if comment else "") + "\n"
            rendered.append(line)
        if not rendered[-1].endswith("\n"):
            rendered[-1] += "\n"
        for name, count in changed.items():
            if count == 0:
                rendered.append(f"{name} = {fields[name]}\n")
        text += "\n" + "".join(rendered).rstrip() + "\n"
    candidate = tomllib.loads(text)
    if console_port(candidate) != port or len(candidate["disk_unit"]) != len(disks):
        raise ValueError("New chassis failed TOML validation")
    if memory_mb is not None and candidate["machine"]["main_store"] != memory_mb:
        raise ValueError("New memory setting did not validate")
    return text


def _copy_with_digest(source: Path, destination: Path) -> tuple[int, str]:
    """Never modify the source; verify the resulting copy independently."""
    before = source.stat()
    digest = hashlib.sha256()
    count = 0
    with source.open("rb") as original, destination.open("xb") as copy:
        for chunk in iter(lambda: original.read(4 * 1024 * 1024), b""):
            digest.update(chunk)
            copy.write(chunk)
            count += len(chunk)
    after = source.stat()
    if (before.st_size, before.st_mtime_ns, before.st_ino) != (after.st_size, after.st_mtime_ns, after.st_ino):
        raise ValueError(f"Source changed during copy: {source}")
    if count != before.st_size:
        raise ValueError(f"Source length changed during copy: {source}")
    verification = hashlib.sha256()
    with destination.open("rb") as copy:
        for chunk in iter(lambda: copy.read(4 * 1024 * 1024), b""):
            verification.update(chunk)
    if digest.digest() != verification.digest():
        raise ValueError(f"Checksum mismatch after copying {source}")
    return count, digest.hexdigest()


def create_vm_from_template(template: Path, target: Path, port: int,
                            disk_specs: list[dict], memory_mb: int | None = None) -> Path:
    """Stage a brand-new VM with blank raw disks or verified private disk copies.

    disk_specs: [{unit, type, load_source, sectors (blank) OR source (import)}]
    The original source disks and template VM are never opened for writing.
    """
    if target.exists() or target.is_symlink():
        raise FileExistsError(f"Destination already exists: {target}")
    if not NAME_PATTERN.fullmatch(target.name) or target.name.startswith("."):
        raise ValueError("Invalid VM name")
    if not target.parent.is_dir() or not (template / "chassis.toml").is_file():
        raise ValueError("VM parent or hardware template is missing")
    if target.resolve().is_relative_to(template.resolve()) or template.resolve() == target.resolve():
        raise ValueError("New VM cannot be inside its hardware template")
    if not (1024 <= port <= 65535) or port in configured_ports(target.parent) or not port_is_available(port):
        raise ValueError(f"Console port {port} is unavailable or already assigned")
    if not 1 <= len(disk_specs) <= 16:
        raise ValueError("Specify between 1 and 16 disks")
    if memory_mb is not None and (type(memory_mb) is not int or not 1 <= memory_mb <= 65536):
        raise ValueError("Main storage must be between 1 and 65536 MB")
    disks = []
    seen_units = set()
    seen_sources = set()
    for spec in disk_specs:
        unit = str(spec.get("unit", ""))
        disk_type = str(spec.get("type", ""))
        if not re.fullmatch(r"[1-9][0-9]*", unit) or unit in seen_units:
            raise ValueError(f"Invalid or duplicate disk unit: {unit}")
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,47}", disk_type):
            raise ValueError(f"Invalid disk unit type: {disk_type}")
        seen_units.add(unit)
        source = spec.get("source")
        if source is None:
            sectors = spec.get("sectors")
            if type(sectors) is not int or not 1 <= sectors <= 100_000_000_000:
                raise ValueError(f"Blank disk {unit} needs a positive 520-byte sector count")
            disk = {"unit": unit, "type": disk_type, "load_source": bool(spec.get("load_source")),
                    "extension": "hda", "source": None,
                    "bytes": sectors * AS400_CISC_SECTOR_BYTES, "sectors": sectors}
        else:
            source = Path(source).expanduser().resolve(strict=True)
            if source in seen_sources:
                raise ValueError(f"Source disk selected twice: {source}")
            seen_sources.add(source)
            info = inspect_cisc_disk(source)
            disk = {"unit": unit, "type": disk_type, "load_source": bool(spec.get("load_source")),
                    "extension": "qcow2" if info["format"] == "qcow2" else "hda",
                    "source": source, "bytes": info["bytes"], "sectors": info["sectors"]}
        disks.append(disk)
    if sum(disk["load_source"] for disk in disks) != 1:
        raise ValueError("Exactly one disk must be marked as the load source")
    source_text = (template / "chassis.toml").read_text(encoding="utf-8")
    chassis = _rewrite_new_chassis(source_text, port, disks, memory_mb)
    required_copy_bytes = sum(disk["source"].stat().st_size
                              for disk in disks if disk["source"] is not None)
    available_bytes = shutil.disk_usage(target.parent).free
    if required_copy_bytes + 16 * 1024 * 1024 > available_bytes:
        raise ValueError(f"Insufficient free space to copy {required_copy_bytes:,} bytes "
                         f"(available {available_bytes:,}); no files were created")
    temp = target.parent / ("." + target.name + ".partial-" + uuid4().hex[:8])
    manifest = {"created_at": datetime.now().isoformat(timespec="seconds"),
                "hardware_template": str(template.resolve()),
                "sector_bytes": AS400_CISC_SECTOR_BYTES, "disks": []}
    temp.mkdir()
    try:
        (temp / "storage").mkdir()
        cfg = tomllib.loads(chassis)
        for key, (filename, _) in hw.FIRMWARE.items():
            declared = cfg.get("mfiop", {}).get(key) == "image"
            implicit = key == "panel" and hw.mfiop_mode(cfg, template) == "implicit-own"
            if declared or implicit:
                data = hw.read_firmware(key, template / "storage" / filename)
                (temp / "storage" / filename).write_bytes(data)
        if cfg.get("lan", {}).get("code") == "own":
            filename = hw.LAN_FIRMWARE["lan"][0]
            (temp / "storage" / filename).write_bytes(hw.read_firmware("lan", template / "storage" / filename))
        for disk in disks:
            destination = temp / "storage" / f"dasd{disk['unit']}.{disk['extension']}"
            record = {"unit": disk["unit"], "type": disk["type"],
                      "load_source": disk["load_source"], "image": str(destination.relative_to(temp)),
                      "virtual_bytes": disk["bytes"], "sectors": disk["sectors"]}
            if disk["source"] is None:
                with destination.open("xb") as image:
                    image.truncate(disk["bytes"])
                record["origin"] = "blank"
            else:
                print(f"Copying and verifying disk unit {disk['unit']}: {disk['source'].name}")
                count, digest = _copy_with_digest(disk["source"], destination)
                record.update({"origin": "import", "source": str(disk["source"]),
                               "source_file_bytes": count, "sha256": digest})
            manifest["disks"].append(record)
        (temp / "chassis.toml").write_text(chassis, encoding="utf-8")
        (temp / "disk-import-manifest.json").write_text(
            json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
        import solstice_lineage
        solstice_lineage.new_record(temp, target.name, manifest)
        if sys.platform == "darwin":
            import solstice_rename
            solstice_rename._move(temp, target)
        else:
            temp.rename(target)
        return target
    except Exception as exc:
        raise RuntimeError(f"VM creation failed; partial data was preserved at {temp}: {exc}") from exc


def is_system38(config):
    return config.get("machine", {}).get("image") == "s38"


SYSTEM38_IPL_SETTINGS = ("50", "52", "40", "42", "20", "22", "10", "12",
                         "50M", "52M", "40M", "42M", "20M", "22M", "10M", "12M")


def boot_command(solstice: str, vm: Path, ipl: str | None = None, keyswitch: str | None = None,
                 tape: str = "", *, cdrom: str = "", resume=False, no_panel=False) -> list[str]:
    command = [solstice, "boot", str(vm)]
    if resume:
        if ipl is not None or keyswitch is not None or tape or cdrom:
            raise ValueError("Snapshot resume uses the saved IPL, keyswitch and media")
        command.append("--resume")
    elif ipl in SYSTEM38_IPL_SETTINGS:
        if keyswitch is not None or cdrom:
            raise ValueError("System/38 IPL uses a rotary setting and optional tape")
        command.extend(["--ipl", ipl])
        if tape:
            command.extend(["--tape", tape])
    else:
        if ipl not in {"A", "B", "C", "D"}:
            raise ValueError("IPL must be A, B, C or D")
        if keyswitch not in {"N", "M"}:
            raise ValueError("Only observed Solstice keyswitch modes N and M are supported")
        if ipl == "D" and not (tape or cdrom):
            raise ValueError("IPL D requires a tape image path or optical disc image")
        if ipl == "D" and tape and cdrom:
            raise ValueError("Choose exactly one D IPL source: tape or optical disc (Solstice otherwise prefers tape)")
        command.extend(["--ipl", ipl, "--keyswitch", keyswitch])
        if tape:
            command.extend(["--tape", tape])
        if cdrom:
            command.extend(["--cdrom", cdrom])
    if no_panel:
        command.append("--no-panel")
    return command


def configured_boot_command(settings, solstice, vm, ipl=None, keyswitch=None, tape="", *, cdrom="", resume=False):
    command = boot_command(solstice, vm, ipl, keyswitch, tape, cdrom=cdrom, resume=resume)
    if not control_panel_settings(settings)["launch_graphical"]:
        mode = "resume" if resume else "ipl"
        if mode in build_info.boot_panel_flags(solstice):
            command.append("--no-panel")
    return command


def snapshot_resume_available(vm, config):
    machine = config.get("machine", {})
    storage = vm / "storage"
    return (machine.get("model") != "S38" and machine.get("image") != "s38"
            and hw.supports_resume(config, vm)
            and (storage / "resume.json").is_file() and (storage / "resume.state").is_file())


def ask(prompt: str, default: str | None = None) -> str:
    suffix = f" [{default}]" if default not in (None, "") else ""
    try:
        entered = input(f"{prompt}{suffix}: ").strip()
    except EOFError:
        raise SystemExit(0) from None
    return entered or (default or "")


def confirm(message: str) -> bool:
    return ask(message + " (y/N)", "n").strip().casefold() in {"y", "yes"}


def pause() -> None:
    try:
        input("\nPress Enter to continue...")
    except (EOFError, KeyboardInterrupt):
        print()


def print_details(vm: Path) -> None:
    config = read_chassis(vm)
    machine = config.get("machine", {})
    print(f"\nVM directory:   {vm}")
    print(f"Chassis format: {config.get('format', '?')}")
    for key in ("model", "feature", "main_store", "environment", "image"):
        print(f"Machine {key}: {machine.get(key, '?')}")
    for display in hw.console_displays(config):
        print(f"Station {display.label}")
    protocol = hw.console_protocol(config)
    print(f"Console: {protocol}, TCP port {console_port(config)}")
    if mode := hw.mfiop_mode(config, vm):
        print(f"B10 MFIOP: {mode}; snapshots/resume: {'unsupported' if not hw.supports_resume(config, vm) else 'see selected build'}")
    print(f"Listening on:  {config.get('listen', {}).get('addresses', '(Solstice default)')}")
    for number, data in config.get("disk_unit", {}).items():
        print(f"Disk unit {number}: {data.get('type', '?')}, image={data.get('image', '?')}, load_source={data.get('load_source', False)}")
    print(f"Tape device:   {config.get('tape', {}).get('type', '(not configured)')}")
    print("\nFor advanced model, feature, disk, IOP or station changes, edit chassis.toml manually.")


def change_port(vm: Path, root: Path) -> None:
    require_mutable(vm)
    config = read_chassis(vm)
    old = console_port(config)
    if old is None:
        print("No console port is configured")
        return
    candidate = suggest_port(root, old + 1)
    chosen = ask(f"Console port (current {old}; suggested {candidate})", str(candidate))
    port = int(chosen)
    if not (1024 <= port <= 65535):
        raise ValueError("Use an unprivileged port between 1024 and 65535")
    in_other_vm = port in configured_ports(root, excluding=vm)
    if in_other_vm or (port != old and not port_is_available(port)):
        raise ValueError(f"Port {port} is in use or configured by another VM")
    backup = update_chassis(vm, hw.console_toml_section(config), "port", str(port))
    print(f"Console port is now {port}" +
          (" (unchanged)" if backup.name == "chassis.toml" else f"; chassis backup: {backup.name}"))


def change_memory(vm: Path, executable=None) -> None:
    require_mutable(vm)
    machine = read_chassis(vm).get("machine", {})
    current = machine.get("main_store")
    memory = int(ask(f"Main storage in MB (current {current})", str(current)))
    if not (1 <= memory <= 65536):
        raise ValueError("Specify 1 through 65536 MB")
    if memory != current:
        hw.validate_memory(machine.get("model"), memory)
    if machine.get("model") == "B10" and terminal_target_os(vm).startswith("V1"):
        print(hw.B10_DUMP_WARNING)
    if executable:
        from solstice_editor import HardwareEdit
        edit = HardwareEdit(vm, executable)
        edit.set("machine", "main_store", memory)
        backup = edit.commit() or vm / "chassis.toml"
    else:
        backup = update_chassis(vm, "machine", "main_store", str(memory))
    print(f"Main storage set to {memory} MB" +
          (" (unchanged)" if backup.name == "chassis.toml" else f"; chassis backup: {backup.name}"))
    print("Note: the emulated machine/release must support the chosen memory size.")


def change_bind(vm: Path) -> None:
    require_mutable(vm)
    config = read_chassis(vm)
    print(f"Current: {config.get('listen', {}).get('addresses')}")
    print("1. Loopback only (127.0.0.1) - recommended")
    print("2. All IPv4 interfaces (0.0.0.0) - accessible from your LAN")
    print("3. Specific local IPv4/IPv6 address")
    choice = ask("Choice")
    if choice == "1":
        ip = "127.0.0.1"
    elif choice == "2":
        ip = "0.0.0.0"
    elif choice == "3":
        ip = str(ipaddress.ip_address(ask("Local interface IP address")))
    else:
        return
    if ip != "127.0.0.1" and not confirm("This exposes the console AND control socket on the network. Proceed?"):
        return
    backup = update_chassis(vm, "listen", "addresses", json.dumps([ip]))
    print(f"Listen addresses now [{ip}]; chassis backup: {backup.name}")


def display_command(command: list[str]) -> str:
    if os.name == "nt":
        return subprocess.list2cmdline(command)
    import shlex
    return shlex.join(command)


def is_executable(path: str) -> bool:
    if not path:
        return False
    if Path(path).is_file():
        return os.name == "nt" or os.access(path, os.X_OK)
    return shutil.which(path) is not None


def console_host(config: dict) -> str:
    """Find a connectable host for a console listener on this computer."""
    addresses = config.get("listen", {}).get("addresses", ["127.0.0.1"])
    if not isinstance(addresses, list) or not addresses:
        return "127.0.0.1"
    if "127.0.0.1" in addresses or "0.0.0.0" in addresses:
        return "127.0.0.1"
    if "::1" in addresses or "::" in addresses:
        return "::1"
    return str(addresses[0])


def terminal_target_os(vm: Path) -> str:
    """Return catalog target release, not a claim about the guest's installed OS."""
    import solstice_lineage as lineage
    try:
        release = (lineage.read(vm) or {}).get("target_os400_release")
    except (OSError, ValueError):
        return "Unknown"
    if isinstance(release, str) and re.fullmatch(r"V[0-9]+R[0-9]+(?:M[0-9]+)?", release):
        return release
    return "Unknown"


def terminal_command(template: str, host: str, port: int, vm: Path,
                     terminal_type: str = "IBM-3179-2", *, target_os_override: str | None = None) -> list[str]:
    """Turn a user-configured command template into argv without a shell."""
    if not template.strip():
        raise ValueError("No terminal emulator is configured; use Settings first")
    if not 1 <= port <= 65535:
        raise ValueError("Invalid console port")
    address = f"[{host}]:{port}" if ":" in host else f"{host}:{port}"
    variables = {"host": host, "port": str(port), "address": address,
                 "terminal_type": terminal_type, "vm_name": vm.name,
                 "target_os": target_os_override if target_os_override is not None else (terminal_target_os(vm) if "{target_os}" in template else "Unknown")}
    try:
        args = shlex.split(os.path.expandvars(template), posix=(os.name != "nt"))
    except ValueError as exc:
        raise ValueError(f"Invalid terminal command quoting: {exc}") from exc
    if os.name == "nt":
        args = [arg[1:-1] if len(arg) > 1 and arg[0] == arg[-1] == '"' else arg for arg in args]
    formatter = Formatter()
    fields = set()
    rendered = []
    for arg in args:
        for _, field, spec, conversion in formatter.parse(arg):
            if field is not None:
                if field not in variables or spec or conversion:
                    raise ValueError(f"Unknown/unsupported terminal placeholder: {{{field}}}")
                fields.add(field)
        rendered.append(formatter.vformat(arg, (), variables))
    if not rendered or not rendered[0]:
        raise ValueError("Terminal command is empty")
    if not ({"port", "address"} & fields):
        raise ValueError("Terminal command must include {port} or {address}")
    return rendered


def _sqlite_readonly(db_path: Path) -> sqlite3.Connection:
    """Open an existing TTerm database without permission to create or edit it."""
    if not db_path.is_file():
        raise FileNotFoundError(f"TTerm database not found: {db_path}")
    return sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True, timeout=5)


def tterm_profiles(db_path: Path) -> list[dict]:
    """List the IBM 5250 profiles and their existing keyboard maps."""
    with closing(_sqlite_readonly(db_path)) as db:
        rows = db.execute("""SELECT p.name, p.emul, p.emul_prop, p.keymap_id, k.name
                             FROM profile AS p LEFT JOIN keymap AS k ON k.id = p.keymap_id
                             ORDER BY p.name COLLATE NOCASE""").fetchall()
    profiles = []
    for name, emul, emul_prop, keymap_id, keymap_name in rows:
        if emul != "ibm5250":
            continue
        try:
            model = str(json.loads(emul_prop)["ibm5250"]["IBM 5250 Mode"])
        except (ValueError, KeyError, TypeError) as exc:
            raise ValueError(f"TTerm profile {name!r} has invalid 5250 settings") from exc
        profiles.append({"name": name, "model": model, "keymap_id": keymap_id,
                         "keymap_name": keymap_name})
    return profiles


def _tterm_template(db: sqlite3.Connection, name: str) -> sqlite3.Row:
    matches = db.execute("SELECT * FROM profile WHERE name = ?", (name,)).fetchall()
    if len(matches) != 1:
        raise ValueError(f"Expected exactly one TTerm template named {name!r}, found {len(matches)}")
    source = matches[0]
    if source["emul"] != "ibm5250":
        raise ValueError("TTerm template must use IBM 5250 emulation")
    if source["comms"] != "telnet":
        raise ValueError("TTerm template must use Telnet communications")
    try:
        model = str(json.loads(source["emul_prop"])["ibm5250"]["IBM 5250 Mode"])
    except (ValueError, KeyError, TypeError) as exc:
        raise ValueError("TTerm template has invalid IBM 5250 settings") from exc
    if model != TTERM_3179_2_MODE:
        raise ValueError(f"Template model is {model}, not the observed IBM 3179-2 model "
                         f"({TTERM_3179_2_MODE}); choose a working 3179-2 template")
    keymap = db.execute("SELECT emulation, prop FROM keymap WHERE id = ?",
                        (source["keymap_id"],)).fetchone()
    if keymap is None or keymap["emulation"] != "ibm5250":
        raise ValueError("TTerm template must reference an existing IBM 5250 keyboard map")
    try:
        if not json.loads(keymap["prop"])["ibm5250"]["Keys"]:
            raise ValueError("TTerm keyboard map contains no keys")
    except (TypeError, KeyError, json.JSONDecodeError) as exc:
        raise ValueError("TTerm template has an invalid IBM 5250 keyboard map") from exc
    return source


def _tterm_existing(db: sqlite3.Connection, name: str, host: str, port: int,
                    keymap_id: int, model: str) -> bool:
    rows = db.execute("SELECT * FROM profile WHERE name = ?", (name,)).fetchall()
    if not rows:
        return False
    if len(rows) != 1:
        raise ValueError(f"Multiple TTerm profiles are named {name!r}; refusing to modify them")
    row = rows[0]
    if not str(row["description"] or "").startswith(TTERM_MANAGED_MARKER):
        raise ValueError(f"TTerm profile {name!r} already exists and will not be overwritten")
    try:
        comms = json.loads(row["comms_prop"])["telnet"]
        actual_model = str(json.loads(row["emul_prop"])["ibm5250"]["IBM 5250 Mode"])
        autoconnect = json.loads(row["session_prop"])["AutoConnect"]
    except (ValueError, KeyError, TypeError) as exc:
        raise ValueError(f"TTerm profile {name!r} has invalid settings") from exc
    if not (row["host"] == host and comms.get("Host") == host
            and comms.get("PortNo") == str(port) and row["emul"] == "ibm5250"
            and actual_model == model and row["keymap_id"] == keymap_id
            and autoconnect == "true"):
        raise ValueError(f"TTerm profile {name!r} already exists with different settings. "
                         "It will not be overwritten; rename it in TTerm before retrying.")
    return True


def _backup_tterm_database(db_path: Path) -> Path:
    """Create a consistent 0600 SQLite backup before the first managed insert."""
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    backup = db_path.with_name(db_path.name + ".backup-" + stamp + "-" + uuid4().hex[:6])
    # Reserve the path exclusively, to avoid overwriting an existing backup.
    fd = os.open(backup, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    os.close(fd)
    try:
        with closing(_sqlite_readonly(db_path)) as original, closing(sqlite3.connect(backup)) as target:
            original.backup(target)
        os.chmod(backup, 0o600)
    except Exception:
        backup.unlink(missing_ok=True)
        raise
    return backup


def ensure_tterm_profile(db_path: Path, template: str, prefix: str,
                         host: str, port: int, *, profile_name: str | None = None) -> tuple[str, Path | None]:
    """Add a per-port profile, cloning the template's 5250 model and keymap.

    Never modify existing TTerm profiles. Return (profile name, backup path),
    where the backup is None when the matching managed profile already exists.
    """
    if not 1 <= port <= 65535:
        raise ValueError("Invalid TTerm console port")
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 _.-]{0,48}", prefix):
        raise ValueError("TTerm profile prefix must be 1-49 safe characters")
    name = validate_tterm_profile_name(profile_name if profile_name is not None else f"{prefix} {port}")
    with closing(_sqlite_readonly(db_path)) as ro:
        ro.row_factory = sqlite3.Row
        source = _tterm_template(ro, template)
        if _tterm_existing(ro, name, host, port, source["keymap_id"], TTERM_3179_2_MODE):
            return name, None
    backup = _backup_tterm_database(db_path)
    with closing(sqlite3.connect(db_path, timeout=5)) as db, db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("BEGIN IMMEDIATE")
        source = _tterm_template(db, template)
        if _tterm_existing(db, name, host, port, source["keymap_id"], TTERM_3179_2_MODE):
            return name, None  # Another launcher created it meanwhile.
        fields = [row[1] for row in db.execute("PRAGMA table_info(profile)") if row[1] != "id"]
        values = {field: source[field] for field in fields}
        values["name"] = name
        values["description"] = f"{TTERM_MANAGED_MARKER}; template: {template}"
        values["host"] = host
        comms = json.loads(values["comms_prop"])
        comms["telnet"]["Host"] = host
        comms["telnet"]["PortNo"] = str(port)
        for secret in ("Password", "ProxyPassword", "SSHPassword"):
            if secret in comms["telnet"]:
                comms["telnet"][secret] = ""
        values["comms_prop"] = json.dumps(comms, separators=(",", ":"))
        session = json.loads(values["session_prop"])
        session["AutoConnect"] = "true"
        session["Description"] = values["description"]
        # Only the connection/appearance and keyboard settings are cloned;
        # do not copy credentials or login/exit macros to new console profiles.
        for secret in ("Password", "StartMacro", "ConnectMacro", "DisconnectMacro", "ShutdownMacro"):
            if secret in session:
                session[secret] = ""
        values["session_prop"] = json.dumps(session, separators=(",", ":"))
        db.execute("INSERT INTO profile (" + ",".join(fields) + ") VALUES (" +
                   ",".join("?" for _ in fields) + ")", [values[field] for field in fields])
        if db.execute("PRAGMA foreign_key_check").fetchall():
            raise ValueError("Generated TTerm profile failed foreign-key checks")
    return name, backup


def validate_tterm_profile_name(name: str) -> str:
    # TTerm's -p takes a profile list. Restrict to a single safe name.
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 _.-]{0,179}", name) or name.endswith(" "):
        raise ValueError("TTerm profile name must be 1-180 safe characters (letters, digits, spaces, dots, dashes, underscores)")
    return name


def tterm_managed_template(command: str) -> str:
    """Validate one TTerm profile argument with an explicit console port."""
    args = shlex.split(os.path.expandvars(command))
    if (len(args) < 3 or Path(args[0]).name != "ttermlinux"
            or args[1] not in ("-p", "--profile")
            or any(arg not in ("-m", "--maximized", "-f", "--fullscreen", "-M", "--hide-menu")
                   for arg in args[3:])):
        raise ValueError('Managed TTerm requires ttermlinux -p "profile {port}" with optional display flags')
    name = args[2]
    fields = set()
    for _, field, spec, conversion in Formatter().parse(name):
        if field is not None:
            if field not in {"port", "vm_name", "target_os"} or spec or conversion:
                raise ValueError("Managed TTerm profile supports only {port}, {vm_name}, {target_os}")
            fields.add(field)
    if "port" not in fields:
        raise ValueError("Managed TTerm profile name must include {port} to avoid console collisions")
    validate_tterm_profile_name(name.format(port=2325, vm_name="example-vm", target_os="V3R2M0"))
    return name


def tterm_launch_command(terminal: dict, prefix: str) -> str:
    """Validate the configured managed profile launch (legacy prefix is retained)."""
    command = terminal.get("command", "")
    tterm_managed_template(command)
    return command


def tterm_profile_command(command: str, host: str, port: int, vm: Path) -> tuple[list[str], str]:
    """Use exactly the same rendered name for database creation and launch."""
    tterm_managed_template(command)
    args = terminal_command(command, host, port, vm)
    return args, validate_tterm_profile_name(args[2])


def discover_em34xx():
    if sys.platform == "darwin":
        home = Path.home()
        roots = [home / "Applications", Path("/Applications"),
                 home / "src/em34xx/build/release", home / "src/em34xx/build"]
        for root in roots:
            for relative in ("em34xx.app/Contents/MacOS/em34xx", "em34xx"):
                candidate = root / relative
                if candidate.is_file() and os.access(candidate, os.X_OK):
                    return str(candidate)
        return shutil.which("em34xx") or "/Applications/em34xx.app/Contents/MacOS/em34xx"
    return "/usr/local/bin/em34xx-qt"


EM34XX_DEFAULT_EXECUTABLE = discover_em34xx()
EM34XX_MODELS = {"3179-2": "3487-HC", "3477-FC": "3477-FC",
                 "3477-FG": "3477-FG", "5251-11": "3487-HG"}


EM34XX_TWX1_MODELS = ("3487-HC", "3487-HG", "3477-FC", "3477-FG")


TN5250_CLIENTS = {
    "5250ng": "https://github.com/5250ng/5250ng/releases",
    "tn5250": "https://tn5250.github.io/",
}
TN5250_SCREEN_SIZES = {
    "3179-2": (24, 80), "3477-FC": (27, 132),
    "3477-FG": (27, 132), "5251-11": (24, 80), "3476-EA": (24, 80),
}


def terminal_mode(settings: dict) -> str:
    """Identify the active legacy-compatible console mode, not its saved alternatives."""
    terminal = settings.get("terminal", {})
    if terminal.get("mode") in ("em34xx", *TN5250_CLIENTS):
        return terminal["mode"]
    if settings.get("tterm", {}).get("enabled"):
        return "tterm"
    return "custom" if terminal.get("command") else "none"


def terminal_profiles(settings: dict) -> dict:
    """Read independent configuration drafts; active settings always take precedence."""
    saved = settings.get("terminal_profiles", {})
    profiles = {key: dict(saved[key]) for key in ("custom", "tterm", "em34xx", *TN5250_CLIENTS)
                if isinstance(saved.get(key), dict)} if isinstance(saved, dict) else {}
    terminal = dict(settings.get("terminal", {}))
    tterm = dict(settings.get("tterm", {}))
    mode = terminal_mode(settings)
    if mode == "em34xx":
        previous = terminal.get("previous_terminal", {})
        if isinstance(previous, dict) and previous.get("command"):
            try:
                tterm_managed_template(previous["command"])
                old_mode = "tterm" if tterm.get("db_path") and tterm.get("template") else "custom"
            except ValueError:
                old_mode = "custom"
            profiles.setdefault(old_mode, dict(previous, auto_launch=terminal.get("auto_launch", False)))
    if mode != "none":
        profiles[mode] = {key: terminal[key] for key in ("name", "command", "auto_launch", "wrapper")
                          if key in terminal}
    managed = profiles.setdefault("tterm", {})
    for key in ("db_path", "template", "prefix"):
        if key in tterm:
            managed[key] = tterm[key]
    managed.setdefault("name", "TTerm for Linux")
    managed.setdefault("command", 'ttermlinux -p "Solstice {target_os} - {port}"')
    profiles.setdefault("custom", {})
    profiles.setdefault("em34xx", {}).setdefault("command", EM34XX_DEFAULT_EXECUTABLE)
    for client in TN5250_CLIENTS:
        profiles.setdefault(client, {}).setdefault("command", "")
    return profiles


def remember_terminal_configuration(settings: dict) -> None:
    settings["terminal_profiles"] = terminal_profiles(settings)


def em34xx_settings(executable: str, auto_launch: bool) -> dict:
    executable = os.path.expandvars(os.path.expanduser(executable.strip()))
    if not is_executable(executable):
        raise ValueError("em34xx executable not found: " + executable)
    return {"name": "em34xx", "command": executable, "mode": "em34xx",
            "auto_launch": auto_launch}


def console_executable(value: str, default: str, help_text: str) -> str:
    candidate = os.path.expandvars(os.path.expanduser(value.strip())) or default
    found = shutil.which(candidate)
    if not found:
        raise ValueError(f"{default} executable not found: {candidate}. {help_text}")
    # Resolve relative paths before the launcher changes cwd, preserving symlink names.
    return os.path.abspath(found)


def tn5250_client_settings(mode: str, executable: str, auto_launch: bool, wrapper: str = "") -> dict:
    """An empty executable selects PATH discovery on every launch."""
    executable = executable.strip()
    console_executable(executable, mode, f"Install it from {TN5250_CLIENTS[mode]} or set its executable path.")
    terminal = {"name": mode, "mode": mode, "command": executable, "auto_launch": auto_launch}
    if mode == "tn5250":
        wrapper = wrapper.strip()
        if wrapper:
            console_executable(wrapper, "xterm", "Set a terminal wrapper that supports -e PROGRAM ARG ...")
        terminal["wrapper"] = wrapper
    return terminal


def use_console_tty(terminal: dict, interactive: bool) -> bool:
    return (interactive and terminal.get("mode") == "tn5250" and not terminal.get("wrapper")
            and sys.stdin.isatty() and sys.stdout.isatty() and sys.stderr.isatty())


def tn5250_client_command(terminal: dict, host: str, port: int, device: str,
                          *, foreground: bool = False, create: bool = True) -> list[str]:
    mode = terminal["mode"]
    if device not in TN5250_SCREEN_SIZES:
        raise ValueError(f"{mode} has no supported terminal model for station 0.0 device {device!r}")
    if type(port) is not int or not 1 <= port <= 65535:
        raise ValueError("Invalid console port")
    # Avoid tn5250 option, assignment and alternate-stream syntax in the address.
    if ":" in host:
        import ipaddress
        try:
            ipaddress.IPv6Address(host)
        except ValueError:
            raise ValueError(f"Invalid console host: {host!r}") from None
        valid_host = re.fullmatch(r"[A-Za-z0-9_.:%-]+", host)
    else:
        valid_host = re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]*", host)
    if not valid_host or len(host) > 253:
        raise ValueError(f"Invalid console host: {host!r}")
    model = "IBM-" + device
    executable = console_executable(terminal.get("command", ""), mode,
                                    f"Install it from {TN5250_CLIENTS[mode]} or set its executable path.")
    if mode == "tn5250":
        address = f"[{host}]:{port}" if ":" in host else f"{host}:{port}"
        # Set the host directly, bypassing tn5250's saved-profile lookup.
        # A literal stream prefix also disambiguates hosts named ssl or debug.
        argv = [executable, f"env.TERM={model}", f"host=telnet:{address}"]
        if foreground:
            return argv
        wrapper = console_executable(terminal.get("wrapper", ""), "xterm",
                                     "Install xterm (Ubuntu: sudo apt install xterm), configure a terminal "
                                     "wrapper, or open the console from a text launcher with a real TTY.")
        return [wrapper, "-e", *argv]

    # 5250ng v1.3.0 loads the exported SessionConfig object directly.
    rows, cols = TN5250_SCREEN_SIZES[device]
    content = json.dumps({"name": f"Solstice {host}:{port}", "hostname": host, "port": port,
                          "useTLS": False, "deviceType": model, "screenRows": rows, "screenCols": cols,
                          "pcCommandPolicy": "deny"}, sort_keys=True) + "\n"
    directory = default_settings_path().parent / "5250ng-sessions"
    path = directory / (hashlib.sha256(content.encode()).hexdigest() + ".json")
    if create:
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd, temporary = tempfile.mkstemp(prefix=".session-", dir=directory)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as out:
                out.write(content)
            try:
                os.link(temporary, path)
            except FileExistsError:
                pass
        finally:
            os.unlink(temporary)
        if path.is_symlink() or not path.is_file() or path.read_text(encoding="utf-8") != content:
            raise ValueError(f"Conflicting 5250ng session file: {path}")
    return [executable, "--load-session-from-file", str(path.absolute())]


def em34xx_profile_dir() -> Path:
    root = os.environ.get("EM34XX_USER_DIR")
    if not root and sys.platform == "darwin":
        root = Path.home() / "Library/Application Support/em34xx"
    if not root:
        root = str(Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share") / "em34xx")
    return Path(root).expanduser().resolve() / "profiles"


def console_device(config: dict) -> str:
    group, addr = hw.console_section(config)
    return str(config.get(group, {}).get(addr, {}).get("device", ""))


def console_compatibility_warning(device: str, target_os: str) -> str:
    if device in ("3477-FC", "3477-FG") and re.fullmatch(r"V1R1(?:M\d+)?", target_os.upper()):
        return ("OS/400 V1R1 may not recognize a native 3477 console. "
                "Use 3179-2 (em34xx 3487-HC) for the original B10 installation. "
                "The target release is catalog metadata, not a verified installed release.")
    return ""


def em34xx_command(terminal: dict, host: str, port: int, vm: Path, device: str,
                   *, target_os_override: str | None = None, remote: bool = False,
                   create: bool = True, twx1: bool = False) -> list[str]:
    """Generate an em34xx profile, never overwrite user data. TWX1 is explicit."""
    model = (device if device in EM34XX_TWX1_MODELS else None) if twx1 else EM34XX_MODELS.get(device)
    if not model:
        raise ValueError(f"No compatible em34xx terminal for console {device!r}; configure a supported station")
    if type(port) is not int or not 1 <= port <= 65535 or not host or any(c.isspace() or ord(c) < 32 for c in host):
        raise ValueError("Invalid em34xx console endpoint")
    release = target_os_override if target_os_override is not None else terminal_target_os(vm)
    identity = str(vm) if remote else str(vm.resolve())
    identity_parts = [identity, host, port, device, remote]
    if twx1:
        identity_parts.append("twx1")
    digest = hashlib.sha256(json.dumps(identity_parts).encode()).hexdigest()[:12]
    safe = lambda value: re.sub(r"[^A-Za-z0-9_.-]", "-", value)[:60] or "Unknown"
    name = f"Solstice {'Remote ' if remote else ''}{safe(vm.name)} {safe(release)} {'TWX1 ' if twx1 else ''}{port} {digest}"
    path = em34xx_profile_dir() / (name + ".em34xx")
    executable = os.path.expandvars(os.path.expanduser(terminal.get("command", EM34XX_DEFAULT_EXECUTABLE)))
    if not create:
        return [executable, str(path)]
    if not is_executable(executable):
        raise ValueError("em34xx executable not found: " + executable)
    path.parent.mkdir(parents=True, exist_ok=True)
    profile_format = 4 if twx1 else 3  # Older clients must reject rather than fall back to TN5250.
    content = (f"# Managed by Solstice VM Launcher\nformat = {profile_format}\n"
               + "model = " + json.dumps(model) + "\n\n[display]\ncrt = true\n"
               + "\n[tls]\nverify = \"system\"\n\n[[session]]\nhost = "
               + json.dumps(host, ensure_ascii=False) + f"\nport = {port}\ntls = false\n"
               + ('protocol = "twx1"\n' if twx1 else ""))
    # Publish a complete profile atomically, without replacing an existing file.
    if not path.exists() and not path.is_symlink():
        fd, temporary = tempfile.mkstemp(prefix=".solstice-", dir=path.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as out:
                out.write(content)
            try:
                os.link(temporary, path)
            except FileExistsError:
                pass
        finally:
            os.unlink(temporary)
    if path.is_symlink() or not path.is_file():
        raise ValueError(f"Unsafe em34xx profile path: {path}")
    try:
        existing = tomllib.loads(path.read_text(encoding="utf-8"))
        sessions = existing.get("session", [])
        first = sessions[0]
        valid = (existing.get("format") == profile_format and existing.get("model") == model
                 and first.get("host") == host and first.get("port") == port
                 and first.get("tls", False) is False and not first.get("device_name")
                 and (len(sessions) == 1 and first.get("protocol") == "twx1" if twx1
                      else first.get("protocol", "tn5250") == "tn5250"))
    except (OSError, ValueError, IndexError, TypeError, AttributeError, KeyError):
        valid = False
    if not valid:
        raise ValueError(f"Existing em34xx profile conflicts with the VM; rename or correct it: {path}")
    return [executable, str(path)]


def console_reachable(host: str, port: int, timeout: float = 0.3) -> bool:
    """Detect a bound local TCP port without attaching to a TN5250 session."""
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    try:
        with socket.socket(family, socket.SOCK_STREAM) as sock:
            sock.settimeout(timeout)
            if sys.platform.startswith("linux"):
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind((host, port))
        return False  # port is free; no listener yet
    except OSError as exc:
        if exc.errno == errno.EADDRINUSE:
            return True
        return False


def wait_for_console(host: str, port: int, process: subprocess.Popen,
                     timeout: float = 15.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if process.poll() is not None:
            return False
        if console_reachable(host, port):
            return True
        time.sleep(0.25)
    return False


def plain_telnet_settings(settings):
    """Independent preferences; tolerate absent or malformed saved values."""
    raw = settings.get("plain_telnet", {})
    if not isinstance(raw, dict):
        raw = {}
    def number(key, default, low, high):
        value = raw.get(key)
        return value if type(value) is int and low <= value <= high else default
    app = raw.get("application", "auto")
    return dict(application=app if app in ("auto", "gnome-terminal", "xterm") else "auto",
                font=raw.get("font") if isinstance(raw.get("font"), str) and raw["font"].strip() else "DejaVu Sans Mono",
                font_size=number("font_size", 16, 8, 40),
                columns=number("columns", 80, 80, 240),
                rows=number("rows", 28, 28, 100),
                zoom=number("zoom", 150, 75, 300),
                profile=raw.get("profile") if isinstance(raw.get("profile"), str) else "")


def plain_telnet_command(host, port, *, foreground=False, settings=None):
    # Validate the endpoint before passing it as a positional client argument.
    if not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.:%-]*|::[A-Za-z0-9_.:%-]*", host):
        raise ValueError("Invalid plain Telnet host")
    if type(port) is not int or not 1 <= port <= 65535:
        raise ValueError("Invalid plain Telnet port")
    client = console_executable("", "telnet", "Install a host Telnet client (inetutils-telnet on Ubuntu).")
    argv = [client, host, str(port)]
    if foreground:
        return argv
    prefs = plain_telnet_settings(settings or {})
    app = prefs["application"]
    if app == "auto":
        app = "gnome-terminal" if shutil.which("gnome-terminal") else "xterm"
    geometry = f'{prefs["columns"]}x{prefs["rows"]}'
    wrapper = console_executable("", app, f"Install {app} or choose another plain Telnet terminal in Settings.")
    if app == "gnome-terminal":
        command = [wrapper, "--wait", "--window", "--title=AS/400 Console",
                   "--geometry=" + geometry, "--zoom=" + str(prefs["zoom"] / 100)]
        if prefs["profile"].strip():
            command += ["--profile=" + prefs["profile"].strip()]
        return [*command, "--", *argv]
    return [wrapper, "-fa", prefs["font"], "-fs", str(prefs["font_size"]),
            "-geometry", geometry, "-T", "AS/400 Console", "-e", *argv]


class ExistingConsole(NamedTuple):
    pid: int


def launch_terminal(vm: Path, settings: dict, check_ready: bool = True,
                    *, interactive: bool = False, display=None, twx1_model=None) -> subprocess.Popen | ExistingConsole:
    config = read_chassis(vm)
    if display is not None and display not in hw.console_displays(config):
        raise ValueError("The selected display changed; choose a console again")
    port = display.port if display is not None else console_port(config)
    if port is None:
        raise ValueError("No console port is configured")
    host = console_host(config)
    protocol = display.protocol if display is not None else hw.console_protocol(config)
    if protocol == "TWX1" and twx1_model is None:
        raise ValueError(hw.twx1_instructions(host, port))
    if twx1_model is not None and protocol != "TWX1":
        raise ValueError("The selected workstation is not TWX1")
    terminal = terminal_profiles(settings)["em34xx"] if protocol == "TWX1" else settings.get("terminal", {})
    if check_ready and protocol != "TWX1" and not console_reachable(host, port):
        raise ValueError(f"No console is listening on {host}:{port}; boot this VM first")
    tterm = settings.get("tterm", {})
    device = display.device if display is not None else console_device(config)
    plain = protocol == "Plain Telnet"
    mode = "telnet" if plain else "em34xx" if protocol == "TWX1" else terminal_mode(settings)
    foreground = (interactive and sys.stdin.isatty() and sys.stdout.isatty() and sys.stderr.isatty()
                  if plain else use_console_tty(terminal, interactive))
    if protocol == "TWX1":
        foreground = False  # Explicit user launch after IPL; never probe a cable endpoint.
        command = em34xx_command(terminal, host, port, vm, twx1_model, twx1=True)
    elif plain:
        command = plain_telnet_command(host, port, foreground=foreground, settings=settings)
    elif mode in TN5250_CLIENTS:
        command = tn5250_client_command(terminal, host, port, device, foreground=foreground)
    elif mode == "em34xx":
        command = em34xx_command(terminal, host, port, vm, device)
    else:
        command = terminal_command(terminal.get("command", ""), host, port, vm,
                                   "IBM-" + (device or "3179-2"))
    if mode == "tterm":
        if device == "3476-EA":
            raise ValueError("The managed TTerm 3179-2 template cannot announce IBM-3476-EA; choose a compatible TN5250 client")
        command, profile_name = tterm_profile_command(terminal.get("command", ""), host, port, vm)
        name, backup = ensure_tterm_profile(
            Path(tterm["db_path"]).expanduser(), tterm["template"],
            tterm.get("prefix") or "Solstice", host, port, profile_name=profile_name,
        )
        if backup is not None:
            print(f"Created TTerm profile {name!r} (database backup: {backup})")
    if sys.platform == "darwin" and mode == "em34xx":
        import solstice_console_focus as focus
        if matches := focus.mac_sessions(command):
            ok, message = focus.activate_mac(command, matches)
            if not ok:
                raise ValueError(message)
            return ExistingConsole(matches[0])
    if foreground:
        process = subprocess.Popen(command, cwd=vm)
        status = process.wait()
        if status:
            print(f"{mode} exited with status {status}")
        return process
    logs = vm / "launcher-logs"
    logs.mkdir(exist_ok=True)
    logfile = logs / ("terminal-" + datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + uuid4().hex[:4] + ".log")
    options = {"start_new_session": True} if os.name != "nt" else {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}
    with logfile.open("w", encoding="utf-8") as handle:
        process = subprocess.Popen(command, cwd=vm, stdin=subprocess.DEVNULL,
                                   stdout=handle, stderr=subprocess.STDOUT, **options)
    print(f"Launched {'plain Telnet' if plain else terminal.get('name') or 'terminal emulator'} on {host}:{port} "
          f"(PID {process.pid}); log: {logfile}")
    return process


def maybe_launch_terminal(vm: Path, settings: dict, solstice_process: subprocess.Popen,
                          *, interactive: bool = False) -> None:
    terminal = settings.get("terminal", {})
    if not terminal.get("auto_launch"):
        return
    config = read_chassis(vm)
    protocol = hw.console_protocol(config)
    if protocol == "TN5250" and not (terminal.get("command") or terminal.get("mode") in TN5250_CLIENTS):
        return
    port = console_port(config)
    if port is None:
        return
    host = console_host(config)
    if protocol == "TWX1":
        print(hw.twx1_instructions(host, port))
        return
    print(f"Waiting for {protocol} console at {host}:{port} before launching terminal...")
    if not wait_for_console(host, port, solstice_process):
        print("Console did not become available within 15 seconds; terminal was not launched")
        return
    try:
        if interactive:
            launch_terminal(vm, settings, check_ready=False, interactive=True)
        else:
            launch_terminal(vm, settings, check_ready=False)
    except (OSError, ValueError) as exc:
        print(f"Solstice is still running, but terminal launch failed: {exc}")


def discover_media(media_root: Path, kind: str) -> list[Path]:
    """Search the shared media root and its relevant subfolder, without following linked directories."""
    if kind not in {"tapes", "disks", "optical"}:
        raise ValueError(f"Unrecognized media kind: {kind}")
    extensions = {".tap"} if kind == "tapes" else {".hda", ".img", ".raw", ".qcow2"}
    if kind == "optical":
        # Release directories are common in Solstice media libraries.
        return sorted((p for p in media_root.rglob("*") if p.is_file() and
                       p.name.lower().endswith((".iso", ".iso.gz", ".iso.bz2", ".udf", ".udf.gz", ".udf.bz2"))),
                      key=lambda p: (p.name.lower(), str(p))) if media_root.is_dir() else []
    found = {}
    if media_root.is_dir():
        for entry in media_root.iterdir():
            if entry.is_file() and entry.suffix.lower() in extensions:
                found[str(entry.resolve())] = entry
        subfolder = media_root / kind
        if subfolder.is_dir() and not subfolder.is_symlink():
            for entry in subfolder.rglob("*"):
                if entry.is_file() and entry.suffix.lower() in extensions:
                    found[str(entry.resolve())] = entry
    return sorted(found.values(), key=lambda item: (item.name.lower(), str(item)))


def select_tape(default: str = "", media_root: Path | None = None) -> str:
    """Offer shared .tap images without requiring the user to type long paths."""
    root = media_root or default_media_root()
    tapes = discover_media(root, "tapes")
    if tapes:
        print("\nDiscovered local tape images:")
        for index, tape in enumerate(tapes, 1):
            print(f" {index:2d}. {tape.name} ({tape.stat().st_size / 1048576:.0f} MiB)")
    print("Enter a tape number, a full path, or '-' for no tape.")
    choice = ask("Tape image", default)
    if choice == "-":
        return ""
    if choice.isdecimal() and 1 <= int(choice) <= len(tapes):
        return str(tapes[int(choice) - 1].resolve())
    return choice


def select_optical(default="", media_root=None):
    images = discover_media(media_root or default_media_root(), "optical")
    for index, image in enumerate(images, 1):
        print(f" {index:2d}. {image}")
    choice = ask("Optical ISO image (number, path, or '-' for none)", default)
    if choice == "-":
        return ""
    if choice.isdecimal() and 1 <= int(choice) <= len(images):
        return str(images[int(choice) - 1].resolve())
    return choice


def select_import_image(media_root: Path) -> Path:
    candidates = discover_media(media_root, "disks")
    if candidates:
        print("\nDisk images in shared media:")
        for number, path in enumerate(candidates, 1):
            size = path.stat().st_size / 1048576
            print(f" {number:2d}. {path.name} ({size:,.1f} MiB)")
    choice = ask("Disk image number or full path")
    if choice.isdecimal() and 1 <= int(choice) <= len(candidates):
        path = candidates[int(choice) - 1]
    else:
        path = Path(choice).expanduser()
    if not path.is_file():
        raise FileNotFoundError(f"Disk image does not exist: {path}")
    return path.resolve()


def suggested_disk_sectors(template: Path, unit: str, disk_type: str) -> int | None:
    """Prefer Solstice's authoritative model geometry over template image size."""
    if disk_type in CISC_DISK_SECTORS:
        return CISC_DISK_SECTORS[disk_type]
    original = read_chassis(template).get("disk_unit", {}).get(unit, {})
    if original.get("type") == disk_type:
        image = original.get("image")
        if isinstance(image, str):
            try:
                return inspect_cisc_disk(template / image)["sectors"]
            except (OSError, ValueError, subprocess.CalledProcessError):
                pass
    return None


def choose_blank_disks(config: dict) -> list[dict]:
    """Choose Solstice-supported CISC disk models and quantities, up to 16 units."""
    models = list(CISC_DISK_SECTORS)
    template_disks = config.get("disk_unit", {})
    model_defaults = {"B10": "6100-015", "D02": "6103-030", "F04": "6104-030",
                      "F02": "6607-030", "A02": "6607-030"}
    first_type = template_disks.get("1", {}).get("type")
    preferred = (first_type if first_type in CISC_DISK_SECTORS else
                 model_defaults.get(config.get("machine", {}).get("model"), "6103-030"))
    selected = []
    print("\nChoose blank disk models from Solstice's supported CISC disk list.")
    print("Each model has a fixed capacity; all sectors are 520 bytes.")
    print("The first disk created will be the load source.")
    print("Note: your OS/400 release may support fewer models than Solstice does.")
    while len(selected) < 16:
        print("\nSolstice CISC disk models:")
        for number, model in enumerate(models, 1):
            sectors = CISC_DISK_SECTORS[model]
            capacity_mb = sectors * AS400_CISC_SECTOR_BYTES / 1_000_000
            print(f" {number:2d}. {model}  {capacity_mb:,.1f} MB  ({sectors:,} sectors)")
        if selected:
            next_unit = str(len(selected) + 1)
            candidate = template_disks.get(next_unit, {}).get("type")
            if candidate in CISC_DISK_SECTORS:
                preferred = candidate
        choice = ask("Disk model number", str(models.index(preferred) + 1))
        if not choice.isdecimal() or not 1 <= int(choice) <= len(models):
            raise ValueError("Choose a disk model number from the displayed list")
        model = models[int(choice) - 1]
        remaining = 16 - len(selected)
        suggested = "1"
        if not selected:
            # Preserve the template's suggested count when all units use this model.
            if template_disks and all(d.get("type") == model for d in template_disks.values()):
                suggested = str(min(len(template_disks), remaining))
        quantity = ask(f"Number of {model} disks (1-{remaining})", suggested)
        if not quantity.isdecimal() or not 1 <= int(quantity) <= remaining:
            raise ValueError(f"Choose between 1 and {remaining} disks")
        for _ in range(int(quantity)):
            index = len(selected) + 1
            selected.append({"unit": str(index), "type": model,
                             "load_source": index == 1,
                             "sectors": CISC_DISK_SECTORS[model]})
        if len(selected) == 16:
            print("Maximum of 16 disks selected.")
            break
        if ask("Add disks of another model? (y/N)", "N").lower() not in {"y", "yes"}:
            break
    return selected


def native_vm_menu(settings: dict, settings_path: Path) -> None:
    import solstice_hardware as hw
    import solstice_lineage as lineage

    def pick(prompt, choices, default, describe=None):
        for i, item in enumerate(choices, 1):
            label = describe(item) if describe else str(item)
            print(f"{i:2d}. {label}" + (" (default)" if item == default else ""))
        choice = ask(prompt, str(choices.index(default) + 1))
        if not choice.isdecimal() or not 1 <= int(choice) <= len(choices):
            raise ValueError("Invalid selection")
        return choices[int(choice) - 1]

    build, executable = choose_build(None, settings)
    if not is_executable(executable):
        raise ValueError("Selected Solstice executable is unavailable")
    executable = str(Path(shutil.which(executable) or executable).expanduser().resolve())
    root = Path(settings["vm_root"]).expanduser().resolve()
    if not root.is_dir():
        raise ValueError("Configure an existing VM root first")
    print("Hardware snapshot from Solstice source; acceptance is checked by the selected build.")
    release = None
    recommended = None
    workflow = pick("Configuration approach", ["OS/400 release", "Manual hardware selection"], "OS/400 release")
    if workflow == "OS/400 release":
        print("Recommendations are installation starting points, not guaranteed guest compatibility.")
        print("B10 requires a recent upstream build; V1R1 uses SAVSYS and model-unique LIC media.")
        release = pick("Target OS/400 release", list(hw.RELEASE_PROFILES), "V2R3",
                       lambda v: f"{v} | {hw.RELEASE_PROFILES[v][0]} | {hw.RELEASE_PROFILES[v][3]}")
        recommended = hw.release_defaults(release)
        print(f"Recommended: {recommended['model']}, {recommended['memory']} MB, "
              f"{recommended['count']} x {recommended['disk']}, tape {recommended['tape']}")
        print("Press Enter to accept each suggested choice, or override it.")
    model = pick("System model", hw.model_choices(),
                 recommended["model"] if recommended else "D02", hw.MODEL_DESCRIPTIONS.__getitem__)
    if recommended and model != recommended["model"]:
        recommended = None
    if hw.is_risc(model):
        sizes, disk_catalog, default_disk, default_tape = hw.RISC_MEMORY, hw.RISC_DISKS, "6607-050", "6380-001"
        tapes = ["6380-001", "None"]
    else:
        feature, sizes, default_disk, default_tape = hw.MODELS[model]
        print(f"Processor feature: {feature}")
        disk_catalog, tapes = hw.disk_types(model), list(hw.tape_types(model))
        print("The model's built-in MFIOP supplies disk, tape and workstation functions.")
        if model == "B10":
            print("B10 defaults to the native 6100-015 disk and 6341-001 tape (V1 tape identity 6346-001). Select a build supporting 6100-015. Model-unique LIC media may be requested during installation.")
    default_memory = recommended["memory"] if recommended else hw.memory_default(model)
    if model in ("A02", "F02", "B10"):
        print("Memory presets (MB): " + ", ".join(map(str, hw.memory_presets(model))))
        memory = int(ask("Main storage (whole MB)", str(default_memory)))
        hw.validate_memory(model, memory)
    else:
        memory = pick("Main storage (MB)", list(sizes), default_memory)
    own_code = False
    controller_position = cable_port = None
    cable_device = "3179-2"
    if model == "B10":
        own_code = pick("B10 I/O emulation", ["High-level / stand-in", "Native I/O / own-code"],
                        "Native I/O / own-code" if recommended and recommended["own_code"] else "High-level / stand-in").startswith("Native")
        print(hw.B10_LAYOUT)
        if release and release.startswith("V1"):
            print(hw.B10_DUMP_WARNING)
    if model in hw.WORKSTATION_CONTROLLERS:
        layouts = hw.workstation_layouts(model)
        layout = pick(f"{model} workstation layout", list(layouts), layouts[1 if own_code else 0])
        if layout == layouts[1]:
            controller_position = 2
        elif layout == layouts[2]:
            controller_position = int(ask("Workstation card position (3–15; 3 reserved when Ethernet is configured)", "4"))
    print(hw.release_selection_note(release or "Manual", model, own_code, controller_position))
    name = ask("New VM name", (release.split()[0].lower() + "-" if release else "new-") + model.lower())
    if not NAME_PATTERN.fullmatch(name) or name.startswith("."):
        raise ValueError("Invalid VM name")
    target = root / name
    if target.exists() or target.is_symlink():
        raise FileExistsError(f"Already exists: {target}")
    port = int(ask("Console TCP port", str(suggest_port(root, 2325))))
    if port in configured_ports(root) or not port_is_available(port):
        raise ValueError("Console port unavailable")
    native_primary = controller_position == 2
    console = pick("Console display (plain Telnet)" if native_primary else "Console display",
                   list(hw.CABLE_DISPLAYS if native_primary else hw.CONSOLES), "3179-2")
    if controller_position not in (None, 2):
        cable_device = pick("Additional plain Telnet display", list(hw.CABLE_DISPLAYS), "3179-2")
        cable_port = int(ask("Additional display TCP port", str(suggest_port(root, port + 1 if port < 65535 else 1024))))
    count = int(ask("Number of disk units (1-16)", str(recommended["count"] if recommended else 2 if model == "B10" else 1)))
    if not 1 <= count <= 16:
        raise ValueError("Number of disks must be 1-16")
    disks = {}
    for i in range(1, count + 1):
        position = int(ask("Disk resource position (lowest is load source)", str(i))) if model == "B10" else hw.disk_positions(model)[i - 1]
        if position in disks or not 1 <= position <= 126:
            raise ValueError("Use distinct disk positions from 1 to 126")
        disks[position] = pick("Disk type", list(disk_catalog), default_disk,
                               lambda unit: f"{unit} | {hw.disk_description(unit)}")
    print(f"Total selected disk capacity: {hw.capacity_label(sum(disk_catalog[d] for d in disks.values()))}")
    tape_type = pick("Tape drive", tapes, default_tape, lambda unit: f"{unit} | {hw.TAPE_DESCRIPTIONS[unit]}")
    printer = not native_primary and ask("Include IBM 3812-1 page printer at twinax 3.0 (text spool output)? (y/n)", "n").lower() == "y"
    lan = None
    lan_type = hw.lan_type(model) + " Ethernet adapter"
    if ask(f"Include {lan_type}? (y/n)", "n").lower() == "y":
        lan = ask("Existing host TAP interface (empty = disconnected)")
    environment = "hardware"
    if hw.is_risc(model) and model != "400":
        environment = pick("Firmware environment", ["hardware", "simulator"],
                           recommended["environment"] if recommended else "hardware")
    tape = ""
    cdrom = ""
    factory = False
    if hw.is_risc(model):
        cdrom = select_optical(media_root=Path(settings.get("media_root") or default_media_root()).expanduser())
    else:
        tape = select_tape(media_root=Path(settings.get("media_root") or default_media_root()).expanduser())
        if tape:
            tape = str(Path(tape).expanduser().resolve(strict=True))
            if not Path(tape).is_file():
                raise ValueError("Installation tape is not a file")
            if model == "F02":
                factory = ask("Initialize factory load source from this tape? (y/n)", "y").lower() == "y"
    firmware = {}
    if own_code:
        print("Firmware is optional. Solstice can stand in for both ROMs.")
        for key, (filename, _) in hw.FIRMWARE.items():
            source = ask(f"Optional {filename} path")
            if source:
                firmware[key] = source

    def approve(validated):
        print("\nValidated chassis:\n" + validated)
        print(f"Build: {build} ({executable})\nDestination: {target}")
        if release:
            print(f"Target OS/400 release: {release} (not verified installed)")
        if tape:
            print(f"Installation tape: {tape}; factory initialization: {factory}")
        return confirm("Create this VM using Solstice init?")
    created = create_native_vm(settings, settings_path, name, model, memory, disks,
                               None if tape_type == "None" else tape_type, console, port,
                               printer, lan, build, executable, release, tape, factory, approve,
                               environment=environment, cdrom=cdrom, own_code=own_code, firmware=firmware,
                               controller_position=controller_position, cable_device=cable_device, cable_port=cable_port)
    if created:
        print(f"Created {created}; no IPL has been started.")


def create_native_vm(settings, settings_path, name, model, memory, disks, tape_type,
                     console, port, printer, lan, build, executable, release=None,
                     tape="", factory=False, approve=None, *, environment=None, cdrom="",
                     own_code=False, firmware=None, controller_position=None,
                     cable_device="3179-2", cable_port=None, lan_adapter=None, lan_rom_tape=""):
    """Shared native creation service. Never boot or overwrite an existing VM."""
    import solstice_hardware as hw
    import solstice_lineage as lineage
    if not NAME_PATTERN.fullmatch(name) or name.startswith("."):
        raise ValueError("Invalid VM name")
    root = Path(settings["vm_root"]).expanduser().resolve()
    if not root.is_dir():
        raise ValueError("VM root does not exist")
    target = root / name
    if target.exists() or target.is_symlink():
        raise FileExistsError(f"Already exists: {target}")
    if not is_executable(executable):
        raise ValueError("Solstice executable unavailable")
    executable = str(Path(shutil.which(executable) or executable).expanduser().resolve())
    reserved = configured_ports(root)
    if port in reserved or not port_is_available(port):
        raise ValueError("Console port unavailable")
    if controller_position not in (None, 2) and (cable_port is None or cable_port in reserved or not port_is_available(cable_port)):
        raise ValueError("Additional display port unavailable")
    if tape:
        tape = str(Path(tape).expanduser().resolve(strict=True))
        if not Path(tape).is_file() or not tape_type:
            raise ValueError("Installation media requires a tape drive and an existing file")
    if factory and (model != "F02" or not tape):
        raise ValueError("Factory initialization requires F02 and installation tape")
    if cdrom:
        cdrom = str(Path(cdrom).expanduser().resolve(strict=True))
        if not hw.is_risc(model) or not Path(cdrom).is_file():
            raise ValueError("Optical installation media requires a RISC VM and an existing file")
    declaration = hw.chassis(model, memory, disks, tape_type, console, port, printer, lan,
                             environment, own_code=own_code, controller_position=controller_position,
                             cable_device=cable_device, cable_port=cable_port, lan_adapter=lan_adapter)
    if lan_rom_tape and (model not in hw.MODELS or lan is None or
                         (lan_adapter or hw.lan_type(model)) != "2617-001"):
        raise ValueError("Native LAN code requires a CISC 2617 adapter")
    if lan_rom_tape:
        from solstice_lan_firmware import extract_rom
        lan_rom = extract_rom(executable, lan_rom_tape)
    else:
        lan_rom = None
    if firmware and (not own_code or set(firmware) - set(hw.FIRMWARE)):
        raise ValueError("Optional 2507 firmware requires B10 own-code mode and supported ROM keys")
    firmware_data = {key: hw.read_firmware(key, path) for key, path in (firmware or {}).items()}
    # Validation uses only a temporary declaration, never an existing VM.
    with tempfile.TemporaryDirectory(prefix="solstice-wizard-") as tmp:
        config = Path(tmp) / "chassis.toml"
        config.write_text(declaration, encoding="utf-8")
        checked = subprocess.run([executable, "config", "--config", str(config)],
                                 capture_output=True, text=True, timeout=30)
        if checked.returncode:
            raise ValueError("Selected build rejected configuration: " + (checked.stderr or checked.stdout).strip())
        if approve is not None and not approve(checked.stdout):
            return None
        stage = root / ("." + name + ".partial-" + uuid4().hex[:8])
        command = [executable, "init", str(stage), "--chassis", str(config)]
        native_preset = own_code and controller_position == 2
        if native_preset:
            command += ["--own-code"]
        for key, data in firmware_data.items():
            firmware_path = Path(tmp) / hw.FIRMWARE[key][0]
            firmware_path.write_bytes(data)
            command += ["--mfiop-rom" if key == "rom" else "--panel-rom", str(firmware_path)]
        if factory:
            command += ["--factory-from", tape]
        try:
            initialized = subprocess.run(command, capture_output=True, text=True, timeout=120)
            if (initialized.returncode and native_preset and not stage.exists()
                    and "unknown flag --own-code" in (initialized.stderr + initialized.stdout)):
                # This build accepted the equivalent chassis even though its init
                # predates the convenience switch.
                command.remove("--own-code")
                initialized = subprocess.run(command, capture_output=True, text=True, timeout=120)
            if initialized.returncode:
                raise ValueError((initialized.stderr or initialized.stdout).strip())
            if lan_rom is not None:
                if read_chassis(stage).get("lan", {}).get("type") != "2617-001":
                    raise ValueError("Initialized LAN adapter differs from the selected 2617")
                from solstice_editor import set_value
                target_rom = stage / "storage" / hw.LAN_FIRMWARE["lan"][0]
                with target_rom.open("xb") as stream:
                    stream.write(lan_rom)
                staged_chassis = stage / "chassis.toml"
                staged_chassis.write_text(set_value(staged_chassis.read_text(), "lan", "code", "own"))
                checked = subprocess.run([executable, "config", "--config", str(staged_chassis)],
                                         capture_output=True, text=True, timeout=30)
                if checked.returncode:
                    raise ValueError("Selected build rejected native LAN configuration: " +
                                     (checked.stderr or checked.stdout).strip())
            actual = read_chassis(stage)
            if model == "B10" and ((hw.mfiop_mode(actual, stage) == "own") != own_code
                                    or hw.workstation_position(actual) != controller_position
                                    or hw.console_displays(actual) != hw.console_displays(tomllib.loads(declaration))):
                raise ValueError("Initialized chassis has an unexpected B10 I/O topology")
            if actual.get("machine", {}).get("model") != model:
                raise ValueError("Initialized chassis model differs from selection")
            data = lineage.record(name, "blank installation")
            data.update(evidence="Native Solstice init wizard", creation_build=build,
                        creation_executable=executable, hardware=actual.get("machine", {}),
                        disk_types=list(disks.values()) if isinstance(disks, dict) else disks,
                        factory_tape=tape if factory else None,
                        target_os400_release=release.split()[0] if release else None)
            if own_code:
                data["io_emulation"] = "own"
            lineage.write(stage, data)
            if target.exists() or target.is_symlink():
                raise FileExistsError(f"Destination appeared: {target}")
            stage.rename(target)
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            raise RuntimeError(f"Creation failed; any partial VM remains at {stage}: {exc}") from exc
    if tape or cdrom:
        settings.setdefault("boot", {})[str(target.resolve())] = {"ipl": "D", "keyswitch": "M", "tape": tape}
        if cdrom:
            settings["boot"][str(target.resolve())]["cdrom"] = cdrom
        save_settings(settings_path, settings)
    return target


def new_vm_menu(settings: dict, settings_path: Path) -> None:
    print("\n1. Native hardware wizard (blank installation)")
    print("2. Existing hardware template (blank or imported disks)")
    mode = ask("Creation workflow", "1")
    if mode == "1":
        native_vm_menu(settings, settings_path)
    elif mode == "2":
        template_vm_menu(settings, settings_path)


def template_vm_menu(settings: dict, settings_path: Path) -> None:
    """Two import paths, both using an existing, working machine as hardware template."""
    root = Path(settings["vm_root"]).expanduser()
    templates = list_vms(root)
    if not templates:
        raise ValueError("Create a working Solstice chassis.toml first; no hardware templates found")
    print("\nCreate a new Solstice AS/400 CISC VM")
    print("1. Fresh installation - create empty 520-byte-sector disks")
    print("2. Import original B10/ZuluSCSI disks - copy and SHA256-verify")
    mode = ask("Creation type")
    if mode not in {"1", "2"}:
        print("Cancelled")
        return
    print("\nSelect a hardware template. Its machine, IOP, tape and station settings are reused.")
    print("This does NOT clone its disks, guest OS, or service-processor NVRAM.")
    for index, vm in enumerate(templates, 1):
        print(f" {index:2d}. {vm_summary(vm)}")
    chosen = ask("Hardware template number")
    if not chosen.isdecimal() or not 1 <= int(chosen) <= len(templates):
        raise ValueError("Invalid hardware template number")
    template = templates[int(chosen) - 1]
    config = read_chassis(template)
    name = ask("New VM name", "new-os400" if mode == "1" else "b10-import")
    if not NAME_PATTERN.fullmatch(name) or name.startswith("."):
        raise ValueError("Use letters, digits, dash, underscore or dot; no paths")
    target = root / name
    if target.exists() or target.is_symlink():
        raise FileExistsError(f"VM already exists: {target}")
    current_port = console_port(config)
    proposed_port = suggest_port(root, current_port + 1 if current_port else 2325)
    port = int(ask("Console TCP port", str(proposed_port)))
    if port in configured_ports(root) or not port_is_available(port):
        raise ValueError(f"Port {port} is already configured or in use")
    current_memory = config.get("machine", {}).get("main_store")
    memory = int(ask("Main memory (MB)", str(current_memory)))
    if not 1 <= memory <= 65536:
        raise ValueError("Memory must be 1-65536 MB")
    template_disks = config.get("disk_unit", {})
    media_root = Path(settings.get("media_root") or default_media_root()).expanduser()
    print(f"Shared media directory: {media_root}")
    print("NOTE: Only AS/400 CISC 520-byte disks are supported in this workflow.")
    if mode == "1":
        selected_disks = choose_blank_disks(config)
    else:
        suggested_count = max(2, len(template_disks))
        count = int(ask("Number of disk units (1-16)", str(suggested_count)))
        if not 1 <= count <= 16:
            raise ValueError("Number of disks must be 1-16")
        selected_disks = []
        for index in range(1, count + 1):
            unit = str(index)
            original = template_disks.get(unit, {})
            original_type = original.get("type") or ("6100-015" if index > 1 else "6104-030")
            print(f"\nDisk unit {unit}" + (" (load source)" if index == 1 else ""))
            disk_type = ask("Solstice disk type", original_type)
            spec = {"unit": unit, "type": disk_type, "load_source": index == 1}
            source = select_import_image(media_root)
            inspection = inspect_cisc_disk(source)
            print(f"Source: {inspection['format']}; {inspection['sectors']:,} sectors; "
                  f"{inspection['bytes']:,} virtual bytes")
            expected = suggested_disk_sectors(template, unit, disk_type)
            if expected and expected != inspection["sectors"]:
                print(f"WARNING: Hardware template's {disk_type} capacity is {expected:,} sectors, "
                      f"but imported disk has {inspection['sectors']:,}.")
                print("This can prevent IPL; the VM may need different disk hardware settings.")
            spec["source"] = source
            selected_disks.append(spec)
    print("\nSelect the distribution/LIC tape for the first D-mode IPL.")
    tape = select_tape(media_root=media_root)
    if not tape:
        raise ValueError("A tape image is required to prepare an installation VM")
    tape = str(Path(tape).expanduser().resolve())
    if not Path(tape).is_file():
        raise FileNotFoundError(f"Tape image not found: {tape}")
    print("\nVM CREATION PREVIEW")
    print(f"Name: {name}   Template: {template.name}   Model: {config.get('machine', {}).get('model')}")
    print(f"RAM: {memory} MB   Console: {port}   Tape: {tape}")
    for disk in selected_disks:
        descriptor = (f"BLANK {disk['sectors']:,} sectors" if mode == "1"
                      else f"IMPORT {Path(disk['source']).name}")
        if mode == "1":
            descriptor += f" ({disk['sectors'] * AS400_CISC_SECTOR_BYTES / (1024 ** 3):.2f} GiB virtual)"
        print(f"Disk {disk['unit']}: {disk['type']}, {descriptor}" +
              (" (load source)" if disk["load_source"] else ""))
    if mode == "2":
        print("Only private COPIES are created. Original images remain untouched.")
        print("B10 hardware descriptors/LIC may be incompatible with emulated D02 hardware.")
        print("No conversion, truncation, reformatting, or LIC changes will be performed.")
        print("Make sure the original disk images are not being modified by a running VM or ZuluSCSI.")
    else:
        print("Blank raw images will be created sparsely; no installation steps run automatically.")
    print("The selected D-mode IPL tape will be saved as this VM's boot default.")
    if not confirm("Create this VM with the displayed hardware and disks?"):
        print("Cancelled; no VM files created")
        return
    result = create_vm_from_template(template, target, port, selected_disks, memory_mb=memory)
    settings.setdefault("boot", {})[str(result.resolve())] = {
        "ipl": "D", "keyswitch": "M", "tape": tape}
    save_settings(settings_path, settings)
    print(f"\nCreated: {result}")
    print("Review the new chassis and boot it using the VM menu when ready.")
    print("The launcher will suggest IPL D, manual keyswitch, and the selected tape.")
    print("LIC installation and any destructive service-panel functions remain manual.")


def build_path(settings: dict, name: str) -> str:
    if name == "Default":
        return settings.get("solstice", "")
    if name not in settings.get("builds", {}):
        raise ValueError(f"Unknown build: {name}")
    return settings["builds"][name]


def remembered_vm_build(settings: dict, vm: Path) -> tuple[str, str] | None:
    """Return the last explicitly launched GUI build, including unavailable paths.

    Retain the exact executable path rather than resolving a mutable build alias.
    An unavailable path must be shown to the operator, not silently substituted.
    """
    entry = settings.get("vm_builds", {}).get(str(vm.resolve()))
    if not isinstance(entry, dict):
        return None
    name, executable = entry.get("build"), entry.get("executable")
    if name == "Default" and settings.get("follow_upstream", updater.supported()):
        return None
    if isinstance(name, str) and name and isinstance(executable, str) and executable:
        return name, executable
    return None


def choose_build(vm: Path, settings: dict) -> tuple[str, str]:
    names = ["Default", *sorted(settings.get("builds", {}))]
    print("\nAvailable Solstice builds:")
    for i, name in enumerate(names, 1):
        print(f"{i}. {name}: {build_path(settings, name)}")
    choice = ask("Build number (Enter = global default; temporary VM menu override)", "1")
    if not choice.isdecimal() or not 1 <= int(choice) <= len(names):
        raise ValueError("Select a valid build number")
    name = names[int(choice) - 1]
    return name, build_path(settings, name)


def discover_builds(root: Path | None = None) -> list[tuple[str, str]]:
    root = root or Path.home() / "src"
    found = []
    executable = "solstice.exe" if os.name == "nt" else "solstice"
    if not root.is_dir():
        return found
    for checkout in sorted(root.iterdir()):
        if not checkout.is_dir():
            continue
        for target in (checkout / "crates" / "target", checkout / "target"):
            for profile in ("release", "debug"):
                candidate = target / profile / executable
                if is_executable(str(candidate)):
                    found.append((f"{checkout.name} ({profile})", str(candidate.resolve())))
    return found


def discover_build_menu(settings: dict, path: Path) -> None:
    builds = settings.setdefault("builds", {})
    candidates = list(dict((executable, name) for name, executable in discover_builds()).items())
    if not candidates:
        print("No compiled Solstice executables found under ~/src.")
        return
    for i, (executable, name) in enumerate(candidates, 1):
        registered = " [registered]" if executable in builds.values() else ""
        print(f"{i}. {name}{registered}\n   {executable}")
    choice = ask("Register build number, ALL, or Enter to return").strip().lower()
    if not choice:
        return
    if choice == "all":
        selected = candidates
    elif choice.isdecimal() and 1 <= int(choice) <= len(candidates):
        selected = [candidates[int(choice) - 1]]
    else:
        raise ValueError("Invalid build selection")
    for executable, name in selected:
        if executable in builds.values():
            continue
        base = name
        suffix = 2
        while name in builds:
            name = f"{base} {suffix}"
            suffix += 1
        builds[name] = executable
        print(f"Registered {name}")
    save_settings(path, settings)


def build_manager(settings: dict, path: Path) -> None:
    builds = settings.setdefault("builds", {})
    while True:
        print("\nDefault:", settings.get("solstice", ""))
        for name, executable in sorted(builds.items()):
            print(f"  {name}: {executable}")
        print("I. Inspect build metadata / U. Check upstream for a build")
        print("C. Update upstream now  P. Roll back managed build  M. Follow upstream")
        print("F. Find compiled builds under ~/src")
        print("A. Add/update build  D. Set default executable  R. Remove build  Q. Back")
        action = ask("Action").lower()
        if action in {"q", "", "b"}:
            return
        if action in {"c", "p", "m"}:
            if action == "m":
                settings["follow_upstream"] = True
                save_settings(path, settings)
            else:
                print(updater.update(path, print, force=True) if action == "c" else updater.rollback(path))
            settings.update(load_settings(path))
            continue
        if action in {"i", "u"}:
            name = ask("Build name", "Default")
            executable = build_path(settings, name)
            info = build_info.inspect(executable, fingerprint=True)
            info.update(build_info.checkout(executable, info.get("commit"), upstream=action == "u"))
            print(json.dumps(info, indent=2))
            pause()
            continue
        if action == "f":
            discover_build_menu(settings, path)
            continue
        if action == "a":
            name = ask("Build name").strip()
            if not name or name == "Default":
                raise ValueError("Choose a nonempty name other than Default")
            executable = str(Path(ask("Executable path", builds.get(name, ""))).expanduser().resolve())
            if not is_executable(executable):
                raise ValueError(f"Not an executable: {executable}")
            builds[name] = executable
        elif action == "d":
            names = ["Default", *sorted(builds)]
            for i, name in enumerate(names, 1):
                print(f"{i}. {name}: {build_path(settings, name)}")
            choice = ask("Default build number")
            if not choice.isdecimal() or not 1 <= int(choice) <= len(names):
                raise ValueError("Invalid build number")
            executable = build_path(settings, names[int(choice) - 1])
            if not is_executable(executable):
                raise ValueError(f"Not an executable: {executable}")
            settings["solstice"] = executable
            if names[int(choice) - 1] != "Default":
                settings["follow_upstream"] = False
        elif action == "r":
            name = ask("Build name to remove")
            if name not in builds:
                raise ValueError("Unknown build")
            del builds[name]
        else:
            continue
        save_settings(path, settings)


def start_vm(vm: Path, settings: dict, settings_path: Path,
             selected_build: tuple[str, str] | None = None) -> None:
    require_mutable(vm)
    build, executable = selected_build if selected_build is not None else ("Default", build_path(settings, "Default"))
    if not is_executable(executable):
        raise ValueError("Solstice executable not found; configure its path from Settings")
    port = console_port(read_chassis(vm))
    if port is None:
        raise ValueError("This VM has no configured console")
    if not port_is_available(port):
        raise ValueError(f"Port {port} is already in use (perhaps another Solstice VM is running)")
    defaults = settings.setdefault("boot", {}).get(str(vm.resolve()), {})
    cfg = read_chassis(vm)
    if is_system38(cfg):
        ipl = ask("System/38 rotary setting", defaults.get("ipl", "50")).upper()
        if ipl not in SYSTEM38_IPL_SETTINGS:
            raise ValueError("Invalid System/38 rotary setting")
        keyswitch = None
    else:
        ipl = ask("IPL type (A, B, C, D)", defaults.get("ipl", "A")).upper()
        keyswitch = ask("Keyswitch (N=normal, M=manual)", defaults.get("keyswitch", "N")).upper()
    has_tape = bool(cfg.get("tape", {}).get("type"))
    has_optical = bool(cfg.get("optical", {}).get("type"))
    if ipl == "D" and has_tape and has_optical:
        preferred = defaults.get("d_source")
        default_source = "O" if defaults.get("cdrom") and (preferred == "Optical" or not defaults.get("tape")) else "T"
        source = ask("D IPL source (T=tape, O=optical)", default_source).upper()
        if source not in {"T", "O"}:
            raise ValueError("Choose T or O for the D IPL source")
        has_tape = source == "T"
        has_optical = source == "O"
    tape = select_tape(defaults.get("tape", ""),
                       Path(settings.get("media_root") or default_media_root()).expanduser()) if has_tape else ""
    if tape:
        tape = str(Path(tape).expanduser().resolve())
        if not Path(tape).is_file():
            raise ValueError(f"Tape file not found: {tape}")
    cdrom = select_optical(defaults.get("cdrom", ""), Path(settings["media_root"]).expanduser()) if has_optical else ""
    if cdrom:
        cdrom = str(Path(cdrom).expanduser().resolve(strict=True))
        if not Path(cdrom).is_file():
            raise ValueError("Optical disc must be a file")
    executable = str(Path(shutil.which(executable) or executable).expanduser().resolve())
    command = configured_boot_command(settings, executable, vm, ipl, keyswitch, tape, cdrom=cdrom)
    print(f"Build: {build}")
    print(f"\nConsole: {read_chassis(vm).get('listen', {}).get('addresses', ['127.0.0.1'])} port {port}")
    print(f"Command: {display_command(command)}")
    print("1. Foreground: show the operator log here; menu waits until VM exits")
    print("2. Background: write the operator log to a file; return to the menu")
    mode = ask("Launch mode", "1")
    if mode not in {"1", "2"}:
        print("Cancelled")
        return
    if not confirm("Boot this VM now?"):
        return
    remember_boot_options(settings, vm, ipl, keyswitch, tape, cdrom)
    save_settings(settings_path, settings)
    protocol = hw.console_protocol(cfg)
    console_hint = (hw.twx1_instructions(console_host(cfg), port) if protocol == "TWX1"
                    else f"Connect with {protocol} at {console_host(cfg)}:{port} ({console_device(cfg)}).")
    if mode == "1":
        print(f"\n{console_hint}")
        print("IMPORTANT: Shut down OS/400 normally before stopping Solstice.\n")
        provenance = build_info.provenance(executable, read_chassis(vm))
        process = subprocess.Popen(command, cwd=vm)
        settings.setdefault("sessions", []).append({**provenance, "vm": str(vm.resolve()), "pid": process.pid,
                                                    "build": build, "executable": executable, "command": command,
                                                    "started": datetime.now().isoformat(timespec="seconds")})
        save_settings(settings_path, settings)
        maybe_launch_terminal(vm, settings, process)
        returncode = process.wait()
        print(f"\nSolstice exited with status {returncode}")
    else:
        process, log_path = boot_background(vm, settings, settings_path, build, executable, ipl, keyswitch, tape, cdrom=cdrom)
        print(f"Started PID {process.pid}; operator log: {log_path}")
        print(console_hint)
        maybe_launch_terminal(vm, settings, process, interactive=True)
        print("Do not forcibly terminate the emulator while OS/400 is running.")


def remember_boot_options(settings, vm, ipl, keyswitch, tape, cdrom=""):
    """Update launch defaults without erasing the desktop's per-VM preference."""
    boot = settings.setdefault("boot", {})
    key = str(vm.resolve())
    previous = boot.get(key, {})
    options = {"ipl": ipl, "keyswitch": keyswitch, "tape": tape}
    if "skip_native_validation" in previous:
        options["skip_native_validation"] = previous["skip_native_validation"] is True
    if cdrom:
        options["cdrom"] = cdrom
    boot[key] = options


def boot_background(vm, settings, settings_path, build, executable, ipl=None, keyswitch=None,
                    tape="", *, remember_default=False, cdrom="", resume=False):
    """Shared noninteractive background launch; caller confirms the IPL."""
    from solstice_media_manager import machine_state
    require_mutable(vm)
    if machine_state(vm) != "stopped":
        raise ValueError("VM must be stopped")
    if not is_executable(executable):
        raise ValueError("Solstice executable unavailable")
    executable = str(Path(shutil.which(executable) or executable).expanduser().resolve())
    config = read_chassis(vm)
    if resume and not snapshot_resume_available(vm, config):
        raise ValueError("Snapshot resume requires a compatible machine prepared by Solstice init --from")
    port = console_port(config)
    if port is None or not port_is_available(port):
        raise ValueError("Console port unavailable")
    if tape:
        tape = str(Path(tape).expanduser().resolve(strict=True))
        if not Path(tape).is_file():
            raise ValueError("Tape must be a file")
    if cdrom:
        cdrom = str(Path(cdrom).expanduser().resolve(strict=True))
        if not read_chassis(vm).get("optical", {}).get("type") or not Path(cdrom).is_file():
            raise ValueError("Optical media requires a configured optical drive and an existing file")
    command = configured_boot_command(settings, executable, vm, ipl, keyswitch, tape, cdrom=cdrom, resume=resume)
    if not resume:
        remember_boot_options(settings, vm, ipl, keyswitch, tape, cdrom)
        save_settings(settings_path, settings)
    logs = vm / "launcher-logs"
    logs.mkdir(exist_ok=True)
    log_path = logs / ("boot-" + datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + uuid4().hex[:4] + ".log")
    options = {"start_new_session": True} if os.name != "nt" else {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}
    provenance = build_info.provenance(executable, config)
    with log_path.open("x", encoding="utf-8") as log:
        try:
            process = subprocess.Popen(command, cwd=vm, stdin=subprocess.DEVNULL,
                                       stdout=log, stderr=subprocess.STDOUT, **options)
        except OSError as exc:
            log.write(f"Solstice launch failed: {exc}\n")
            raise RuntimeError(f"Could not start Solstice: {exc}\nOperator log: {log_path}") from exc
    if remember_default:
        preferences = settings.setdefault("vm_builds", {})
        if build == "Default" and settings.get("follow_upstream", updater.supported()):
            preferences.pop(str(vm.resolve()), None)
        else:
            preferences[str(vm.resolve())] = {"build": build, "executable": executable}
    settings.setdefault("sessions", []).append({**provenance, "vm": str(vm.resolve()), "pid": process.pid,
                                                "build": build, "executable": executable,
                                                "log": str(log_path), "command": command, "started": datetime.now().isoformat(timespec="seconds")})
    try:
        save_settings(settings_path, settings)
    except OSError as exc:
        raise RuntimeError(f"VM started as PID {process.pid}, but session metadata could not be saved: {exc}") from exc
    return process, log_path



def session_alive(pid: int) -> bool:
    if os.name == "nt":
        try:
            command = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV"],
                                     capture_output=True, text=True, check=True)
            return str(pid) in command.stdout
        except (OSError, subprocess.CalledProcessError):
            return False
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def sessions_menu(settings: dict) -> None:
    records = settings.get("sessions", [])[-15:]
    if not records:
        print("No sessions recorded by this launcher")
        return
    print("\nPreviously started sessions (PID may have been recycled):")
    for number, session in enumerate(records, 1):
        pid = session.get("pid", -1)
        alive = session_alive(pid) if isinstance(pid, int) and pid > 0 else False
        print(f"{number:2d}. {Path(session.get('vm', '?')).name:<29} "
              f"PID {pid:<7} {'process exists' if alive else 'not running'}  {session.get('started', '')}")
    selection = ask("Number to display the last 35 log lines (Enter to return)")
    if selection.isdecimal() and 1 <= int(selection) <= len(records):
        logfile = Path(records[int(selection) - 1]["log"])
        try:
            with logfile.open(encoding="utf-8", errors="replace") as handle:
                print("".join(deque(handle, maxlen=35)))
        except OSError as exc:
            print(f"Cannot read log: {exc}")


def clone_menu(vm: Path, root: Path) -> None:
    print("\nClone only a fully powered-off VM (no active IPL or OS/400 writes).")
    name = ask("Name for the test VM", vm.name + "-test")
    if not NAME_PATTERN.fullmatch(name) or name.startswith("."):
        raise ValueError("Use letters, digits, dash, underscore or dot; no paths")
    target = root / name
    if target.exists() or target.is_symlink():
        raise FileExistsError(f"Already exists; will not overwrite: {target}")
    source_port = console_port(read_chassis(vm))
    new_port = suggest_port(root, source_port + 1) if source_port is not None else None
    print(f"Source: {vm}\nTarget: {target}\nNew console port: {new_port or '(none configured)'}")
    print("Linux and macOS use copy-on-write clones when the filesystem supports them; other platforms copy files normally.")
    if not confirm("I confirm the source VM is OFFLINE; create this clone?"):
        return
    print("Cloning; large disk images can take a while...")
    result = clone_vm(vm, target, new_port)
    print(f"Clone created: {result}")


def lineage_menu(settings: dict, vm: Path | None = None) -> None:
    import solstice_lineage as lineage
    root = Path(settings["vm_root"]).expanduser()
    while True:
        vms = list_vms(root)
        _, archived = partition_vms(root, settings)
        if vm is not None:
            print("\nLineage for " + vm.name)
            print(json.dumps(lineage.read(vm) or {"confidence": "unknown", "method": "unregistered"}, indent=2))
        else:
            print("\nVM family tree (including archived VMs)")
            print(lineage.tree(vms, archived))
        print("I. Register existing VM identities (unknown ancestry)")
        print("T. View complete family tree")
        print("P. Record historical parent with evidence")
        print("M. Preview / import historical lineage migration")
        if vm is not None:
            print("N. Edit VM notes")
        print("B. Back")
        action = ask("Select").lower()
        if action in {"b", "q", ""}:
            return
        if action == "i":
            if confirm("Create metadata for unregistered VMs without guessing ancestry?"):
                for item in vms:
                    lineage.ensure(item)
        elif action == "t":
            print(lineage.tree(vms, archived))
            pause()
        elif action == "n" and vm is not None:
            data = lineage.ensure(vm)
            notes = ask("Notes (or - to clear)", data.get("notes", ""))
            data["notes"] = "" if notes == "-" else notes
            lineage.write(vm, data)
        elif action == "m":
            filename = ask("Migration JSON path (blank to cancel)")
            if not filename.strip():
                continue
            document = json.loads(Path(filename).expanduser().read_text(encoding="utf-8"))
            plan = lineage.migration_plan(vms, document)
            for entry, status in plan:
                print(f"{entry['vm']}: {status}; {entry['method']} ({entry['confidence']})")
                if entry.get("parent"):
                    print(f"  Parent: {entry['parent']}")
                for component, source in entry.get("components", {}).items():
                    print(f"  {component}: {source}")
                print(f"  Evidence: {entry['evidence']}")
            if any(status == "ready" for _, status in plan) and confirm("Apply ready entries only?"):
                lineage.apply_migration(vms, document)
                print("Migration applied.")
            pause()
        elif action == "p":
            for i, item in enumerate(vms, 1):
                print(f"{i}. {item.name}")
            def pick(prompt):
                value = ask(prompt)
                if not value.isdecimal() or not 1 <= int(value) <= len(vms):
                    raise ValueError("Invalid VM number")
                return vms[int(value) - 1]
            child = vm if vm is not None else pick("Child VM number")
            parent = pick("Parent VM number")
            confidence = ask("Confidence (confirmed/inferred)", "inferred").lower()
            evidence = ask("Supporting evidence (command, log, conversation or notes)")
            if confirm(f"Record {child.name} as a clone of {parent.name}?"):
                lineage.assign_parent(child, parent, vms, confidence, evidence)


def vm_menu(vm: Path, settings: dict, settings_path: Path) -> None:
    selected_build = ("Default", build_path(settings, "Default"))
    while True:
        print("\n" + "=" * 72)
        print(vm_summary(vm))
        print(f"Selected build: {selected_build[0]}")
        print(f"Executable:     {selected_build[1] or 'NOT CONFIGURED'}")
        protected = is_template(vm)
        if protected:
            print("PROTECTED TEMPLATE — clone before booting")
        print("1. Boot VM" + (" [blocked]" if protected else ""))
        print("2. Clone offline VM for testing")
        print("3. Change console TCP port")
        print("4. Change main storage (RAM)")
        print("5. Change listen/bind address")
        print("6. View complete VM details")
        print("7. Display chassis.toml")
        print("8. Launch terminal emulator for this VM's console")
        print("9. Select Solstice build (temporary override)")
        print("H. Hardware configuration editor" + (" [blocked]" if protected else ""))
        try:
            mode = hw.mfiop_mode(read_chassis(vm), vm)
        except (OSError, ValueError):
            mode = None
        if mode in ("own", "implicit-own"):
            print("P. B10 hardware panel")
        print("A. Archive this VM (hide from active list)")
        print("R. Rename offline VM (preserve template protection)")
        print("L. View VM lineage and notes")
        print("T. " + ("Remove template protection" if protected else "Protect as template"))
        print("B. Back to VM list")
        choice = ask("Select").lower()
        if choice in {"b", "q", ""}:
            return
        try:
            if choice == "1":
                start_vm(vm, settings, settings_path, selected_build)
            elif choice == "p" and mode in ("own", "implicit-own"):
                from solstice_guest import panel_operation, panel_status, target_for
                target = target_for(vm, panel=True)
                state = panel_status(target)
                print(f"Panel: {state.get('panel_display')}   Keylock: {state.get('keylock')}   IPL: {state.get('ipl_type')}")
                action = ask("U=Select Up, D=Select Down, E=Enter, O=Delayed Off, K=keylock, I=IPL type, F=function")
                keys = {"u": "select-up", "d": "select-down", "e": "enter", "o": "delayed-off"}
                action = action.lower()
                if action in keys and (action != "o" or confirm("Request delayed guest power-down?")):
                    print(*panel_operation(target, "key", keys[action]).get("said", []), sep="\n")
                elif action in ("k", "i", "f"):
                    request, prompt = {"k": ("keylock", "M or N"), "i": ("ipl-type", "A, B, C or D"),
                                       "f": ("cpfunction", "Decimal function 0–255")}[action]
                    value = ask(prompt).upper()
                    if value:
                        print(*panel_operation(target, request, int(value) if action == "f" else value).get("said", []), sep="\n")
            elif choice == "t":
                if confirm(("Remove template protection from " if protected else "Protect as template: ") + vm.name + "?"):
                    set_template(vm, not protected)
                    continue
            elif choice == "h":
                from solstice_editor_menu import hardware_menu
                hardware_menu(vm, selected_build[1], Path(settings["vm_root"]).expanduser())
            elif choice == "l":
                lineage_menu(settings, vm)
            elif choice == "a":
                if confirm(f"Archive {vm.name} without moving or deleting any files?"):
                    set_vm_archived(vm, settings, settings_path, True)
                    return
            elif choice == "r":
                from solstice_rename import rename_vm
                name = ask("New VM name", vm.name)
                if name != vm.name and confirm(f"Rename {vm.name} to {name}?"):
                    rename_vm(vm, name, settings_path)
                    settings.clear()
                    settings.update(load_settings(settings_path))
                    return
            elif choice == "9":
                candidate = choose_build(vm, settings)
                if not is_executable(candidate[1]):
                    raise ValueError(f"Not an executable: {candidate[1]}")
                selected_build = candidate
                continue
            elif choice == "2":
                clone_menu(vm, Path(settings["vm_root"]).expanduser())
            elif choice in {"3", "4", "5"}:
                print("Make chassis changes only while this VM is shut down.")
                if not confirm("I confirm this VM is powered OFF; continue?"):
                    continue
                from solstice_media_manager import machine_state
                if machine_state(vm) != "stopped":
                    raise ValueError("VM must be stopped; running or unknown state refused")
                if choice == "3":
                    change_port(vm, Path(settings["vm_root"]).expanduser())
                elif choice == "4":
                    change_memory(vm, selected_build[1])
                else:
                    change_bind(vm)
            elif choice == "6":
                print_details(vm)
            elif choice == "7":
                print("\n" + (vm / "chassis.toml").read_text(encoding="utf-8"))
            elif choice == "8":
                displays = hw.console_displays(read_chassis(vm))
                display = displays[0] if len(displays) == 1 and not displays[0].primary else None
                if len(displays) > 1:
                    for i, item in enumerate(displays, 1):
                        print(f"{i}. {item.label}")
                    answer = ask("Display number (Enter for primary)", "1")
                    if not answer.isdecimal() or not 1 <= int(answer) <= len(displays):
                        raise ValueError("Choose a display number")
                    display = displays[int(answer) - 1]
                launch_terminal(vm, settings, interactive=True, display=display)
            else:
                continue
        except (OSError, ValueError, RuntimeError, subprocess.CalledProcessError) as exc:
            print(f"Error: {exc}")
        pause()


def tn5250_settings_menu(settings: dict, path: Path) -> None:
    profiles = terminal_profiles(settings)
    print("\n1. 5250ng (graphical)\n2. tn5250 (curses)")
    mode = {"1": "5250ng", "2": "tn5250"}.get(ask("Client number (Enter to cancel)"))
    if not mode:
        return
    previous = profiles[mode]
    print(f"Install {mode} from {TN5250_CLIENTS[mode]}.")
    executable = ask(f"{mode} executable (blank or '-' to search PATH)", previous["command"])
    wrapper = ""
    if mode == "tn5250":
        wrapper = ask("Terminal wrapper path (blank or '-' for current TTY / xterm)",
                      previous.get("wrapper", ""))
    auto = ask("Open console after IPL? (y/n)", "y" if previous.get("auto_launch") else "n").lower()
    if auto not in {"y", "n"}:
        raise ValueError("Enter y or n")
    terminal = tn5250_client_settings(mode, "" if executable == "-" else executable,
                                      auto == "y", "" if wrapper == "-" else wrapper)
    settings.update(terminal=terminal, terminal_profiles=profiles)
    settings.setdefault("tterm", {})["enabled"] = False
    save_settings(path, settings)


def terminal_settings_menu(settings: dict, path: Path) -> None:
    remember_terminal_configuration(settings)
    mode = terminal_mode(settings)
    current = settings["terminal_profiles"].get("tterm" if mode == "tterm" else "custom", {})
    print("\nConfigure a terminal emulator launch command for all VMs.")
    print("Placeholders: {host}, {port}, {address}, {terminal_type}, {vm_name}, {target_os}")
    print("  {address} becomes 127.0.0.1:2325 (or [::1]:2325 for IPv6).")
    print("  {target_os} is the VM catalog target release, e.g. V3R2M0, or Unknown.")
    print("Example template: your-terminal-client --connect {address}")
    print("Use quotes around paths with spaces. Commands run without a shell.")
    print("For a text-only terminal client, launch it through a terminal-window program.")
    name = ask("Terminal emulator name", current.get("name", ""))
    command = ask("Launch command template (or '-' to disable)", current.get("command", ""))
    if command == "-":
        settings["terminal"] = {"name": "", "command": "", "auto_launch": False}
        if settings.get("tterm", {}).get("enabled"):
            settings["tterm"]["enabled"] = False
        save_settings(path, settings)
        print("Terminal emulator integration disabled")
        return
    if not command:
        print("No command entered; configuration unchanged")
        return
    example = terminal_command(command, "127.0.0.1", 2325, Path("example-vm"))
    print("Preview: " + display_command(example))
    answer = ask("Auto-launch console after a VM boots? (y/n)",
                 "y" if current.get("auto_launch") else "n").lower()
    if answer not in {"y", "n"}:
        raise ValueError("Enter y or n for auto-launch")
    if settings.get("tterm", {}).get("enabled"):
        try:
            tterm_managed_template(command)
        except ValueError:
            if not confirm("This command is not a supported managed TTerm launch. Disable profile creation?"):
                return
            settings["tterm"]["enabled"] = False
            print("Managed TTerm profile creation disabled because the launch command is incompatible")
    settings["terminal"] = {"name": name, "command": command, "auto_launch": answer == "y"}
    save_settings(path, settings)
    print("Terminal emulator configuration saved")


def tterm_settings_menu(settings: dict, path: Path) -> None:
    """Opt in to generating per-port TTerm profiles from an existing 3179-2 profile."""
    remember_terminal_configuration(settings)
    current = settings.get("tterm", {})
    suggested_db = str(Path.home() / ".config" / "tterm" / "tterm.db")
    print("\nTTerm for Linux: automatic 3179-2 console profiles")
    print("Profiles copy the selected template's IBM 5250 keyboard map, colors and settings.")
    print("Profile name templates support {port}, {vm_name}, and {target_os}. Existing profiles are never changed.")
    print("The SQLite database is backed up before inserting a new profile.")
    if current.get("enabled"):
        print("Managed profile creation is currently enabled")
        if ask("Disable it now? (y/N)", "n").lower() == "y":
            settings["tterm"]["enabled"] = False
            save_settings(path, settings)
            print("Managed TTerm profile creation disabled (profiles preserved)")
            return
    db_path = Path(ask("TTerm tterm.db path", current.get("db_path") or suggested_db)).expanduser().resolve()
    profiles = tterm_profiles(db_path)
    suitable = [profile for profile in profiles if profile["model"] == TTERM_3179_2_MODE
                and profile["keymap_id"] is not None and profile["keymap_name"]]
    if not suitable:
        raise ValueError("No IBM 3179-2 profiles with a keyboard map found in this TTerm database")
    print("\nAvailable IBM 3179-2 templates (the keyboard map is copied unchanged):")
    for number, profile in enumerate(suitable, 1):
        print(f"{number}. {profile['name']}  [keyboard: {profile['keymap_name']}]")
    preferred = current.get("template") or ""
    default_number = next((str(i) for i, profile in enumerate(suitable, 1)
                           if profile["name"] == preferred), "1")
    selected = ask("Template number", default_number)
    if not selected.isdecimal() or not 1 <= int(selected) <= len(suitable):
        raise ValueError("Invalid TTerm template selection")
    template = suitable[int(selected) - 1]["name"]
    prefix = current.get("prefix") or "Solstice"
    try:
        default_name = tterm_managed_template(settings["terminal_profiles"]["tterm"].get("command", ""))
    except ValueError:
        default_name = prefix + " {target_os} - {port}"
    profile_template = ask("Generated profile name template", default_name)
    command = f'ttermlinux -p "{profile_template}"'
    tterm_managed_template(command)
    print(f"Launch command: {command}")
    print(f"Template: {template} (5250 model code {TTERM_3179_2_MODE}, "
          f"keyboard: {suitable[int(selected) - 1]['keymap_name']})")
    if not confirm("Enable profile generation and set TTerm as the terminal emulator?"):
        return
    current_terminal = settings["terminal_profiles"]["tterm"]
    answer = ask("Auto-launch TTerm when a VM boots? (y/n)",
                 "y" if current_terminal.get("auto_launch") else "n").lower()
    if answer not in {"y", "n"}:
        raise ValueError("Enter y or n for auto-launch")
    settings["tterm"] = {"enabled": True, "db_path": str(db_path),
                         "template": template, "prefix": prefix}
    settings["terminal"] = {"name": "TTerm for Linux", "command": command,
                             "auto_launch": answer == "y"}
    save_settings(path, settings)
    print("TTerm integration enabled. The database will first change when a console is launched.")


def settings_menu(settings: dict, path: Path) -> None:
    print(f"\nVM root:    {settings['vm_root']}")
    print(f"Executable: {settings['solstice'] or '(not found)'}")
    print(f"Media:      {settings.get('media_root') or default_media_root()}")
    terminal = settings.get("terminal", {})
    print(f"Terminal:   {terminal.get('name') or '(not configured)'}; auto-launch={terminal.get('auto_launch', False)}")
    print(f"Managed TTerm profiles: {'enabled' if settings.get('tterm', {}).get('enabled') else 'disabled'}")
    print("1. Set VM root directory")
    print("2. Set Solstice executable")
    print("6. Manage named Solstice builds")
    print("7. Toggle automatic upstream updates (currently " + ("on" if settings.get("auto_update", True) else "off") + ")")
    print("3. Configure terminal emulator")
    print("4. Configure TTerm automatic profiles")
    print("8. Configure em34xx automatic profiles")
    print("9. Configure 5250ng or tn5250")
    print("5. Set shared media directory (tapes and original disks)")
    print("B. Back")
    selection = ask("Select").lower()
    if selection == "1":
        directory = Path(ask("Full VM parent directory", settings["vm_root"])).expanduser().resolve()
        if not directory.is_dir():
            raise ValueError(f"Directory does not exist: {directory}")
        settings["vm_root"] = str(directory)
        save_settings(path, settings)
    elif selection == "2":
        executable = ask("Full path to Solstice executable", settings["solstice"])
        expanded = Path(executable).expanduser()
        candidate = str(expanded.resolve()) if expanded.is_file() else executable
        if not is_executable(candidate):
            raise ValueError(f"Not an executable: {candidate}")
        settings["solstice"] = candidate
        settings["follow_upstream"] = False
        save_settings(path, settings)
    elif selection == "7":
        settings["auto_update"] = not settings.get("auto_update", True)
        save_settings(path, settings)
    elif selection == "6":
        build_manager(settings, path)
    elif selection == "3":
        terminal_settings_menu(settings, path)
    elif selection == "4":
        tterm_settings_menu(settings, path)
    elif selection == "9":
        tn5250_settings_menu(settings, path)
    elif selection == "8":
        remember_terminal_configuration(settings)
        previous = settings["terminal_profiles"]["em34xx"]
        executable = ask("em34xx executable", previous.get("command") or EM34XX_DEFAULT_EXECUTABLE)
        auto = ask("Auto-launch em34xx after IPL? (y/n)", "y" if previous.get("auto_launch", True) else "n").lower()
        if auto not in {"y", "n"}:
            raise ValueError("Enter y or n")
        settings["terminal"] = em34xx_settings(executable, auto == "y")
        settings.setdefault("tterm", {})["enabled"] = False
        save_settings(path, settings)
    elif selection == "5":
        directory = Path(ask("Shared media directory",
                             settings.get("media_root") or str(default_media_root()))).expanduser().resolve()
        if not directory.is_dir():
            raise ValueError(f"Media directory does not exist: {directory}")
        settings["media_root"] = str(directory)
        save_settings(path, settings)


def run() -> int:
    parser = argparse.ArgumentParser(description="Text-mode launcher for Solstice AS/400 VMs")
    parser.add_argument("--vm-root", type=Path, help="Directory containing Solstice VM directories")
    parser.add_argument("--solstice", help="Full path to the Solstice executable")
    parser.add_argument("--config", type=Path, default=default_settings_path(), help="Launcher settings JSON path")
    args = parser.parse_args()
    settings_path = args.config.expanduser()
    settings = load_settings(settings_path)
    if args.vm_root:
        settings["vm_root"] = str(args.vm_root.expanduser().resolve())
    if args.solstice:
        settings["solstice"] = args.solstice
        settings["follow_upstream"] = False
    if args.vm_root or args.solstice:
        save_settings(settings_path, settings)
    if updater.supported() and settings["auto_update"] and settings["follow_upstream"]:
        try:
            print(updater.update(settings_path, print))
        except (OSError, RuntimeError) as exc:
            print(f"Solstice update: {exc}")
        settings.update(load_settings(settings_path))

    while True:
        root = Path(settings["vm_root"]).expanduser()
        vms, archived = partition_vms(root, settings)
        print("\n" + "=" * 72)
        print(APP_NAME + "  (Python 3.11+, no third-party packages)")
        print(f"VM root: {root}")
        print(f"Solstice: {settings.get('solstice') or 'NOT CONFIGURED'}")
        if not root.is_dir():
            print("VM root does not exist. Use S to configure it.")
        import solstice_lineage
        relationships = solstice_lineage.menu_relationships(vms + archived, archived)
        for number, vm in enumerate(vms, 1):
            template_label = "  [TEMPLATE]" if is_template(vm) else ""
            print(f"{number:2d}. {vm_summary(vm)}  {solstice_lineage.menu_date(vm)}{template_label}")
            details = relationships.get(vm, [])
            for index, detail in enumerate(details):
                connector = "└─" if index == len(details) - 1 else "├─"
                print(f"    {connector} {detail}")
        if not vms:
            print("(No active VMs found)")
        print("N. Create new VM     M. Tape Media Manager     S. Settings / paths")
        print(f"A. VM Archive ({len(archived)} archived)    B. Build Manager")
        print("L. VM Lineage     R. Recent launch sessions     Q. Quit")
        selection = ask("Select a VM number or command").lower()
        if selection in {"q", "exit"}:
            return 0
        try:
            if selection == "s":
                settings_menu(settings, settings_path)
            elif selection == "l":
                lineage_menu(settings)
            elif selection == "a":
                archive_menu(settings, settings_path)
            elif selection == "b":
                build_manager(settings, settings_path)
            elif selection == "m":
                import solstice_media_manager
                solstice_media_manager.media_menu(settings)
            elif selection == "n":
                new_vm_menu(settings, settings_path)
                pause()
            elif selection == "r":
                sessions_menu(settings)
                pause()
            elif selection.isdecimal() and 1 <= int(selection) <= len(vms):
                vm_menu(vms[int(selection) - 1], settings, settings_path)
        except (OSError, ValueError, RuntimeError, sqlite3.Error) as exc:
            print(f"Error: {exc}")
            pause()


if __name__ == "__main__":
    try:
        sys.exit(run())
    except KeyboardInterrupt:
        print("\nLauncher interrupted. Shut down any running guest OS normally.")
        sys.exit(130)
