"""Offline directory rename, keeping VM identity and launcher history."""
import copy
import ctypes
import os
from pathlib import Path
import stat
import sys

import solstice_launcher as core
import solstice_lineage as lineage
import solstice_media_manager as media


def supported():
    if sys.platform == "darwin":
        return hasattr(ctypes.CDLL(None), "renamex_np")
    return sys.platform.startswith("linux") and hasattr(ctypes.CDLL(None), "renameat2")


def _move(old, new):
    if sys.platform == "darwin":
        fn = ctypes.CDLL(None, use_errno=True).renamex_np
        fn.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint]
        if fn(os.fsencode(old), os.fsencode(new), 4):  # RENAME_EXCL
            err = ctypes.get_errno()
            raise OSError(err, os.strerror(err), str(new))
        return
    # Linux RENAME_NOREPLACE: never replace even an empty destination directory.
    fn = ctypes.CDLL(None, use_errno=True).renameat2
    fn.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
    fn.restype = ctypes.c_int
    if fn(-100, os.fsencode(old), -100, os.fsencode(new), 1):
        err = ctypes.get_errno()
        raise OSError(err, os.strerror(err), str(new))


def _mapped(value, old, new):
    if isinstance(value, str) and Path(value).is_absolute():
        path = Path(value)
        if path.is_relative_to(old):
            return str(new / path.relative_to(old))
    return value


def migrate(settings, old, new):
    data = copy.deepcopy(settings)
    for field in ("archived_vms", "vm_builds", "boot"):
        records = data.setdefault(field, {})
        if str(new) in records:
            raise ValueError("Destination name already has launcher preferences")
        if str(old) in records:
            records[str(new)] = records.pop(str(old))
    # Executables under the VM directory are unusual, but moving them would
    # invalidate registered paths and historical build references. Refuse.
    executables = [data.get("solstice"), *data.get("builds", {}).values()]
    executables += [record.get("executable") for record in data["vm_builds"].values() if isinstance(record, dict)]
    if any(_mapped(path, old, new) != path for path in executables):
        raise ValueError("A registered executable is inside the VM directory")
    defaults = data["boot"].get(str(new), {})
    for field in ("tape", "cdrom"):
        if field in defaults:
            defaults[field] = _mapped(defaults[field], old, new)
    for session in data.get("sessions", []):
        if not isinstance(session, dict):
            continue
        if session.get("vm") == str(new):
            raise ValueError("Destination name already has launcher session history")
        if session.get("vm") == str(old):
            session.setdefault("original_vm", str(old))
            session["vm"] = str(new)
            if "log" in session:
                session["log"] = _mapped(session["log"], old, new)
            # The original launch command and binary provenance remain historical.
    return data


def _check_references(vm):
    # Moving a sibling directory preserves ordinary relative paths. Refuse
    # absolute self-references rather than silently editing guest configuration.
    def visit(obj):
        if isinstance(obj, dict):
            for value in obj.values():
                visit(value)
        elif isinstance(obj, list):
            for value in obj:
                visit(value)
        elif isinstance(obj, str) and Path(obj).is_absolute():
            if Path(obj).resolve().is_relative_to(vm):
                raise ValueError("Chassis has an absolute internal path; normalize it before renaming: " + obj)
    visit(core.read_chassis(vm))
    for folder, dirs, files in os.walk(vm, followlinks=False):
        for name in dirs + files:
            link = Path(folder) / name
            if link.is_symlink() and Path(os.readlink(link)).is_absolute():
                if link.resolve().is_relative_to(vm):
                    raise ValueError("Absolute internal symbolic link must be normalized: " + str(link))


def rename_vm(vm, name, settings_path):
    if not supported():
        raise ValueError("Safe VM rename currently requires exclusive rename and flock")
    import fcntl
    if not core.NAME_PATTERN.fullmatch(name) or name.startswith("."):
        raise ValueError("Invalid VM name")
    settings = core.load_settings(settings_path)
    root = Path(settings["vm_root"]).expanduser().resolve()
    vm = Path(vm).absolute()
    new = root / name
    if vm.parent != root or vm.is_symlink() or vm not in core.list_vms(root):
        raise ValueError("Select a real VM directory in the configured VM root")
    if (vm / "chassis.toml").is_symlink():
        raise ValueError("Refusing symbolic-link chassis")
    if new == vm or new.exists() or new.is_symlink():
        raise ValueError("Destination already exists")
    for path in (Path(settings_path).resolve(), Path(settings["media_root"]).expanduser().resolve()):
        if path.is_relative_to(vm):
            raise ValueError("VM contains launcher settings or shared media")
    if media.machine_state(vm) != "stopped":
        raise ValueError("Shut down the VM before renaming; running or unknown state")
    identity = vm.stat()
    lock = vm / ".lock"
    fd = os.open(lock, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError("VM lock is not a private regular file")
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise ValueError("VM is running or locked") from exc
        if not os.path.samestat(vm.stat(), identity) or vm.is_symlink() or not os.path.samestat(lock.lstat(), info):
            raise ValueError("VM or lock changed during rename")
        core._reject_vm_mounts(vm)
        _check_references(vm)
        settings = core.load_settings(settings_path)
        staged = migrate(settings, vm, new)
        old_lineage = lineage.read(vm)
        _move(vm, new)
        try:
            if old_lineage is not None:
                updated = dict(old_lineage, name=name)
                lineage.write(new, updated)
            core.save_settings(settings_path, staged)
        except Exception as exc:
            try:
                if old_lineage is not None:
                    lineage.write(new, old_lineage)
                _move(new, vm)
            except Exception as rollback:
                raise RuntimeError(f"Rename metadata failed and rollback failed; inspect {new}: {rollback}") from exc
            raise
        return new
    finally:
        os.close(fd)
