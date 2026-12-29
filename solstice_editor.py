"""Offline configuration editing shared by text and future GUI clients.

No guest disk is ever rewritten, initialized, resized or deleted here.
New blank disks are explicit, exclusive sparse raw files. Existing disks
can be attached only from private local files with verified geometry.
"""
from copy import deepcopy
from datetime import datetime
import difflib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import tomllib
from uuid import uuid4

import solstice_hardware as hw

HEADER = re.compile(r"^\s*\[([^\[\]]+)\]\s*(?:#.*)?$")
ARRAY_HEADER = re.compile(r"^\s*\[\[[^\[\]]+\]\]\s*(?:#.*)?$")
KEY = re.compile(r"^[A-Za-z0-9_-]+$")


def section_path(section):
    tree = tomllib.loads("[" + section + "]\n")
    path = []
    while tree:
        if len(tree) != 1:
            raise ValueError("Invalid section")
        part, tree = next(iter(tree.items()))
        path.append(part)
    return path


def table(data, path, create=False):
    for part in path:
        if create:
            data = data.setdefault(part, {})
        else:
            data = data[part]
        if not isinstance(data, dict):
            raise ValueError("Not a TOML table")
    return data


def literal(value):
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (str, int, float, list)):
        return json.dumps(value, ensure_ascii=False, allow_nan=False)
    raise ValueError("Only scalar and array values are supported")


def section_bounds(lines, path):
    headers = []
    for i, line in enumerate(lines):
        m = HEADER.match(line.rstrip("\r\n"))
        if m:
            headers.append((i, section_path(m.group(1))))
        elif ARRAY_HEADER.match(line.rstrip("\r\n")):
            # Array-of-table declarations are opaque, but end any ordinary table.
            headers.append((i, None))
    for j, (start, p) in enumerate(headers):
        if p == path:
            end = headers[j + 1][0] if j + 1 < len(headers) else len(lines)
            return start, end
    return None


def set_value(text, section, key, value):
    """Patch ordinary Solstice TOML without reserializing unrelated fields."""
    from solstice_launcher import _comment_offset
    if not KEY.fullmatch(key):
        raise ValueError("Expected a simple TOML key")
    expected = tomllib.loads(text)
    path = section_path(section)
    if value is None:
        try:
            target = table(expected, path)
        except KeyError:
            return text
        if key not in target:
            return text
        del target[key]
    else:
        target = table(expected, path, True)
    if key in target and type(target[key]) is type(value) and target[key] == value:
        return text
    if value is not None:
        target[key] = value
    lines = text.splitlines(keepends=True)
    bounds = section_bounds(lines, path)
    rendered = key + " = " + literal(value) + "\n" if value is not None else ""
    if bounds is None:
        candidate = text.rstrip("\n") + "\n\n[" + section + "]\n" + rendered
    else:
        start, end = bounds
        pattern = re.compile(r"^(\s*" + re.escape(key) + r"\s*=\s*)(.*)$")
        matches = [(i, pattern.match(lines[i].rstrip("\r\n"))) for i in range(start+1, end)]
        matches = [(i, m) for i, m in matches if m]
        if len(matches) > 1:
            raise ValueError("Ambiguous key")
        if matches:
            i, m = matches[0]
            tail = m.group(2)
            comment = tail[_comment_offset(tail):]
            if value is None:
                lines[i:i+1] = [comment + "\n"] if comment else []
            else:
                lines[i] = m.group(1) + literal(value) + ("  " + comment if comment else "") + "\n"
        else:
            if end and not lines[end-1].endswith("\n"):
                lines[end-1] += "\n"
            lines.insert(end, rendered)
        candidate = "".join(lines)
    if tomllib.loads(candidate) != expected:
        raise ValueError("Unsupported TOML layout; edit refused without modifying files")
    return candidate


def remove_section(text, section):
    expected = tomllib.loads(text)
    path = section_path(section)
    parent = table(expected, path[:-1])
    if path[-1] not in parent:
        return text
    del parent[path[-1]]
    # Implicit parent tables disappear when their last child is removed.
    for i in range(len(path)-1, 0, -1):
        p = table(expected, path[:i-1])
        if p[path[i-1]] == {}:
            del p[path[i-1]]
        else:
            break
    lines = text.splitlines(keepends=True)
    bounds = section_bounds(lines, path)
    if bounds is None:
        raise ValueError("Cannot safely locate section")
    start, end = bounds
    # Retain standalone comments and whitespace, including comments for the next table.
    lines[start:end] = [line for line in lines[start+1:end]
                        if not line.strip() or line.lstrip().startswith("#")]
    candidate = "".join(lines)
    if tomllib.loads(candidate) != expected:
        raise ValueError("Unsupported table layout; removal refused")
    return candidate


def rename_section(text, old_section, new_section):
    """Rename a table header without dropping fields, comments, or formatting."""
    old_path, new_path = section_path(old_section), section_path(new_section)
    if old_path == new_path:
        return text
    expected = tomllib.loads(text)
    if old_path[:-1] != new_path[:-1]:
        raise ValueError("Table rename must stay in the same parent")
    parent = table(expected, old_path[:-1])
    if old_path[-1] not in parent or new_path[-1] in parent:
        raise ValueError("Original table is missing or destination exists")
    parent[new_path[-1]] = parent.pop(old_path[-1])
    lines = text.splitlines(keepends=True)
    bounds = section_bounds(lines, old_path)
    if bounds is None:
        raise ValueError("Cannot safely locate the original table")
    start, _ = bounds
    match = HEADER.match(lines[start].rstrip("\r\n"))
    lines[start] = lines[start][:match.start(1)] + new_section + lines[start][match.end(1):]
    candidate = "".join(lines)
    if tomllib.loads(candidate) != expected:
        raise ValueError("Unsupported table layout; rename refused")
    return candidate


def twinax_address(value):
    if not re.fullmatch(r"[0-9]+(?:\.[0-9]+){1,2}", value):
        raise ValueError("Enter a twinax address such as 3.0 or 2.0.1")
    *card, port, switch = map(int, value.split("."))
    if (card and not 2 <= card[0] <= 15) or not (0 <= port <= 7 and 0 <= switch <= 6):
        raise ValueError("Use card position 2–15, port 0–7 and station address 0–6")
    return ".".join(map(str, (*card, port, switch)))


def printer_rows(config):
    return {**config.get("printer", {}),
            **{addr: {**row, "output": "printers/" + addr}
               for addr, row in config.get("twinax_station", {}).items()
               if row.get("device") in hw.CABLE_PRINTERS}}


class NativeValidationError(ValueError):
    """A completed native configuration command explicitly rejected the draft."""


class HardwareEdit:
    def __init__(self, vm, executable, vm_root=None):
        self.vm = Path(vm).resolve()
        self.source = self.vm / "chassis.toml"
        from solstice_launcher import is_executable
        if not is_executable(str(executable)):
            raise ValueError("Selected Solstice executable is unavailable")
        self.executable = str(Path(shutil.which(str(executable)) or executable).expanduser().resolve())
        self.vm_root = Path(vm_root).resolve() if vm_root else self.vm.parent
        self.guard()
        self.original = self.source.read_bytes()
        self.text = self.original.decode("utf-8")
        tomllib.loads(self.text)
        self.blank = {}
        self.firmware = {}
        self.last_native_rejection = None

    def guard(self):
        from solstice_launcher import require_mutable
        from solstice_media_manager import machine_state
        require_mutable(self.vm)
        if self.source.is_symlink() or not self.source.is_file():
            raise ValueError("Chassis must be a regular local file")
        if machine_state(self.vm) != "stopped":
            raise ValueError("VM must be stopped; running or unknown state refused")

    @property
    def config(self):
        return tomllib.loads(self.text)

    def set(self, section, key, value):
        self.text = set_value(self.text, section, key, value)

    def remove(self, section):
        self.text = remove_section(self.text, section)

    def mfiop_mode(self):
        return hw.mfiop_mode(self.config, self.vm)

    def configure_mfiop(self, mode):
        cfg = self.config
        if self.mfiop_mode() is None or mode not in ("own", "stand-in"):
            raise ValueError("Select a B10 MFIOP mode")
        candidate = set_value(self.text, "mfiop", "code", mode)
        if mode == "stand-in":
            mf = cfg.get("mfiop", {})
            if mf.get("rom") == "image" or mf.get("panel") == "image" or mf.get("line") or "line_speed" in mf:
                raise ValueError("Select stand-in firmware and clear any SDLC line settings before changing mode")
            if set(self.firmware) & set(hw.FIRMWARE):
                raise ValueError("Save or discard staged firmware before changing mode")
        self.text = candidate

    def configure_workstation(self, position, *, cable_port=None, cable_device="3179-2"):
        """Change only the stock topology. Custom rows stay available for TOML editing."""
        cfg = self.config
        if cfg.get("machine", {}).get("model") not in hw.WORKSTATION_CONTROLLERS:
            raise ValueError("Guided native workstation layouts require a B10, A02 or F02")
        old = hw.workstation_position(cfg)
        if old == position:
            return
        if position not in (None, 2) and (type(position) is not int or position not in hw.controller_positions("lan" in cfg)):
            raise ValueError("The requested workstation card position is unavailable")
        before = self.text
        try:
            self._change_workstation(old, position, cfg, cable_port, cable_device)
        except (KeyError, TypeError, ValueError):
            self.text = before
            raise

    def _change_workstation(self, old, position, cfg, cable_port, cable_device):
        if old is not None:
            controller = cfg["twinax_controller"].get(str(old))
            displays = cfg.get("twinax_station", {})
            address, printer = f"{old}.0.0", f"{old}.0.1"
            if (controller not in ({}, {"keymap": "mac"}) or address not in displays
                    or set(displays) - {address, printer} or set(displays[address]) - {"device", "port"}
                    or (printer in displays and displays[printer] != {"device": "5225-1"})):
                controller_type = hw.WORKSTATION_CONTROLLERS[cfg["machine"]["model"]]
                raise ValueError(f"Custom {controller_type} layouts need a reviewed TOML edit to preserve their addresses and fields")
            for name in displays:
                self.remove("twinax_station." + json.dumps(name))
            self.remove("twinax_controller." + json.dumps(str(old)))
        if old == 2:
            primary = cfg["twinax_station"]["2.0.0"]
            device = primary.get("device")
            self.set('station."0.0"', "device", device if device in hw.CONSOLES else "3179-2")
            self.set('station."0.0"', "port", primary["port"])
        if position is None:
            return
        if position == 2:
            station = cfg.get("station", {})
            primary = station.get("0.0", {})
            if (set(station) != {"0.0"} or cfg.get("printer")
                    or set(primary) - {"device", "port"} or not primary.get("port")):
                raise ValueError("Custom TN5250 stations or printers need a reviewed TOML edit before replacement")
            cable_port = primary["port"]
            if primary.get("device") in hw.CABLE_DISPLAYS:
                cable_device = primary["device"]
            self.remove('station."0.0"')
        if type(cable_port) is not int or not 1024 <= cable_port <= 65535 or cable_device not in hw.CABLE_DISPLAYS:
            raise ValueError("Choose a supported native display and TCP port")
        if cable_port in hw.listener_ports(self.config):
            raise ValueError("The native display needs its own TCP port")
        self.set(f'twinax_controller."{position}"', "keymap", "mac")
        self.set(f'twinax_station."{position}.0.0"', "device", cable_device)
        self.set(f'twinax_station."{position}.0.0"', "port", cable_port)
        if position == 2 and cfg["machine"]["model"] == "B10":
            self.set('twinax_station."2.0.1"', "device", "5225-1")

    def firmware_target(self, key):
        return self.private_path("storage/" + hw.ALL_FIRMWARE[key][0])

    def firmware_status(self, key, required):
        if key in self.firmware:
            return hw.firmware_status(key, required, True, size=len(self.firmware[key][1]))
        try:
            target = self.firmware_target(key)
            if not target.exists():
                return hw.firmware_status(key, required, key in self.firmware)
            if not target.is_file() or target.stat().st_nlink != 1:
                return hw.firmware_status(key, required, key in self.firmware, invalid=True)
            return hw.firmware_status(key, required, key in self.firmware, size=target.stat().st_size)
        except (OSError, ValueError):
            return hw.firmware_status(key, required, key in self.firmware, invalid=True)

    def read_existing_firmware(self, key, target):
        with target.open("rb") as stream:
            data = stream.read(max(hw.firmware_sizes(key)) + 1)
        if len(data) > max(hw.firmware_sizes(key)):
            raise ValueError(f"Existing {target.name} exceeds the expected size")
        return data

    def stage_firmware(self, key, source, *, replace=False):
        if self.mfiop_mode() not in ("own", "implicit-own"):
            raise ValueError("Firmware requires a B10 MFIOP in own-code mode")
        target = self.firmware_target(key)
        if not target.parent.is_dir():
            raise ValueError("VM storage directory is unavailable")
        previous = None
        if target.exists():
            if not replace:
                raise FileExistsError(f"Confirm replacement of {target.name} first")
            if not target.is_file() or target.stat().st_nlink != 1:
                raise ValueError("Existing firmware must be a private regular file")
            previous = self.read_existing_firmware(key, target)
        data = hw.read_firmware(key, source)
        candidate = set_value(self.text, "mfiop", "code", "own")
        self.text = set_value(candidate, "mfiop", key, "image")
        self.firmware[key] = (previous, data)

    def configure_lan_code(self, mode, *, data=None, replace=False):
        """Stage the CISC 2617 code mode and optional acquired ROM as one operation."""
        lan = self.config.get("lan", {})
        if mode not in ("own", "stand-in"):
            raise ValueError("Select a supported LAN code mode")
        if mode == "own" and (lan.get("type") != "2617-001" or
                self.config.get("machine", {}).get("model") not in hw.MODELS):
            raise ValueError("Guided own-code support requires a CISC 2617 adapter")
        if mode == "stand-in" and data is not None:
            raise ValueError("ROM import requires native 2617 code")
        if mode == "stand-in" and "lan" in self.firmware:
            raise ValueError("Save or discard staged LAN firmware before changing mode")
        candidate = set_value(self.text, "lan", "code", mode if mode == "own" or "code" in lan else None)
        if mode == "own":
            target = self.firmware_target("lan")
            if data is not None:
                hw.check_firmware_size("lan", len(data))
                if not target.parent.is_dir():
                    raise ValueError("VM storage directory is unavailable")
                previous = None
                if target.exists():
                    if not replace:
                        raise FileExistsError("Confirm replacement of the stored 2617 ROM")
                    if not target.is_file() or target.stat().st_nlink != 1:
                        raise ValueError("Existing firmware must be a private regular file")
                    previous = self.read_existing_firmware("lan", target)
                self.firmware["lan"] = (previous, data)
            elif "lan" not in self.firmware:
                if not target.is_file() or target.stat().st_nlink != 1:
                    raise ValueError("Import or extract a private 2617 ROM first")
                hw.read_firmware("lan", target)
        self.text = candidate

    def configure_printer(self, address, device, output=None, *, previous=None):
        """Stage a wired or listener-free cable printer without changing disk data."""
        address = twinax_address(address)
        cfg = self.config
        cable = address.count(".") == 2
        group = "twinax_station" if cable else "printer"
        if previous is not None and (previous not in printer_rows(cfg) or previous.count(".") != address.count(".")):
            raise ValueError("Original printer not found in this address family")
        if address in ("0.0", "2.0.0"):
            raise ValueError("Address reserved for the console")
        for table_name in ("station", "printer", "twinax_station", "work_station"):
            for occupied in cfg.get(table_name, {}):
                if table_name == group and occupied == previous:
                    continue
                if re.fullmatch(r"[0-9]+(?:\.[0-9]+){1,2}", occupied):
                    canonical = ".".join(str(int(part)) for part in occupied.split("."))
                    if canonical == address:
                        raise ValueError("Twinax address is already occupied")
        if cable:
            if address.split(".")[0] not in cfg.get("twinax_controller", {}) or device not in hw.CABLE_PRINTERS:
                raise ValueError("Use a configured card position and a 5225-1 or 3812-1 cable printer")
        elif not device.strip() or not output or not output.strip():
            raise ValueError("Printer device and output path are required")
        section = group + "." + json.dumps(address)
        candidate = self.text
        if previous is not None and previous != address:
            candidate = rename_section(candidate, group + "." + json.dumps(previous), section)
        candidate = set_value(candidate, section, "device", device)
        self.text = candidate if cable else set_value(candidate, section, "output", output)
        return address

    def has_changes(self):
        return bool(self.diff() or self.firmware)

    def diff(self):
        return "".join(difflib.unified_diff(
            self.original.decode("utf-8").splitlines(True), self.text.splitlines(True),
            fromfile="current chassis.toml", tofile="proposed chassis.toml"))

    def disk_catalog(self):
        machine = self.config.get("machine", {})
        if machine.get("image") == "cisc-v3r2-tape" or machine.get("model") in hw.MODELS:
            return hw.MODEL_200_DISKS if machine.get("model") == "200" else hw.CISC_DISKS
        if hw.is_risc(machine.get("model")) or machine.get("image") == "risc-i-base":
            return hw.RISC_DISKS
        raise ValueError("Unknown disk catalog for this custom machine")

    def private_path(self, relative):
        p = Path(relative)
        if p.is_absolute() or ".." in p.parts or not p.parts:
            raise ValueError("Use a path inside the VM directory")
        target = self.vm / p
        for part in [target, *target.parents]:
            if part == self.vm:
                break
            if part.is_symlink():
                raise ValueError("Symbolic link in disk path")
        if not target.resolve().is_relative_to(self.vm):
            raise ValueError("Disk path escapes VM")
        return target

    def disk_check(self, relative, unit):
        from solstice_launcher import inspect_cisc_disk
        catalog = self.disk_catalog()
        if unit not in catalog:
            raise ValueError("Unknown disk geometry: " + unit)
        path = self.private_path(relative)
        if not path.is_file() or path.stat().st_nlink != 1:
            raise ValueError("Disk must be a private regular file (no hard links)")
        info = inspect_cisc_disk(path)
        if info["sectors"] != catalog[unit]:
            raise ValueError("Disk geometry does not match " + unit)
        if info["format"] == "qcow2":
            result = subprocess.run(["qemu-img", "info", "--output=json", str(path)],
                                    capture_output=True, text=True, check=True, timeout=30)
            details = json.loads(result.stdout)
            if details.get("backing-filename") or details.get("full-backing-filename") or details.get("format-specific", {}).get("data", {}).get("data-file"):
                raise ValueError("Shared QCOW2 backing or external data file refused")

    def suggest_blank_path(self, number):
        """Pick a private unused name; reserve detached and staged images too."""
        number = int(number)
        if not 1 <= number <= 126:
            raise ValueError("Disk unit number must be 1-126")
        storage = self.private_path("storage")
        if not storage.is_dir():
            raise ValueError("VM storage directory is missing")
        reserved = {(self.vm / d["image"]).resolve()
                    for config in (self.config, tomllib.loads(self.original.decode("utf-8")))
                    for d in config.get("disk_unit", {}).values()}
        reserved.update((self.vm / p).resolve() for p in self.blank)
        for suffix in range(10000):
            stem = f"dasd-added-{number}" + (f"-{suffix}" if suffix else "")
            relative = f"storage/{stem}.hda"
            target = self.vm / relative
            # Avoid reusing a name even if an older detached disk is QCOW2.
            if any(storage.glob(stem + ".*")) or target.resolve() in reserved:
                continue
            self.private_path(relative)
            return relative
        raise ValueError("Could not find an unused blank disk filename")

    def add_disk(self, number, unit, relative=None, blank=False):
        number = str(int(number))
        if int(number) not in hw.disk_positions(self.config.get("machine", {}).get("model")) or number in self.config.get("disk_unit", {}):
            raise ValueError("Choose an unused disk unit number 1-126 (Model 200 reserves position 7)")
        if blank and not relative:
            relative = self.suggest_blank_path(number)
        if not relative:
            raise ValueError("Choose an existing private disk image")
        path = self.private_path(relative)
        if any((self.vm / disk["image"]).resolve() == path.resolve()
               for disk in self.config.get("disk_unit", {}).values()):
            raise ValueError("Disk image is already configured")
        catalog = self.disk_catalog()
        if unit not in catalog:
            raise ValueError("Unknown disk type")
        if blank:
            if path.exists() or not path.parent.is_dir():
                raise ValueError("New image must not exist and its parent must exist")
        else:
            self.disk_check(relative, unit)
        old = self.text
        try:
            section = "disk_unit." + number
            self.set(section, "type", unit)
            self.set(section, "image", relative)
            self.set(section, "load_source", False)
            # Match the built-in RISC chassis generator: large disk units need
            # the 6717 controller. Stage the upgrade only for known controllers;
            # custom hardware remains subject to native validation.
            controller = self.config.get("disk_controller", {}).get("type")
            if (catalog is hw.RISC_DISKS and unit in ("6718-050", "6719-050")
                    and controller in hw.RISC_DISKS and controller != "6717-050"):
                self.set("disk_controller", "type", "6717-050")
        except Exception:
            self.text = old
            raise
        if blank:
            self.blank[relative] = catalog[unit] * 520

    def detach_disk(self, number):
        disk = self.config["disk_unit"][str(number)]
        if disk.get("load_source"):
            raise ValueError("Choose another load source before detaching this disk")
        self.remove("disk_unit." + str(number))
        self.blank.pop(disk["image"], None)

    def load_source(self, number):
        units = self.config["disk_unit"]
        if str(number) not in units:
            raise ValueError("Unknown disk unit")
        old = self.text
        try:
            for n in units:
                self.set("disk_unit." + n, "load_source", n == str(number))
        except Exception:
            self.text = old
            raise

    def check_disks(self):
        old = tomllib.loads(self.original.decode("utf-8")).get("disk_unit", {})
        new = self.config.get("disk_unit", {})
        paths = set()
        for n, disk in new.items():
            relative = disk["image"]
            resolved = (self.vm / relative).resolve()
            if resolved in paths:
                raise ValueError("Duplicate disk image path")
            paths.add(resolved)
            if n in old and all(disk.get(k) == old[n].get(k) for k in ("type", "image")):
                continue  # Do not revalidate archival geometry on unrelated edits.
            if relative in self.blank:
                target = self.private_path(relative)
                if target.exists() or not target.parent.is_dir():
                    raise ValueError("Blank image destination is no longer available")
                if self.blank[relative] != self.disk_catalog()[disk["type"]] * 520:
                    raise ValueError("Blank disk geometry changed")
            else:
                self.disk_check(relative, disk["type"])
        if set(self.blank) - {d["image"] for d in new.values()}:
            raise ValueError("Unreferenced staged blank disk")

    def check_ports(self):
        from solstice_launcher import list_vms, port_is_available
        desired = hw.listener_ports(self.config)
        previous = hw.listener_ports(tomllib.loads(self.original.decode("utf-8")))
        for port in set(desired):
            if desired.count(port) > max(1, previous.count(port)):
                raise ValueError(f"Duplicate TCP listener port: {port}")
        new = set(desired) - set(previous)
        self.check_udp_ports()
        if not new:
            return
        for other in list_vms(self.vm_root):
            if other.resolve() == self.vm:
                continue
            reserved = set(hw.listener_ports(tomllib.loads((other / "chassis.toml").read_text())))
            if new & reserved:
                raise ValueError(f"Port already reserved by {other.name}: {new & reserved}")
        for p in new:
            if not 1024 <= p <= 65535 or not port_is_available(p):
                raise ValueError(f"New TCP port unavailable: {p}")

    def check_udp_ports(self):
        from solstice_launcher import list_vms, udp_port_is_available
        desired = hw.udp_endpoints(self.config)
        previous = hw.udp_endpoints(tomllib.loads(self.original.decode("utf-8")))
        for i, endpoint in enumerate(desired):
            if any(hw.udp_overlap(endpoint, other) for other in desired[:i]):
                raise ValueError(f"Duplicate UDP endpoint: {endpoint}")
        new = set(desired) - set(previous)
        for endpoint in new:
            for other in list_vms(self.vm_root):
                if other.resolve() == self.vm:
                    continue
                reserved = hw.udp_endpoints(tomllib.loads((other / "chassis.toml").read_text()))
                if any(hw.udp_overlap(endpoint, existing) for existing in reserved):
                    raise ValueError(f"UDP endpoint already reserved by {other.name}: {endpoint}")
            if not 1024 <= endpoint[1] <= 65535 or not udp_port_is_available(*endpoint):
                raise ValueError(f"New UDP endpoint unavailable: {endpoint}")

    def stage_raw(self, text):
        """Accept syntactically valid full TOML without reserializing unknown fields."""
        tomllib.loads(text)
        self.text = text

    def validate(self, *, skip_native=False):
        self.guard()
        if self.source.read_bytes() != self.original:
            raise ValueError("Chassis changed externally; reopen editor")
        old_mfiop = tomllib.loads(self.original.decode("utf-8")).get("mfiop", {})
        mfiop = self.config.get("mfiop", {})
        for key in hw.FIRMWARE:
            if key not in self.firmware and mfiop.get(key) == "image" and old_mfiop.get(key) != "image":
                hw.read_firmware(key, self.firmware_target(key))
        lan = self.config.get("lan", {})
        if lan.get("code") == "own":
            if lan.get("type") != "2617-001":
                raise ValueError("Native LAN code requires a 2617 adapter")
            if "lan" not in self.firmware:
                target = self.firmware_target("lan")
                if not target.is_file() or target.stat().st_nlink != 1:
                    raise ValueError("Missing or invalid private 2617 ROM")
                hw.read_firmware("lan", target)
        elif "lan" in self.firmware:
            raise ValueError("Staged LAN firmware requires native 2617 code")
        for key in set(self.firmware) & set(hw.FIRMWARE):
            if self.config.get("mfiop", {}).get(key) != "image" or self.mfiop_mode() != "own":
                raise ValueError("Staged firmware requires its image setting and explicit own-code mode")
        self.check_disks()
        self.check_ports()
        if skip_native:
            return "Host safety checks passed; native validation skipped by operator."
        # Same directory keeps relative paths meaningful; native validator is read-only.
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=self.vm,
                                         prefix=".hardware-preview-", suffix=".toml", delete=False) as f:
            staged = Path(f.name)
            f.write(self.text)
        try:
            result = subprocess.run([self.executable, "config", "--config", str(staged)],
                                    capture_output=True, text=True, timeout=30)
            if result.returncode:
                raise NativeValidationError("Solstice rejected configuration:\n" + (result.stderr or result.stdout))
            return result.stdout
        finally:
            staged.unlink(missing_ok=True)

    def commit(self, *, allow_native_rejection=False, skip_native=False):
        self.last_native_rejection = None
        try:
            if skip_native:
                self.validate(skip_native=True)
                self.last_native_rejection = "Native Solstice validation explicitly skipped by operator."
            else:
                self.validate()
        except NativeValidationError as exc:
            if not allow_native_rejection:
                raise
            self.last_native_rejection = str(exc)
        if self.text.encode("utf-8") == self.original and not self.firmware:
            return None
        self.guard()
        if self.source.read_bytes() != self.original:
            raise ValueError("Chassis changed externally; reopen editor")
        backup = self.vm / ("chassis.toml.bak-" + datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + uuid4().hex[:8])
        created = []
        installed_firmware = []
        staged = self.vm / (".hardware-commit-" + uuid4().hex)
        try:
            for relative, size in self.blank.items():
                path = self.private_path(relative)
                with path.open("xb") as f:
                    created.append(path)
                    f.truncate(size)
            with backup.open("xb") as f:
                f.write(self.original)
            with staged.open("xb") as f:
                f.write(self.text.encode("utf-8"))
                f.flush()
                os.fsync(f.fileno())
            shutil.copymode(self.source, staged)
            self.guard()
            if self.source.read_bytes() != self.original:
                raise ValueError("Chassis changed externally; reopen editor")
            for key, (previous, data) in self.firmware.items():
                target = self.firmware_target(key)
                if target.exists():
                    if (previous is None or target.stat().st_nlink != 1
                            or self.read_existing_firmware(key, target) != previous):
                        raise ValueError(f"Firmware changed externally: {target.name}")
                    firmware_backup = target.with_name(target.name + "." + backup.name.split(".", 2)[-1])
                    with firmware_backup.open("xb") as f:
                        f.write(previous)
                elif previous is not None:
                    raise ValueError(f"Firmware disappeared: {target.name}")
                with tempfile.NamedTemporaryFile(dir=target.parent, prefix=".firmware-", delete=False) as f:
                    candidate = Path(f.name)
                    try:
                        f.write(data)
                        f.flush()
                        os.fsync(f.fileno())
                        f.close()
                        if previous is None:
                            os.link(candidate, target)
                        else:
                            os.replace(candidate, target)
                        installed_firmware.append((target, firmware_backup if previous is not None else None))
                    finally:
                        candidate.unlink(missing_ok=True)
            os.replace(staged, self.source)
        except BaseException as exc:
            for target, previous in reversed(installed_firmware):
                if previous is None:
                    target.unlink(missing_ok=True)
                else:
                    os.replace(previous, target)
            # Preserve any newly created images for inspection; never delete disks.
            if created:
                raise RuntimeError(f"Apply failed; newly created blank files retained: {created}: {exc}") from exc
            raise
        finally:
            staged.unlink(missing_ok=True)
        self.original = self.source.read_bytes()
        self.blank.clear()
        self.firmware.clear()
        return backup
