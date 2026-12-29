"""Import an offline Solstice directory without modifying its source."""
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import tomllib
import solstice_hardware as hw
import solstice_meridian as meridian

import solstice_launcher as core
import solstice_lineage as lineage
import solstice_media_manager as media
from solstice_editor import set_value


@dataclass(frozen=True)
class Port:
    section: str
    key: str
    old: int
    new: int


@dataclass(frozen=True)
class Plan:
    source: Path
    target: Path
    identity: tuple
    chassis: bytes
    ports: tuple
    model: str
    release: str
    protected: bool
    tap: str


def endpoints(config):
    """Known Solstice listener fields, not disk or guest network addresses."""
    for group in ("station", "twinax_station", "work_station"):
        for name, unit in config.get(group, {}).items():
            if isinstance(unit, dict) and "port" in unit:
                yield group + "." + json.dumps(name), "port", unit["port"]
    if "control_port" in config.get("listen", {}):
        yield "listen", "control_port", config["listen"]["control_port"]


def reserved_ports(root):
    result = set()
    for vm in core.list_vms(root):
        try:
            result.update(hw.listener_ports(core.read_chassis(vm)))
        except (OSError, ValueError, TypeError, AttributeError):
            continue
    return result


def check_udp_import(config, root):
    """Preserve confirmed local binds; never remap a pseudowire or its peer silently."""
    desired = hw.udp_endpoints(config)
    for i, endpoint in enumerate(desired):
        if any(hw.udp_overlap(endpoint, other) for other in desired[:i]):
            raise ValueError("Duplicate UDP endpoints in imported chassis")
        for vm in core.list_vms(root):
            other = hw.udp_endpoints(core.read_chassis(vm))
            if any(hw.udp_overlap(endpoint, existing) for existing in other):
                raise ValueError(f"UDP endpoint already reserved by {vm.name}: {endpoint}")
        if endpoint[1] < 1024 or not core.udp_port_is_available(*endpoint):
            raise ValueError(f"UDP endpoint unavailable; review the pseudowire before importing: {endpoint}")


def choose_port(used, start):
    start = max(1024, min(65535, start))
    for p in (*range(start, 65536), *range(1024, start)):
        if p not in used and core.port_is_available(p):
            return p
    raise ValueError("No available TCP listener port")


def check_source(source):
    if not source.is_dir() or (source / "chassis.toml").is_symlink() or not (source / "chassis.toml").is_file():
        raise ValueError("Select a directory containing a regular chassis.toml")
    lock = source / ".lock"
    if lock.is_symlink() or (lock.exists() and not lock.is_file()):
        raise ValueError("Source has an invalid machine lock")
    if media.machine_state(source) != "stopped":
        raise ValueError("Source VM must be stopped (running or unknown state)")
    cfg = core.read_chassis(source)
    if not isinstance(cfg.get("machine"), dict):
        raise ValueError("Missing [machine] chassis declaration")
    core.validate_clone_storage(source)
    for disk in cfg.get("disk_unit", {}).values():
        with (source / disk["image"]).open("rb") as stream:
            header = stream.read(80)
        if header[:4] == core.QCOW2_MAGIC:
            # Reject backing chains and external data files rather than
            # silently copying a disk whose data lives elsewhere.
            version = int.from_bytes(header[4:8], "big")
            if len(header) < 72 or version not in (2, 3):
                raise ValueError("Unrecognized QCOW2 header: " + disk["image"])
            if int.from_bytes(header[8:16], "big") or int.from_bytes(header[16:20], "big"):
                raise ValueError("QCOW2 backing files are not supported for import: " + disk["image"])
            if version == 3 and (len(header) < 80 or int.from_bytes(header[72:80], "big") & 4):
                raise ValueError("QCOW2 external data files are not supported for import: " + disk["image"])
    for unit in cfg.get("printer", {}).values():
        output = unit.get("output")
        if isinstance(output, str) and (Path(output).is_absolute() or
                                        not (source / output).resolve().is_relative_to(source)):
            raise ValueError("External printer output path; make the source portable first: " + output)
    return cfg


def plan_import(source, root, name, console_port=None):
    source = Path(source).expanduser().resolve(strict=True)
    root = Path(root).expanduser().resolve(strict=True)
    if not root.is_dir():
        raise ValueError("Configured VM root is not a directory")
    if not core.NAME_PATTERN.fullmatch(name):
        raise ValueError("Invalid VM name; use letters, numbers, dots, underscores and hyphens")
    target = root / name
    if target.exists() or target.is_symlink():
        raise FileExistsError("Destination already exists: " + str(target))
    if root.is_relative_to(source) or source.is_relative_to(target):
        raise ValueError("Cannot import into or over the source directory")
    cfg = check_source(source)
    original = (source / "chassis.toml").read_bytes()
    info = source.stat()
    data = lineage.read(source) or {}
    changes = map_ports(cfg, root, console_port)
    return Plan(source, target, (info.st_dev, info.st_ino), original, tuple(changes),
                str(cfg["machine"].get("model", "Unknown")),
                str(data.get("target_os400_release") or ""),
                core.is_template(source), str(cfg.get("lan", {}).get("tap") or ""))


def map_ports(cfg, root, console_port=None):
    check_udp_import(cfg, root)
    declared = list(endpoints(cfg))
    occupied = reserved_ports(root)
    assigned = set()
    changes = []
    # Reserve the explicitly chosen console first, even if another station
    # occurs earlier in TOML order.
    console = hw.console_toml_section(cfg)
    declared.sort(key=lambda p: p[:2] != (console, "port"))
    kind, _, sdlc_port = hw.sdlc_endpoint(cfg.get("mfiop", {}).get("line"))
    if kind == "listen":
        if sdlc_port in occupied or not core.port_is_available(sdlc_port):
            raise ValueError("6152 listener port is unavailable; choose a different endpoint before importing")
        assigned.add(sdlc_port)
    for port in meridian.listener_ports(cfg):
        if port in occupied or port in assigned or port < 1024 or not core.port_is_available(port):
            raise ValueError("Meridian listener port is unavailable; review the endpoint before importing")
        assigned.add(port)
    for section, key, old in declared:
        if type(old) is not int or not 1 <= old <= 65535:
            raise ValueError("Invalid listener port in " + section)
        requested = console_port if section == console and console_port is not None else old
        used = occupied | assigned
        if console_port is not None and section == console:
            if type(requested) is not int or not 1024 <= requested <= 65535 or requested in used or not core.port_is_available(requested):
                raise ValueError("Requested console port is unavailable")
        elif requested < 1024 or requested in used or not core.port_is_available(requested):
            requested = choose_port(used, old)
        assigned.add(requested)
        changes.append(Port(section, key, old, requested))
    return tuple(changes)


def check_tree(source, allow_linked_cache=False):
    """Copy ordinary files and internal relative symlinks only.

    Local imports may replace the disposable root cache symlink used by
    solstice-qa. Never follow it or relax checks on any other path.
    """
    for directory, dirs, files in os.walk(source, followlinks=False):
        for name in dirs + files:
            path = Path(directory) / name
            mode = path.lstat().st_mode
            if stat.S_ISLNK(mode):
                if allow_linked_cache and path == source / "cache":
                    continue
                link = Path(os.readlink(path))
                if link.is_absolute() or not path.resolve().is_relative_to(source):
                    raise ValueError("External or absolute symbolic link: " + str(path))
            elif not (stat.S_ISREG(mode) or stat.S_ISDIR(mode)):
                raise ValueError("Special file cannot be imported: " + str(path))
    if sys.platform.startswith("linux"):
        # The selected source may itself be a mounted backup volume; do not
        # traverse additional mount points underneath it.
        import re
        for line in Path("/proc/self/mountinfo").read_text().splitlines():
            mount = Path(re.sub(r"\\([0-7]{3})", lambda m: chr(int(m[1], 8)), line.split()[4]))
            if mount != source and mount.is_relative_to(source):
                raise ValueError("Nested mount point in source: " + str(mount))


@contextmanager
def source_lock(source):
    """Hold an existing machine flock without creating a file on the source."""
    lock = source / ".lock"
    if not lock.exists():
        yield
        if lock.exists() or lock.is_symlink():
            raise ValueError("Source machine lock appeared during import; copy not published")
        return
    if media.fcntl is None:
        raise ValueError("Cannot verify the existing source machine lock")
    fd = os.open(lock, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise ValueError("Invalid source machine lock")
        try:
            media.fcntl.flock(fd, media.fcntl.LOCK_EX | media.fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise ValueError("Source VM is running") from exc
        if not os.path.samestat(info, lock.lstat()):
            raise ValueError("Source machine lock changed")
        yield
        if not os.path.samestat(info, lock.lstat()):
            raise ValueError("Source machine lock changed during import")
    finally:
        os.close(fd)


def publish(staged, target):
    if target.exists() or target.is_symlink():
        raise FileExistsError("Destination already exists: " + str(target))
    if sys.platform.startswith("linux") and shutil.which("mv"):
        # GNU mv -T -n never merges into or replaces an existing destination.
        subprocess.run(["mv", "-T", "-n", "--", str(staged), str(target)], check=True)
        if staged.exists():
            raise FileExistsError("Destination appeared during import: " + str(target))
    else:
        # A real VM directory is nonempty and rename cannot replace it.
        # Windows also refuses replacement of an empty destination directory.
        staged.rename(target)


def planned_console_port(plan):
    section = hw.console_toml_section(tomllib.loads(plan.chassis.decode("utf-8")))
    return next((p.new for p in plan.ports if p.section == section), None)


def import_vm(plan, prefer_reflink=True, *, qa_provenance=None):
    """Copy and publish only a complete VM; leave source and other VMs untouched."""
    source, target = plan.source, plan.target
    current = plan_import(source, target.parent, target.name, planned_console_port(plan))
    if current != plan:
        raise ValueError("Source or proposed listener mapping changed; review import again")
    check_tree(source, allow_linked_cache=True)
    staging = Path(tempfile.mkdtemp(prefix="." + target.name + ".import-", dir=target.parent))
    staged = staging / "vm"
    try:
        with source_lock(source):
            if prefer_reflink and sys.platform.startswith("linux") and shutil.which("cp"):
                subprocess.run(["cp", "-a", "--reflink=auto", "--sparse=always", "--",
                                str(source), str(staged)], check=True)
            else:
                shutil.copytree(source, staged, symlinks=True)
            if (source / "chassis.toml").read_bytes() != plan.chassis:
                raise ValueError("Source chassis changed during import")
        # Both copy methods preserve symlinks without following them.
        # Reset only the staging copy; the source and shared cache stay intact.
        cache = staged / "cache"
        if cache.is_symlink():
            cache.unlink()
            cache.mkdir()
        finish_import(staged, plan, qa_provenance=qa_provenance)
        staging.rmdir()
        return target
    except Exception as exc:
        raise RuntimeError(f"Import incomplete; inspect staging directory {staging}. "
                           f"Source was not removed: {exc}") from exc


def finish_import(staged, plan, remote_host=None, *, qa_provenance=None):
    """Validate and publish a complete staging copy, never the original."""
    source, target = plan.source, plan.target
    check_tree(staged)
    check_source(staged)
    if (staged / 'chassis.toml').read_bytes() != plan.chassis:
        raise ValueError('Copied chassis differs from confirmed source')
    # Do not carry the previous host's process-lock inode into a new VM.
    (staged / ".lock").unlink(missing_ok=True)
    text = plan.chassis.decode("utf-8")
    for p in plan.ports:
        if p.old != p.new:
            text = set_value(text, p.section, p.key, p.new)
    if text.encode("utf-8") != plan.chassis:
        (staged / "chassis.toml").write_text(text, encoding="utf-8")
    original = lineage.read(staged) or {}
    data = lineage.record(target.name, "imported VM")
    data.update(evidence="Launcher SSH import" if remote_host else "Launcher directory import", parent_id=original.get("id"),
                parent_name=original.get("name") or source.name,
                imported_from={"directory": str(source), "host": remote_host, "id": original.get("id"),
                               "created_at": original.get("created_at"), "method": original.get("method")},
                notes=original.get("notes", ""))
    if "target_os400_release" in original:
        data["target_os400_release"] = original["target_os400_release"]
    for key in ("disk_provenance", "hardware_template", "component_provenance", "qa_run"):
        if key in original:
            data[key] = original[key]
    if qa_provenance:
        data.update(evidence="Launcher retained QA machine import", qa_run=dict(qa_provenance))
        # The pack's intended release is provenance, including for a failed
        # or partial install. The source's explicit target label stays independent.
    lineage.write(staged, data)
    core.validate_clone_storage(staged)
    # Do not silently choose different ports after confirmation.
    used = reserved_ports(target.parent)
    check_udp_import(core.read_chassis(staged), target.parent)
    if any(port in used or not core.port_is_available(port) for port in hw.listener_ports(core.read_chassis(staged))):
        raise ValueError("A confirmed listener port became unavailable")
    publish(staged, target)
