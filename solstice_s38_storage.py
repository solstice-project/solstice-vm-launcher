"""Filename-declared System/38 storage (Solstice v0.6.1 and later).

A single empty even-OU actuator file declares a 3370 drive; native Solstice
creates/sizes both actuators when it opens the drive. Never size AS/400 images
or write the guest MCR from this module.
"""
from pathlib import Path
import re
import stat

DRIVE_OUS = tuple(range(0xC0, 0xD0, 2))
IMAGE = re.compile(r"(?:62PC[1-6]|(?:9332|9335)-(?:C|E)[0-9A-F]|3370(?:-2)?-C[0-9A-F])\.img")


def storage_dir(vm):
    vm = Path(vm).resolve()
    storage = vm / "storage"
    if storage.is_symlink() or not storage.is_dir():
        raise ValueError("System/38 storage must be a private local directory")
    return storage


def image_names(vm):
    return sorted(p.name for p in storage_dir(vm).iterdir() if IMAGE.fullmatch(p.name))


def private_images(vm):
    """Refuse linked or non-regular disk files before copying a System/38 VM."""
    storage = storage_dir(vm)
    names = image_names(vm)
    for name in names:
        info = (storage / name).lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError(f"System/38 disk image is not a private regular file: {name}")
    return names


def drive_names(model, ou):
    if type(model) is not int or model not in (1, 2):
        raise ValueError("3370 model must be 1 or 2")
    if type(ou) is not int or ou not in DRIVE_OUS:
        raise ValueError("Choose the even OU of a 3370 actuator pair C0–CF")
    prefix = "3370" if model == 1 else "3370-2"
    return tuple(f"{prefix}-{addr:02X}.img" for addr in (ou, ou + 1))


def available_ous(vm):
    names = set(image_names(vm))
    slots = []
    for ou in DRIVE_OUS:
        if any(name in names for model in (1, 2) for name in drive_names(model, ou)):
            continue
        start = 0xC0 if ou < 0xC8 else 0xC8
        # The MCR cannot put a 3370 on a string occupied by a 9332/9335.
        if any(f"{kind}-{addr:02X}.img" in names
               for kind in ("9332", "9335") for addr in range(start, start + 8)):
            continue
        slots.append(ou)
    return slots


def inventory(vm):
    storage = storage_dir(vm)
    rows = []
    for name in image_names(vm):
        info = (storage / name).lstat()
        status = (f"{info.st_size:,} bytes" if stat.S_ISREG(info.st_mode) and info.st_nlink == 1
                  else "Not a private regular file")
        kind = ("3370 model 2" if name.startswith("3370-2-") else
                "3370 model 1" if name.startswith("3370-") else name.split("-")[0].split(".")[0])
        rows.append((name.rsplit("-", 1)[-1].removesuffix(".img"), kind, status, "storage/" + name, ""))
    return rows


def add_blank_drive(vm, model, ou):
    """Declare one new drive; explicitly called with VM stopped and writable."""
    from solstice_launcher import is_system38, read_chassis, require_mutable
    from solstice_media_manager import machine_state

    vm = Path(vm).resolve()
    if not is_system38(read_chassis(vm)):
        raise ValueError("3370 storage is supported only for a System/38 machine")
    require_mutable(vm)
    if machine_state(vm) != "stopped":
        raise ValueError("System/38 must be stopped; running or unknown state refused")
    first, _ = drive_names(model, ou)
    storage = storage_dir(vm)
    # Reject suspect links even on an existing drive, and recheck the slot
    # after the operator's confirmation. No existing file is ever changed.
    private_images(vm)
    if ou not in available_ous(vm):
        raise ValueError("3370 slot occupied or its string has a 9332/9335")
    path = storage / first
    with path.open("xb"):
        pass
    return path
