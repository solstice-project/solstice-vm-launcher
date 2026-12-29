"""Conservative hardware snapshot from Solstice config.rs and dasd.rs.
Not a claim of guest OS compatibility or a complete catalog of custom builds.
The selected executable validates every generated declaration.
"""
from dataclasses import dataclass
import ipaddress
import json
from pathlib import Path

MODELS = {
    "200": ("2030", (8, 16, 24), "6606-030", "6378-001"),
    "A02": ("25A0", (8, 12, 16), "6607-030", "6335-001"),
    "F02": ("2584", (8, 12, 16), "6607-030", "6335-001"),
    "F04": ("2584", (8, 12, 16), "6104-030", "6343-001"),
    "D02": ("2584", (4, 8, 12, 16), "6103-030", "6341-001"),
    # Upstream Solstice 0b2a1f78b18f: native B10 disk geometry.
    "B10": ("2508", (4, 8, 12, 16), "6100-015", "6341-001"),
}
CISC_DISKS = {
    "6602-030": 0x1EC000, "6103-030": 0xBF108,
    "6104-030": 0x1D7801, "6606-030": 0x3AA000,
    "6607-030": 0x7D0000,
    "6100-015": 0x967C8, "6105-020": 625_356, "9335-B01": 0xCC0E4,
}
RISC_DISKS = {
    "6602-050": 0x1EC000, "6606-050": 0x3AA000,
    "6607-050": 0x7D0000, "6713-050": 0x1000000,
    "6714-050": 0x20B0000, "6717-050": 0x1000000,
    "6718-050": 0x20B0000, "6719-050": 0x4180000,
}
RISC_MEMORY = tuple(range(64, 513, 64)) + tuple(range(640, 1025, 128)) + tuple(range(1280, 2049, 256))
# Documented RISC configurations from Solstice running.md and configuration.md.
# 810/820 are presented VPD identities, not full system models.
RISC_MODELS = {"150": "2270", "400": "2130", "810": "2466", "820": "2395"}
RISC_TAPES = ("6380-001", None)


B10_DISK_LOCATIONS = ((1, 5), (2, 6), (3,))
B10_LAYOUT = ("B10 MFIOP layout: location 1 (positions 1 and 5), location 2 (2 and 6), "
              "location 3 (3 only). Solstice accepts positions 1–126.")
B10_DUMP_WARNING = ("OS/400 V1 reserves disk space equal to main storage for its dump. "
                    "Larger memory may require a larger load-source disk.")
CABLE_PRINTERS = ("5225-1", "3812-1")
CABLE_DISPLAYS = ("3179-2", "3196-A1", "3180-2", "5251-11")
FIRMWARE = {"rom": ("mfiop-2507.rom", 65536), "panel": ("panel-b10.rom", 8192)}
LAN_FIRMWARE = {"lan": ("lan-2617.rom", 65536)}
ALL_FIRMWARE = {**FIRMWARE, **LAN_FIRMWARE}


def storage_cards(memory):
    """Return the upstream handover's fewest equal-size cards, or None."""
    if not 1 <= memory <= 2040:
        return None
    card_max = 32 if memory <= 256 else 256
    return next(((count, memory // count) for count in range(1, 9)
                 if memory % count == 0 and memory // count <= card_max), None)


def validate_memory(model, memory):
    if type(memory) is not int or memory < 1:
        raise ValueError("Enter a positive whole number of MB")
    if model == "B10":
        if 4 <= memory <= 255:
            return
        raise ValueError("B10 main storage must be 4–255 whole MB")
    if model in ("A02", "F02"):
        if 8 <= memory <= 2040 and storage_cards(memory):
            return
        raise ValueError(f"{model} needs 8–2040 MB representable by up to eight equal-size storage cards")
    sizes = RISC_MEMORY if is_risc(model) else MODELS.get(model, (None, ()))[1]
    if sizes and memory not in sizes:
        raise ValueError(f"Unsupported {model} main storage: {memory} MB")


def memory_presets(model):
    if is_risc(model):
        return RISC_MEMORY
    historical = MODELS[model][1]
    return historical + (32, 64, 128, 256, 512, 1024, 2040) if model in ("A02", "F02") else historical


def memory_default(model):
    return 128 if is_risc(model) else 32 if model in ("A02", "F02") else 16 if model == "200" else 8


def mfiop_mode(config, vm=None, *, panel_present=None):
    if config.get("machine", {}).get("model") != "B10":
        return None
    if "mfiop" in config:
        return config["mfiop"].get("code")
    if panel_present is None and vm is not None:
        panel_present = (Path(vm) / "storage" / FIRMWARE["panel"][0]).is_file()
    return "implicit-own" if panel_present else "stand-in"


def supports_resume(config, vm=None):
    return mfiop_mode(config, vm) not in ("own", "implicit-own")


def firmware_sizes(key):
    """The native 2617 accepts a raw ROM or the ROM with its 64-byte media header."""
    expected = ALL_FIRMWARE[key][1]
    return (expected, expected + 0x40) if key == "lan" else (expected,)


def firmware_size_label(key, size):
    if key == "lan" and size == firmware_sizes(key)[-1]:
        return "64 KiB + 64-byte media header"
    return f"{size // 1024} KiB"


def check_firmware_size(key, size):
    if size not in firmware_sizes(key):
        name = ALL_FIRMWARE[key][0]
        expected = " or ".join(f"{n:,}" for n in firmware_sizes(key))
        raise ValueError(f"{name} must be exactly {expected} bytes (got {size:,})")


def read_firmware(key, path):
    name = ALL_FIRMWARE[key][0]
    path = Path(path).expanduser()
    if not path.is_file():
        raise ValueError(f"{name} source must be a regular file")
    with path.open("rb") as stream:
        check_firmware_size(key, stream.seek(0, 2))
        stream.seek(0)
        data = stream.read(max(firmware_sizes(key)) + 1)
    check_firmware_size(key, len(data))
    return data


WORKSTATION_LAYOUTS = ("Conventional TN5250", "Native 6140 primary", "Hybrid TN5250 + native 6140")

WORKSTATION_CONTROLLERS = {"B10": "6140", "A02": "2661", "F02": "2661"}
TEXT_ASSIST_WARNING = ("Enable only with a client that supports the 5250 Text Assist data stream and "
                       "Read Text Screen. An incompatible client can end the OfficeVision/400 editor session.")


def workstation_layouts(model):
    return tuple(label.replace("6140", WORKSTATION_CONTROLLERS[model]) for label in WORKSTATION_LAYOUTS)


def console_address(host, port):
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    return f"{host}:{port}"


def twx1_instructions(host, port):
    return (f"Connect a TWX1-capable terminal emulator manually to {console_address(host, port)} with its terminal ROMs "
            "installed. Start the VM before connecting.")


def controller_positions(has_lan):
    return range(4 if has_lan else 3, 16)


def workstation_position(config):
    controllers = config.get("twinax_controller", {})
    if not controllers:
        return None
    if len(controllers) != 1:
        raise ValueError("Custom workstation topology requires a reviewed TOML edit")
    position = int(next(iter(controllers)))
    if position != 2 and position not in controller_positions("lan" in config):
        raise ValueError("Workstation controller conflicts with the declared chassis")
    return position


@dataclass(frozen=True)
class ConsoleDisplay:
    group: str
    address: str
    device: str
    port: int
    primary: bool
    link: str = ""

    @property
    def protocol(self):
        return station_protocol(self.group, self.link)

    @property
    def label(self):
        suffix = " · primary" if self.primary else ""
        return f"{self.device} · {self.address} · TCP {self.port} · {self.protocol}{suffix}"


def console_displays(config):
    primary = console_section(config)
    displays = []
    for group in ("station", "twinax_station"):
        for address, row in config.get(group, {}).items():
            port = row.get("port")
            device = row.get("device", "3179-2" if group == "twinax_station" else "")
            if type(port) is int and 1 <= port <= 65535 and device not in CABLE_PRINTERS:
                link = row.get("link", "")
                if station_protocol(group, link) == "TWX1":
                    device = "External display"
                displays.append(ConsoleDisplay(group, address, device, port, (group, address) == primary, link))
    return sorted(displays, key=lambda display: (not display.primary, display.group, display.address))


def console_section(config):
    if any(str(slot).strip().lstrip("0") == "2" for slot in config.get("twinax_controller", {})):
        for addr in config.get("twinax_station", {}):
            parts = addr.split(".")
            if len(parts) == 3 and all(p.isascii() and p.isdecimal() for p in parts) and tuple(map(int, parts)) == (2, 0, 0):
                return "twinax_station", addr
        return "twinax_station", "2.0.0"
    return "station", "0.0"


def station_protocol(group, link=""):
    if group != "twinax_station":
        return "TN5250"
    return "TWX1" if link == "twinax" else "Plain Telnet"


def console_protocol(config):
    group, address = console_section(config)
    return station_protocol(group, config.get(group, {}).get(address, {}).get("link", ""))


def console_toml_section(config):
    group, address = console_section(config)
    return group + "." + json.dumps(address)


@dataclass(frozen=True)
class SdlcLine:
    kind: str = ""
    host: str = ""
    port: int | None = None
    peer_host: str = ""
    peer_port: int | None = None


def _socket_endpoint(text):
    host, sep, port = text.rpartition(":")
    if not host or not sep or not port.isascii() or not port.isdecimal() or not 1 <= int(port) <= 65535:
        raise ValueError("SDLC endpoints require a numeric IP address and port 1–65535")
    if ":" in host and not (host.startswith("[") and host.endswith("]")):
        raise ValueError("Bracket IPv6 SDLC endpoints")
    address = ipaddress.ip_address(host.strip("[]"))
    return (f"[{address}]" if address.version == 6 else str(address)), int(port)


def parse_sdlc_line(line):
    """Read legacy TCP, UDP pseudowire and embedded Meridian without rewriting them."""
    parts = (line or "").split()
    if not parts:
        return SdlcLine()
    kind = parts[0]
    if parts == ["meridian"]:
        return SdlcLine(kind)
    if (kind in ("listen", "connect") and len(parts) == 2) or (kind == "udp" and len(parts) in (2, 3)):
        host, port = _socket_endpoint(parts[1])
        peer_host, peer_port = _socket_endpoint(parts[2]) if len(parts) == 3 else ("", None)
        return SdlcLine(kind, host, port, peer_host, peer_port)
    raise ValueError("Use udp ADDRESS:PORT [PEER:PORT], meridian, legacy listen/connect ADDRESS:PORT, or leave disconnected")


def sdlc_endpoint(line):
    """Compatibility accessor for callers interested only in the local endpoint."""
    spec = parse_sdlc_line(line)
    return spec.kind, spec.host, spec.port


def sdlc_line(kind, host="", port=None, peer_host="", peer_port=None):
    if not kind:
        return ""
    if kind == "meridian":
        return kind
    def endpoint(host, port):
        host = host.strip()
        if ":" in host and not host.startswith("["):
            host = f"[{host}]"
        address, number = _socket_endpoint(f"{host}:{port}")
        return f"{address}:{number}"
    host = host.strip() or ("127.0.0.1" if kind in ("listen", "udp") else "")
    line = f"{kind} {endpoint(host, port)}"
    if peer_host.strip() or peer_port is not None:
        if kind != "udp" or not peer_host.strip() or peer_port is None:
            raise ValueError("Specify both UDP peer address and port, or neither")
        line += " " + endpoint(peer_host, peer_port)
    parse_sdlc_line(line)
    return line


def listener_ports(config):
    """TCP ports only; UDP may use the same number independently."""
    ports = [s["port"] for group in ("station", "twinax_station", "work_station")
             for s in config.get(group, {}).values() if type(s.get("port")) is int]
    control = config.get("listen", {}).get("control_port")
    if control:
        ports.append(control)
    spec = parse_sdlc_line(config.get("mfiop", {}).get("line"))
    if spec.kind == "listen":
        ports.append(spec.port)
    from solstice_meridian import listener_ports as meridian_ports
    return ports + meridian_ports(config)


def udp_endpoints(config):
    """Only local pseudowire binds, never the far end or an embedded Meridian line."""
    specs = [parse_sdlc_line(config.get("mfiop", {}).get("line"))]
    specs.extend(parse_sdlc_line(row.get("line")) for row in config.get("communications_line", {}).values())
    return [(spec.host.strip("[]"), spec.port) for spec in specs if spec.kind == "udp"]


def udp_overlap(first, second):
    a, ap = first
    b, bp = second
    # Conservatively reserve a port across address families for wildcard binds.
    return ap == bp and (a == b or ipaddress.ip_address(a).is_unspecified or ipaddress.ip_address(b).is_unspecified)


def firmware_status(key, required, staged, *, size=None, invalid=False, unknown=False):
    """Describe stored/staged bytes independently of the replacement picker."""
    filename, expected = ALL_FIRMWARE[key]
    path = "storage/" + filename
    sizes = firmware_sizes(key)
    if staged:
        label = firmware_size_label(key, size if size in sizes else expected)
        return f"Staged — {path} ({label}); save hardware to install"
    if unknown:
        state = "Status unavailable"
    elif invalid:
        state = "Invalid file"
    elif size is None:
        state = "Missing"
    elif size not in sizes:
        expected_label = " or ".join(f"{n:,}" for n in sizes)
        state = f"Invalid size — {size:,} bytes; expected {expected_label}"
    else:
        state = f"Installed — {firmware_size_label(key, size)}"
    if not required:
        state = "Not required" + ("; " + state if size is not None or invalid or unknown else "")
    return f"{state} — {path}"


def is_risc(model):
    return model in RISC_MODELS


def risc_chassis(config):
    machine = config.get("machine", {})
    image = machine.get("image")
    return image == "risc-i-base" or (image is None and (is_risc(machine.get("model")) or
        (machine.get("model") not in MODELS and bool(config.get("optical", {}).get("type")))))


def model_choices():
    return sorted(m for m in MODELS if m != "200") + ["200"] + list(RISC_MODELS)


CISC_TAPES = ("6335-001", "6341-001", "6343-001")
MODEL_200_DISKS = {k: CISC_DISKS[k] for k in ("6602-030", "6606-030", "6607-030")}
MODEL_200_RESERVED_POSITION = 7


def disk_types(model):
    return RISC_DISKS if is_risc(model) else MODEL_200_DISKS if model == "200" else CISC_DISKS


def tape_types(model):
    return ("6380-001", None) if is_risc(model) else ("6378-001",) if model == "200" else CISC_TAPES


def disk_positions(model):
    """Position 7 belongs to the Model 200 MFIOP tape, even if no tape is attached."""
    return tuple(n for n in range(1, 127) if model != "200" or n != MODEL_200_RESERVED_POSITION)

CONSOLES = ("3179-2", "3477-FC", "3476-EA")


def lan_type(model):
    # Upstream CiscModel::lan_card, including D02 and B10.
    return "2723-001" if is_risc(model) else "2625-001" if model in ("B10", "D02") else "2617-001"


def lan_adapter_choices(risc, environment):
    """Known upstream adapter types; a RISC 2617 needs the hardware environment."""
    if not risc:
        return ("2617-001", "2625-001")
    return ("2723-001", "2617-001") if environment == "hardware" else ("2723-001",)


def chassis(model, memory, disks, tape, console, port, printer=False, lan=None, environment=None, *, own_code=False,
            controller_position=None, cable_port=None, cable_device="3179-2", lan_adapter=None):
    """Build a minimal declaration; no external paths or writable shared disks."""
    risc = is_risc(model)
    if risc:
        feature, allowed = RISC_MODELS[model], RISC_DISKS
    else:
        feature, _, _, _ = MODELS[model]
        allowed = disk_types(model)
    validate_memory(model, memory)
    if own_code and model != "B10":
        raise ValueError("The 2507 creation option requires a B10")
    if controller_position is not None and model not in WORKSTATION_CONTROLLERS:
        raise ValueError("Native workstation layouts require a B10, A02 or F02")
    if controller_position is not None and (type(controller_position) is not int
            or (controller_position != 2 and controller_position not in controller_positions(lan is not None))):
        raise ValueError("Use card position 2 for a native primary or a free hybrid position from 3 to 15")
    if controller_position not in (None, 2) and (
            type(cable_port) is not int or not 1024 <= cable_port <= 65535 or
            cable_port == port or cable_device not in CABLE_DISPLAYS):
        raise ValueError("The hybrid display requires a supported device and a distinct TCP port")
    disk_units = dict(zip(disk_positions(model), disks)) if not isinstance(disks, dict) else disks
    if not isinstance(disks, dict) and len(disk_units) != len(disks):
        raise ValueError("Too many disk units")
    if model == "200" and MODEL_200_RESERVED_POSITION in disk_units:
        raise ValueError("Model 200 disk position 7 is reserved for the 6378 tape drive")
    if (not disk_units or any(type(n) is not int or n not in disk_positions(model) for n in disk_units)
            or any(d not in allowed for d in disk_units.values())):
        raise ValueError("Invalid disk selection")
    if console not in (CABLE_DISPLAYS if controller_position == 2 else CONSOLES) or not 1024 <= port <= 65535:
        raise ValueError("Invalid console")
    if tape not in tape_types(model):
        raise ValueError("Invalid tape selection")
    environment = environment or "hardware"
    if environment not in ("hardware", "simulator") or (not risc and environment != "hardware") or (model == "400" and environment != "hardware"):
        raise ValueError("Unsupported firmware environment for selected model")
    q = json.dumps
    rows = ["format = 2", "[machine]", f"model = {q(model)}",
            f"feature = {q(feature)}", f"main_store = {memory}",
            f"environment = {q(environment)}",
            'image = "risc-i-base"' if risc else 'image = "cisc-v3r2-tape"']
    if risc and model != "150" and environment == "hardware":
        rows += ['hardware_model = "150"']
    rows += ["[iop]", 'type = "9162-001"' if model == "400" else 'type = "6756"' if risc else 'type = ""']
    if risc:
        controller = "6717-050" if any(d in ("6718-050", "6719-050") for d in disk_units.values()) else disk_units[min(disk_units)]
        rows += ["[workstation_controller]", 'type = "2661-001"' if model == "400" else 'type = "266C-001"',
                 "[disk_controller]", f"type = {q(controller)}",
                 "[optical_controller]", 'type = "6320-002"',
                 "[optical]", 'type = "6320-002"']
        if tape:
            rows += ["[tape_controller]", 'type = "63A0-001"']
    rows += ["[listen]", 'addresses = ["127.0.0.1"]']
    if own_code:
        rows += ["[mfiop]", 'code = "own"']
    if controller_position != 2:
        rows += ['[station."0.0"]', f"device = {q(console)}", f"port = {port}"]
        if printer:
            rows += ['[printer."3.0"]', 'device = "3812-1"', 'output = "printers/3.0"']
    if controller_position is not None:
        native_console = controller_position == 2
        rows += [f'[twinax_controller."{controller_position}"]', 'keymap = "mac"',
                 f'[twinax_station."{controller_position}.0.0"]',
                 f"device = {q(console if native_console else cable_device)}",
                 f"port = {port if native_console else cable_port}"]
        if native_console and model == "B10":
            rows += ['[twinax_station."2.0.1"]', 'device = "5225-1"']
    for i, disk in sorted(disk_units.items()):
        rows += [f"[disk_unit.{i}]", f"type = {q(disk)}",
                 f'image = "storage/dasd{i-1}.qcow2"']
        if i == min(disk_units):
            rows += ["load_source = true"]
    if tape:
        rows += ["[tape]", f"type = {q(tape)}"]
    if lan_adapter is not None and (lan is None or lan_adapter not in
            lan_adapter_choices(risc, environment)):
        raise ValueError("Invalid Ethernet adapter selection")
    if lan is not None:
        rows += ["[lan]", f"type = {q(lan_adapter or lan_type(model))}", f"tap = {q(lan)}"]
    return "\n".join(rows) + "\n"


# Descriptions reflect the emulator's built-in profiles, not exhaustive IBM
# marketing specifications or a guarantee of LIC compatibility.
MODEL_DESCRIPTIONS = {
    "200": "IBM 9404-200 | CISC / IMPI | feature 2030, MFIOP 917B-001, WSC 2661-001 | Solstice 0.6.1+",
    "B10": "IBM 9404 B10 (1988) | CISC / IMPI | feature 2508; MFIOP 2507, WSC 6140; V1R1 installation profile",
    "A02": "IBM 9402 A02 | CISC / IMPI | V3R2 installation profile | feature 25A0",
    "D02": "IBM 9402 D02 | CISC / IMPI | V2R1 installation profile | feature 2584 (emulated)",
    "F02": "IBM 9402 F02 | CISC / IMPI | V3R2 profile; model-unique LIC may be needed | feature 2584",
    "F04": "IBM 9402 F04 | CISC / IMPI | V2R3 installation profile | feature 2584 (emulated)",
    "150": "IBM 9401-150 | RISC / PowerPC AS | I_BASE optical installation | feature 2270",
    "400": "400 | RISC V3R6 configuration | feature 2130, 9162 IOP, 2661 WSC over model 150 hardware",
    "810": "9406-810 presented VPD | feature 2466 (one processor); not full 810 hardware emulation",
    "820": "9406-820 presented VPD | feature 2395; not full 820 hardware emulation",
}
TAPE_DESCRIPTIONS = {
    "6378-001": "CISC cartridge tape; Model 200 MFIOP position 07",
    "6335-001": "CISC cartridge tape; A02/F02 default; emulates *QIC2GB density",
    "6341-001": "CISC cartridge tape; D02/B10 default; V1 presents 6346-001; otherwise *QIC2GB density",
    "6343-001": "CISC cartridge tape; F04 default; emulates *QIC1000 density",
    "6380-001": "RISC cartridge tape; default 150 tape device",
    "None": "No tape drive",
}
CONSOLE_DESCRIPTIONS = {
    "3179-2": "IBM 3179 Model 2 color 5250 display (TN5250)",
    "3477-FC": "IBM 3477 InfoWindow color 5250 display (TN5250)",
    "3476-EA": "IBM 3476 EA 24 × 80 display (TN5250; compatible client required)",
}


def capacity_label(sectors):
    """Raw virtual image size, including the eight extra bytes per sector."""
    raw = sectors * 520
    payload = sectors * 512
    def fmt(n):
        return f"{n / 1_000_000_000:.2f} GB" if n >= 1_000_000_000 else f"{n / 1_000_000:.1f} MB"
    return f"{fmt(payload)} sector data / {fmt(raw)} raw image"


def disk_description(unit):
    sectors = (CISC_DISKS | RISC_DISKS)[unit]
    return f"{capacity_label(sectors)}; {sectors:,} x 520-byte sectors"


# Release guidance is a conservative launcher recommendation, not a support
# matrix. Built-in profiles come from Solstice CiscModel::install_tape/origin.
# V3R1 is project experience on D02; a clean install is not guaranteed.
RELEASE_PROFILES = {
    "V1R1": ("B10", 16, 2, "Upstream V1R1 install demonstrated with SAVSYS and model-unique LIC QFILEMCD.2508.B10; use a build supporting the native 6100-015 disk (verified in 0b2a1f78b18f). V1 tape identity is 6346-001"),
    "V1R2": ("B10", 16, 2, "Experimental V1R2 starting point based on V1R1 hardware; installation not verified. Model-unique LIC and suitable media required"),
    "V2R1": ("D02", 16, 2, "built-in installation profile"),
    "V2R3": ("F04", 16, 2, "built-in installation profile"),
    "V3R1": ("D02", 16, 2, "experimental recommendation from project D02 experience; media and upgrade path matter"),
    "V3R2": ("A02", 32, 1, "built-in installation profile; avoids F02 model-unique LIC requirement"),
    "V3R2 (Model 200)": ("200", 16, 1, "Upstream Model 200 installation has been demonstrated only with temporary system-password grace; no permanent authorized installation verified"),
    "V3R6": ("400", 128, 1, "Documented hardware-mode install to Sign On; LIC A_MF09573_01, OS/400 B2924_01"),
    "V4R1": ("150", 128, 1, "Advanced/36 LIC and SSP demonstrated in hardware mode; OS/400 install not verified"),
    "V4R3": ("150", 128, 1, "Hardware-mode install to Main Menu demonstrated"),
    "V4R4": ("150", 128, 1, "Hardware-mode OS/400 installation and IPL demonstrated"),
    "V4R5": ("150", 128, 1, "Hardware-mode OS/400 installation and IPL demonstrated"),
    "V5R1": ("150", 256, 1, "Simulator-mode OS/400 installation and IPL demonstrated"),
    "V5R2": ("150", 512, 1, "Simulator-mode LIC installation demonstrated; full OS/400 install currently blocked at disk configuration"),
}


for release in ("V1R1", "V2R1", "V2R3"):
    note = ("Upstream B10 own-code install uses distribution media and model-unique LIC "
            "QFILEMCD.2508.B10; follow guest prompts for media changes")
    if release.startswith("V2"):
        note += ". Reload distribution media at C6xx4307, add the second disk via Add All Disk Units, and retain the printer at 2.0.1 for shutdown"
    RELEASE_PROFILES[release + " (B10 own-code)"] = ("B10", 16, 2, note)


def release_defaults(release):
    model, memory, count, note = RELEASE_PROFILES[release]
    if is_risc(model):
        disk, tape = "6607-050", "6380-001"
    else:
        _, _, disk, tape = MODELS[model]
    return dict(model=model, memory=memory, count=count, disk=disk, tape=tape, note=note, own_code=release.endswith("(B10 own-code)"),
                environment="simulator" if release in ("V5R1", "V5R2") else "hardware")



def release_selection_note(release, model, own_code=False, controller_position=None):
    """Match the actual selected model and mode, not only the preset label."""
    if model == "200":
        return ("Model 200 requires Solstice 0.6.1 or compatible build. Upstream only demonstrates V3R2 installation "
                "with temporary system-password grace; a permanent authorized installation is not verified. "
                "Disk position 7 is reserved for tape. Guest compatibility is not guaranteed.")
    if release == "Manual" or release not in RELEASE_PROFILES:
        return "Manual selection. Guest compatibility is not guaranteed."
    version = release.split()[0]
    profile = None
    if model == "B10" and own_code and controller_position != 2 and version in ("V1R1", "V2R1", "V2R3"):
        note = ("This differs from the upstream fully native B10 install. "
                "Fresh hybrid V2 installations are unverified. The upstream V2 route uses the 5225-1 at 2.0.1 for shutdown."
                if version.startswith("V2") else "This differs from the upstream fully native B10 installation layout.")
    elif model == "B10" and own_code and version + " (B10 own-code)" in RELEASE_PROFILES:
        profile = release_defaults(version + " (B10 own-code)")
    elif release_defaults(release)["model"] == model and release_defaults(release)["own_code"] == bool(own_code) and controller_position is None:
        profile = release_defaults(release)
    elif version in RELEASE_PROFILES and release_defaults(version)["model"] == model and not own_code and controller_position is None:
        profile = release_defaults(version)
    else:
        return "Selected model or I/O mode differs from a documented release profile; guest compatibility unverified."
    if profile is not None:
        note = profile["note"] + ". Target release is not proof of installed software."
    if model == "B10" and version.startswith("V1"):
        note += "\n" + B10_DUMP_WARNING
    return note
