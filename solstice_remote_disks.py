"""Storage-only remote transaction helpers, embedded in the SSH worker.

New attachments must be regular, private files under VM/storage; existing
archival images are not resized or reinterpreted on unrelated edits.
"""
import solstice_hardware as hw

REMOTE = ("CISC_MODELS = " + repr(tuple(hw.MODELS)) + "\nRISC_MODELS = " + repr(tuple(hw.RISC_MODELS))
          + "\nCISC_DISKS = " + repr(hw.CISC_DISKS) + "\nRISC_DISKS = " + repr(hw.RISC_DISKS)
          + "\nMODEL_200_DISKS = " + repr(hw.MODEL_200_DISKS) + "\n") + r'''
def disk_catalog(cfg):
    m = cfg.get("machine", {})
    if m.get("model") == "200":
        return MODEL_200_DISKS
    if m.get("image") == "cisc-v3r2-tape" or m.get("model") in CISC_MODELS:
        return CISC_DISKS
    if m.get("image") == "risc-i-base" or m.get("model") in RISC_MODELS:
        return RISC_DISKS
    raise ValueError("Unknown disk catalog")

def storage_dir(vm):
    storage = vm / "storage"
    if storage.is_symlink() or not storage.is_dir():
        raise ValueError("VM needs a private storage directory")
    return storage

def storage_snapshot(vm):
    try:
        storage = storage_dir(vm)
        entries = []
        for path in sorted(storage.iterdir()):
            try:
                st = path.lstat()
            except FileNotFoundError:
                continue
            entries.append({"name": path.name, "private": stat.S_ISREG(st.st_mode) and st.st_nlink == 1,
                            "size": st.st_size})
        v = os.statvfs(storage)
        return {"entries": entries, "free": v.f_bavail * v.f_frsize, "error": ""}
    except (OSError, ValueError) as exc:
        return {"entries": [], "free": 0, "error": str(exc)}

def private_disk(vm, relative):
    if not isinstance(relative, str):
        raise ValueError("Invalid disk path")
    p = Path(relative)
    if p.is_absolute() or len(p.parts) != 2 or p.parts[0] != "storage" or p.name.startswith(".") or p.as_posix() != relative:
        raise ValueError("New images must be direct children of the private VM storage directory")
    path = storage_dir(vm) / p.name
    if path.is_symlink():
        raise ValueError("Symbolic link in disk path")
    return path

def image_check(path, expected):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as handle:
        st = os.fstat(handle.fileno())
        if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
            raise ValueError("Disk must be a private regular file, without hard links")
        magic = handle.read(4)
    if magic == b"QFI\xfb":
        details = json.loads(checked(["qemu-img", "info", "--output=json", str(path)], 30))
        if (details.get("format") != "qcow2" or details.get("backing-filename")
                or details.get("full-backing-filename")
                or details.get("format-specific", {}).get("data", {}).get("data-file")):
            raise ValueError("QCOW2 shared backing or external data file refused")
        size = details.get("virtual-size")
    else:
        size = st.st_size
    current = path.lstat()
    if (current.st_dev, current.st_ino, current.st_size, current.st_mtime_ns, current.st_nlink) != (
            st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_nlink):
        raise ValueError("Disk changed during inspection")
    if type(size) is not int or size != expected:
        raise ValueError(f"Disk geometry mismatch: {path.name}; expected {expected:,} raw/virtual bytes, got {size}")

def disk_plan(vm, original, changed, blank, *, created=None):
    if not isinstance(blank, dict):
        raise ValueError("Invalid blank disk plan")
    before, after = original.get("disk_unit", {}), changed.get("disk_unit", {})
    if not isinstance(before, dict) or not isinstance(after, dict):
        raise ValueError("Invalid disk unit table")
    if before == after and not blank:
        if original.get("disk_controller") != changed.get("disk_controller"):
            raise ValueError("Disk controller may change only as part of a supported disk addition")
        return []
    if not after or len(after) > 126:
        raise ValueError("Keep at least one disk and at most 126 units")
    if sum(d.get("load_source") is True for d in after.values()) != 1:
        raise ValueError("Exactly one load source is required; select another before detaching it")
    catalog = disk_catalog(changed)
    plan, seen, used_blank, total = [], set(), set(), 0
    new_large = False
    for n, disk in after.items():
        if not isinstance(n, str) or not n.isdigit() or str(int(n)) != n or not 1 <= int(n) <= 126:
            raise ValueError("Disk unit number must be 1–126")
        if not isinstance(disk, dict) or not isinstance(disk.get("image"), str):
            raise ValueError("Invalid disk unit")
        relative = disk["image"]
        # Validate new paths before resolving aliases for duplicate detection.
        path = private_disk(vm, relative) if n not in before else None
        resolved = (vm / relative).resolve()
        if resolved in seen:
            raise ValueError("Duplicate disk image")
        seen.add(resolved)
        if n in before:
            if {k:v for k,v in disk.items() if k != "load_source"} != {k:v for k,v in before[n].items() if k != "load_source"}:
                raise ValueError("Existing disk image/type changes are refused; use detach and attach")
            continue
        if changed.get("machine", {}).get("model") == "200" and n == "7":
            raise ValueError("Model 200 disk position 7 is reserved for tape")
        if set(disk) != {"type", "image", "load_source"} or type(disk["load_source"]) is not bool:
            raise ValueError("Unsupported new disk fields")
        unit = disk["type"]
        if unit not in catalog:
            raise ValueError("Unknown disk geometry")
        # A second VM's declared disk must never be attached here.
        for other in root.iterdir():
            if other == vm or other.name.startswith(".") or other.is_symlink() or not (other / "chassis.toml").is_file():
                continue
            cfg = tomllib.loads(read_chassis(other))
            if any((other / d["image"]).resolve() == resolved for d in cfg.get("disk_unit", {}).values()):
                raise ValueError("Disk image is configured by another VM: " + other.name)
        size = catalog[unit] * 520
        if relative in blank:
            used_blank.add(relative)
            if type(blank[relative]) is not int or blank[relative] != size:
                raise ValueError("Blank disk geometry changed")
            if any((vm / d["image"]).resolve() == resolved for d in before.values()):
                raise ValueError("Blank image path was previously configured")
            if created is not None and relative in created:
                image_check(path, size)
            else:
                if path.exists() or path.is_symlink():
                    raise ValueError("Blank disk already exists: " + relative)
                total += size
                plan.append((relative, size))
        else:
            image_check(path, size)
        new_large |= catalog is RISC_DISKS and unit in ("6718-050", "6719-050")
    if set(blank) != used_blank:
        raise ValueError("Unreferenced blank disk plan")
    old_controller = original.get("disk_controller")
    expected_controller = old_controller
    if new_large and isinstance(old_controller, dict) and old_controller.get("type") in RISC_DISKS:
        expected_controller = {**old_controller, "type": "6717-050"}
    if changed.get("disk_controller") != expected_controller:
        raise ValueError("Unsupported disk controller change")
    if total:
        v = os.statvfs(storage_dir(vm))
        free = v.f_bavail * v.f_frsize
        if total > free:
            raise ValueError(f"New sparse disks need {total:,} virtual bytes; only {free:,} bytes free. "
                             "Conservative capacity check prevents immediate overcommit.")
    return plan

def create_blank_disks(vm, plan, created):
    for relative, size in plan:
        path = private_disk(vm, relative)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        created.append(relative)
        with os.fdopen(fd, "wb") as stream:
            stream.truncate(size)
            stream.flush()
            os.fsync(stream.fileno())
'''
