"""Staged remote hardware and disk operations for the shared GUI."""
from pathlib import Path, PurePosixPath
import tomllib
import solstice_hardware as hw
from solstice_editor import HardwareEdit, section_path
import solstice_remote_manager as manager


class RemoteHardwareEdit(HardwareEdit):
    remote = True
    editable = {"machine", "iop", "listen", "station", "twinax_station", "work_station",
                "printer", "tape", "tape_controller", "optical", "optical_controller", "log", "lan", "clock", "mfiop", "twinax_controller"}

    def __init__(self, profile, row, snapshot):
        self.profile, self.row = profile, row
        self.vm = Path(profile.vm_root) / row["name"]
        self.vm_root = self.vm.parent
        self.original = snapshot["text"].encode("utf-8")
        self.text = snapshot["text"]
        self.sha256 = snapshot["sha256"]
        self.blank = {}
        self.firmware = {}
        self.panel_present = snapshot.get("panel_firmware", False)
        self.storage = snapshot.get("storage", {"entries": [], "free": 0, "error": "Storage inventory unavailable"})
        self.disk_operations = False
        self.config  # parse snapshot immediately

    def mfiop_mode(self):
        return hw.mfiop_mode(self.config, panel_present=self.panel_present)

    def firmware_status(self, key, required):
        filename, _ = hw.FIRMWARE[key]
        if self.storage.get("error"):
            return hw.firmware_status(key, required, False, unknown=True)
        entry = next((e for e in self.storage.get("entries", []) if e["name"] == filename), None)
        return hw.firmware_status(key, required, False, size=entry.get("size") if entry else None,
                                  invalid=bool(entry and not entry.get("private")))

    def set(self, section, key, value):
        parts = section_path(section)
        if parts[0] not in self.editable:
            raise ValueError("Disk and other unsupported configuration fields are read-only remotely")
        if parts[0] == "lan" and (parts != ["lan"] or key != "type" or "lan" not in self.config):
            raise ValueError("Existing LAN adapter type only; remote TAP topology is managed separately")
        super().set(section, key, value)

    def remove(self, section):
        parts = section_path(section)
        if parts[0] not in self.editable or parts[0] == "lan":
            raise ValueError("Remote storage and LAN topology cannot be removed here")
        super().remove(section)

    def validate(self):
        return manager.request(self.profile, "hardware_validate", self.payload())

    def commit(self):
        if not self.diff():
            return None
        backup = manager.request(self.profile, "hardware_edit", self.payload())
        self.original = self.text.encode("utf-8")
        self.blank.clear()
        return backup

    def payload(self):
        return {**manager.selection(self.row), "sha256": self.sha256, "text": self.text,
                "disk_operations": self.disk_operations, "blank": dict(self.blank)}

    def available_images(self):
        reserved = {d.get("image") for d in self.config.get("disk_unit", {}).values()}
        return ["storage/" + e["name"] for e in self.storage["entries"]
                if e["private"] and not e["name"].startswith(".")
                and "storage/" + e["name"] not in reserved]

    def suggest_blank_path(self, number):
        if self.storage["error"]:
            raise ValueError(self.storage["error"])
        number = int(number)
        if not 1 <= number <= 126:
            raise ValueError("Disk unit number must be 1–126")
        reserved = {d.get("image") for cfg in (self.config, tomllib.loads(self.original.decode()))
                    for d in cfg.get("disk_unit", {}).values()} | set(self.blank)
        names = {e["name"] for e in self.storage["entries"]}
        for i in range(10000):
            stem = f"dasd-added-{number}" + (f"-{i}" if i else "")
            relative = "storage/" + stem + ".hda"
            if relative not in reserved and not any(n == stem or n.startswith(stem + ".") for n in names):
                return relative
        raise ValueError("No unused remote disk filename found")

    def add_disk(self, number, unit, relative=None, blank=False):
        number = str(int(number))
        if int(number) not in hw.disk_positions(self.config.get("machine", {}).get("model")) or number in self.config.get("disk_unit", {}):
            raise ValueError("Choose an unused disk unit number (Model 200 reserves position 7)")
        if number in tomllib.loads(self.original.decode()).get("disk_unit", {}):
            raise ValueError("Apply the detachment before reusing a previously configured disk unit number")
        if self.storage["error"]:
            raise ValueError(self.storage["error"])
        relative = relative or (self.suggest_blank_path(number) if blank else "")
        path = PurePosixPath(relative)
        if path.is_absolute() or len(path.parts) != 2 or path.parts[0] != "storage" or path.name.startswith(".") or path.as_posix() != relative:
            raise ValueError("Choose an image directly inside remote VM storage")
        catalog = self.disk_catalog()
        if unit not in catalog:
            raise ValueError("Unknown disk type")
        if relative in {d.get("image") for d in self.config.get("disk_unit", {}).values()}:
            raise ValueError("Disk image already configured")
        if blank:
            if relative in self.blank or any(e["name"] == path.name for e in self.storage["entries"]):
                raise ValueError("Blank destination already reserved")
            if sum(self.blank.values()) + catalog[unit] * 520 > self.storage["free"]:
                raise ValueError("Insufficient reported remote free space for proposed virtual capacity")
        elif relative not in self.available_images():
            raise ValueError("Choose an existing private remote image")
        old = self.text
        try:
            section = "disk_unit." + number
            for key, value in (("type", unit), ("image", relative), ("load_source", False)):
                HardwareEdit.set(self, section, key, value)
            controller = self.config.get("disk_controller", {}).get("type")
            if catalog is hw.RISC_DISKS and unit in ("6718-050", "6719-050") and controller in hw.RISC_DISKS and controller != "6717-050":
                HardwareEdit.set(self, "disk_controller", "type", "6717-050")
        except Exception:
            self.text = old
            raise
        if blank:
            self.blank[relative] = catalog[unit] * 520
        self.disk_operations = True

    def detach_disk(self, number):
        number = str(number)
        disk = self.config["disk_unit"][number]
        if disk.get("load_source"):
            raise ValueError("Choose another load source before detaching this disk")
        HardwareEdit.remove(self, "disk_unit." + number)
        self.blank.pop(disk["image"], None)
        original = tomllib.loads(self.original.decode())
        controller = original.get("disk_controller", {}).get("type")
        if controller in hw.RISC_DISKS and controller != "6717-050":
            if not any(n not in original.get("disk_unit", {}) and d.get("type") in ("6718-050", "6719-050")
                       for n, d in self.config.get("disk_unit", {}).items()):
                HardwareEdit.set(self, "disk_controller", "type", controller)
        self.disk_operations = True

    def load_source(self, number):
        number = str(number)
        if number not in self.config.get("disk_unit", {}):
            raise ValueError("Unknown disk unit")
        old = self.text
        try:
            for n in self.config["disk_unit"]:
                HardwareEdit.set(self, "disk_unit." + n, "load_source", n == number)
        except Exception:
            self.text = old
            raise
        self.disk_operations = True
