"""Host networking helpers. Create new Linux TAPs or explicitly activate inactive profiles."""
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import shutil
import sys
import uuid


@dataclass(frozen=True)
class Link:
    name: str
    kind: str
    up: bool
    master: str = ""
    owner: int | None = None


@dataclass(frozen=True)
class Check:
    status: str
    name: str
    detail: str


def _read_int(path):
    try:
        value = path.read_text().strip()
        return int(value, 0)
    except (OSError, ValueError):
        return None


def _ip_inventory():
    """Kernel link metadata via iproute2; no privileged operations."""
    try:
        command = trusted_binary("ip")
        result = subprocess.run([command, "-j", "-d", "link", "show"], capture_output=True,
                                text=True, timeout=5, env={**os.environ, "LC_ALL": "C"})
        rows = json.loads(result.stdout) if result.returncode == 0 else []
        if not isinstance(rows, list):
            return []
        return [row for row in rows if isinstance(row, dict) and isinstance(row.get("ifname"), str)]
    except (OSError, ValueError, subprocess.SubprocessError):
        return []


def _ip_tuntap():
    """Explicitly distinguish TUN and TAP, even on older iproute2 releases."""
    try:
        result = subprocess.run([trusted_binary("ip"), "tuntap", "show"], capture_output=True,
                                text=True, timeout=5, env={**os.environ, "LC_ALL": "C"})
    except (OSError, ValueError, subprocess.SubprocessError):
        return {}
    if result.returncode:
        return {}
    devices = {}
    for line in result.stdout.splitlines():
        match = re.match(r"^([^:]+):\s+(tap|tun)(?:\s|$)(.*)$", line.strip())
        if match:
            name, kind, rest = match.groups()
            owner = re.search(r"\buser\s+(\d+)\b", rest)
            devices[name] = (kind, int(owner.group(1)) if owner else None)
    return devices


def links(root=Path("/sys/class/net")):
    if not sys.platform.startswith("linux"):
        return {}
    root = Path(root)
    result = {}
    # Keep synthetic test roots isolated from the host network inventory.
    live = root == Path("/sys/class/net")
    try:
        entries = list(root.iterdir())
    except OSError:
        if not live:
            raise
        entries = None
    for p in entries or []:
        flags = _read_int(p / "flags")
        tun = _read_int(p / "tun_flags")
        try:
            kind = "bridge" if (p / "bridge").is_dir() else "other"
        except OSError:
            kind = "other"
        if tun is not None:
            if tun & 0x0002:
                kind = "tap"
            elif tun & 0x0001:
                kind = "tun"
        owner = _read_int(p / "owner") if kind == "tap" else None
        try:
            master = (p / "master").resolve(strict=True).name
        except OSError:
            master = ""
        # Optional sysfs metadata must not hide an otherwise confirmed TAP.
        result[p.name] = Link(p.name, kind, bool(flags is not None and flags & 1), master, owner)
    if not live:
        return result

    rows = _ip_inventory()
    indexes = {row.get("ifindex"): row["ifname"] for row in rows if isinstance(row.get("ifindex"), int)}
    for row in rows:
        name = row["ifname"]
        old = result.get(name, Link(name, "other", False))
        info = row.get("linkinfo")
        info = info if isinstance(info, dict) else {}
        data = info.get("info_data")
        data = data if isinstance(data, dict) else {}
        kind = old.kind
        if info.get("info_kind") == "tun" and data.get("type") in ("tap", "tun"):
            kind = data["type"]
        elif info.get("info_kind") == "bridge":
            kind = "bridge"
        flags = row.get("flags")
        up = "UP" in flags if isinstance(flags, list) else old.up
        master_value = row.get("master")
        if isinstance(master_value, int):
            master = indexes.get(master_value, old.master)
        else:
            master = master_value if isinstance(master_value, str) else old.master
        owner = data.get("user") if kind == "tap" else None
        if not isinstance(owner, int):
            owner = old.owner if kind == "tap" else None
        result[name] = Link(name, kind, up, master, owner)

    # Explicit tuntap inventory is a second read-only source, including devices
    # whose link JSON or sysfs attributes lack their type.
    tuntaps = _ip_tuntap()
    for name, (kind, owner) in tuntaps.items():
        old = result.get(name, Link(name, kind, False))
        result[name] = Link(name, kind, old.up, old.master,
                            (owner if owner is not None else old.owner) if kind == "tap" else None)
    if entries is None and not rows and not tuntaps:
        raise OSError("Cannot inspect host interfaces through sysfs or iproute2")
    return result


def tap_name(name):
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,14}", name):
        raise ValueError("Interface name must be 1–15 safe ASCII characters")
    return name


VMNET_REQUIRED = {
    "shared": ("host_address", "dhcp_end", "guest_address"),
    "host-only": ("network_id", "host_address", "guest_address"),
    "bridged": ("interface", "guest_address"),
    "none": (),
}
VMNET_OPTIONAL = {"shared": ("dns",), "host-only": ("dns",), "bridged": ("gateway", "dns"), "none": ()}


def lan_mac(value):
    if not value:
        return None
    if not re.fullmatch(r"(?:[0-9a-fA-F]{2}:){5}[0-9a-fA-F]{2}", value):
        raise ValueError("Enter six hex bytes separated by colons, such as 02:00:35:27:23:01")
    if not int(value.replace(":", ""), 16) or int(value[:2], 16) & 1:
        raise ValueError("Enter an individual, nonzero Ethernet address")
    return value


def bridge_interfaces():
    """Apple's authoritative list, distinct from an empty or unavailable inventory."""
    import ctypes as c
    try:
        vmnet = c.CDLL("/System/Library/Frameworks/vmnet.framework/vmnet")
        xpc = c.CDLL("/usr/lib/system/libxpc.dylib")
        vmnet.vmnet_copy_shared_interface_list.restype = c.c_void_p
        xpc.xpc_array_get_count.argtypes = [c.c_void_p]
        xpc.xpc_array_get_count.restype = c.c_size_t
        xpc.xpc_array_get_string.argtypes = [c.c_void_p, c.c_size_t]
        xpc.xpc_array_get_string.restype = c.c_char_p
        xpc.xpc_release.argtypes = [c.c_void_p]
        xpc.xpc_release.restype = None
        array = vmnet.vmnet_copy_shared_interface_list()
        if array:
            try:
                return [os.fsdecode(xpc.xpc_array_get_string(array, i))
                        for i in range(xpc.xpc_array_get_count(array))]
            finally:
                xpc.xpc_release(array)
    except (AttributeError, OSError):
        pass
    return None


def validate_wire(mode, values):
    from ipaddress import IPv4Address, IPv4Interface
    if mode == "none":
        return
    guest = IPv4Interface(values["guest_address"])
    if values.get("dns"):
        IPv4Address(values["dns"])
    if mode == "bridged":
        tap_name(values["interface"])
        if "/" not in values["guest_address"]:
            raise ValueError("Include a prefix on the bridged guest IPv4 address")
        network = guest.network
        if values.get("gateway") and IPv4Address(values["gateway"]) not in network:
            raise ValueError("Gateway must be on the guest subnet")
    else:
        host = IPv4Interface(values["host_address"])
        network = host.network
        if guest.ip == host.ip:
            raise ValueError("Guest and host addresses must differ")
        if mode == "host-only":
            uuid.UUID(values["network_id"])
        else:
            end = IPv4Address(values["dhcp_end"])
            if end not in network or not host.ip < end < network.broadcast_address:
                raise ValueError("DHCP end must follow the host in its subnet")
            if host.ip < guest.ip <= end:
                raise ValueError("Choose a static guest address outside the DHCP pool")
    if guest.ip not in network or guest.ip in (network.network_address, network.broadcast_address):
        raise ValueError("Use a guest address inside the usable subnet")


def vmnet_fields(current, mode, values):
    """Return changes for an explicitly selected macOS wire mode."""
    if sys.platform != "darwin" or mode not in VMNET_REQUIRED:
        raise ValueError("Choose a supported macOS vmnet wire mode")
    required = VMNET_REQUIRED[mode]
    allowed = required + VMNET_OPTIONAL[mode]
    if missing := [key for key in required if not values.get(key)]:
        raise ValueError("Required vmnet fields: " + ", ".join(missing))
    validate_wire(mode, {key: values.get(key) for key in allowed})
    fields = {"mode": mode, **{key: values.get(key) or None for key in allowed}}
    if mode != current.get("mode"):
        wire_keys = {"tap", "create"}
        for name, required_keys in VMNET_REQUIRED.items():
            wire_keys.update(required_keys + VMNET_OPTIONAL[name])
        for key in sorted((current.keys() & wire_keys) - fields.keys()):
            fields[key] = None
    return {key: value for key, value in fields.items() if current.get(key) != value}


def has_live_wire(config):
    lan = config.get("lan", {})
    if not isinstance(lan, dict) or not lan.get("type") or lan.get("mode") == "none":
        return False
    if sys.platform.startswith("linux"):
        return bool(lan.get("tap")) and not lan.get("mode")
    if sys.platform == "darwin":
        return lan.get("mode") in ("shared", "host-only", "bridged") or (not lan.get("mode") and "tap" not in lan)
    return False


def change_lan_cable(settings, vm, connected, session, *, process=None):
    """Send one upstream cable request to the selected live local session."""
    import solstice_launcher as core
    import solstice_media_manager as media

    vm = Path(vm).resolve()
    core.require_mutable(vm)

    def check_session():
        if not session or media.machine_state(vm) != "running" or media.current_media_session(vm) != session:
            raise ValueError("The selected VM session is no longer running")

    check_session()
    if not has_live_wire(core.read_chassis(vm)):
        raise ValueError("No supported host wire is configured")
    executable = ""
    if sys.platform.startswith("linux"):
        executable = media.running_executable(settings, vm)
    elif (sys.platform == "darwin" and process is not None and process.poll() is None
          and isinstance(process.args, (list, tuple)) and len(process.args) >= 3
          and process.args[1] == "boot" and Path(process.args[2]).resolve() == vm):
        executable = process.args[0]
    elif sys.platform == "darwin" and process is None:
        executable = media.running_executable(settings, vm)
    if not executable or not core.is_executable(executable):
        raise ValueError("Could not verify the executable of the selected running VM")
    help_result = subprocess.run([executable, "--help"], capture_output=True, text=True, timeout=5)
    if help_result.returncode or not re.search(r"(?m)^\s*solstice lan DIR down \| up\b", help_result.stdout):
        raise ValueError("The running Solstice build does not advertise live LAN cable control")
    check_session()
    if process is not None and process.poll() is not None:
        raise ValueError("The selected VM process has exited")
    if sys.platform == "darwin" and process is None and media.running_executable(settings, vm) != executable:
        raise ValueError("The verified VM process changed")
    state = "up" if connected else "down"
    result = subprocess.run([executable, "lan", str(vm), state], capture_output=True, text=True, timeout=40)
    if result.returncode:
        detail = (result.stderr or result.stdout).strip() or f"exit {result.returncode}"
        raise RuntimeError("Solstice did not change the LAN cable: " + detail)
    return result.stdout.strip() or f"Solstice set the LAN cable to {state}"


def required_tap(config):
    lan = config.get("lan", {})
    return lan.get("tap") or ""


def tap_checks(config, inventory=None):
    lan = config.get("lan", {})
    if sys.platform == "darwin" and lan.get("mode") in ("shared", "host-only", "bridged"):
        mode = lan["mode"]
        try:
            vmnet_fields(lan, mode, lan)
        except (ValueError, TypeError, AttributeError) as exc:
            return [Check("ERROR", "vmnet", str(exc))]
        if mode == "bridged":
            names = bridge_interfaces()
            if names is None:
                return [Check("WARN", "vmnet", "Cannot inspect bridge eligibility")]
            if lan["interface"] not in names:
                return [Check("ERROR", "vmnet", "Interface unavailable. Eligible: " + ", ".join(names))]
        return [Check("OK", "vmnet", mode + " settings valid. Check host authorization and guest TCP/IP at " + lan["guest_address"])]
    name = required_tap(config)
    if not name:
        return [Check("OK", "TAP", "No named TAP required by this configuration")]
    if not sys.platform.startswith("linux"):
        return [Check("WARN", "TAP", "Host TAP inspection is available on Linux only")]
    inventory = links() if inventory is None else inventory
    link = inventory.get(name)
    if link is None:
        if config.get("lan", {}).get("create"):
            return [Check("WARN", "TAP", f"{name} absent; Solstice requests automatic creation (requires CAP_NET_ADMIN)")]
        return [Check("ERROR", "TAP", f"Required host TAP {name} does not exist")]
    if link.kind != "tap":
        return [Check("ERROR", "TAP", f"{name} exists but is not a TAP interface")]
    checks = [Check("OK", "TAP", f"{name} exists" + (f"; bridge {link.master}" if link.master else "; no bridge"))]
    if not link.up:
        checks.append(Check("WARN", "TAP link", f"{name} is administratively down"))
    if link.owner not in (None, -1, 4294967295, os.getuid()):
        checks.append(Check("WARN", "TAP owner", f"{name} is owned by UID {link.owner}, not this user"))
    return checks


def native_chassis_check(vm, executable):
    """Use the same read-only native validator as the hardware editor."""
    executable = str(Path(shutil.which(executable) or executable).expanduser().resolve())
    chassis = Path(vm).resolve() / "chassis.toml"
    command = [executable, "config", "--config", str(chassis)]
    try:
        result = subprocess.run(command, cwd=chassis.parent, capture_output=True,
                                text=True, errors="replace", timeout=10)
    except (OSError, subprocess.SubprocessError) as exc:
        return Check("ERROR", "Native chassis", f"Cannot validate with {executable}: {exc}")
    if result.returncode:
        detail = "\n".join(s.strip() for s in (result.stderr, result.stdout) if s and s.strip())
        return Check("ERROR", "Native chassis", f"{executable} rejected configuration "
                     f"(exit {result.returncode}):\n{detail[-4096:] or 'No diagnostic output'}")
    return Check("OK", "Native chassis", "Accepted by " + executable)


def snapshot_compatibility_checks(vm, config):
    machine = config.get("machine", {})
    if machine.get("model") != "S38" and machine.get("image") != "s38":
        return []
    storage = Path(vm) / "storage"
    # Only show the conditional warning when state actually exists.
    try:
        packages = storage / "snapshots"
        saved = ((storage / "resume.state").is_file() or (storage / "resume.json").is_file()
                 or (packages.is_dir() and any(packages.iterdir())))
    except OSError:
        return [Check("WARN", "Snapshot compatibility", "Could not inspect saved System/38 snapshot files")]
    if not saved:
        return []
    return [Check("WARN", "Snapshot compatibility",
                  "System/38 snapshots saved by Solstice 0.6.0 cannot resume on 0.6.1. "
                  "Keep the original build and saved state; ordinary disk IPL remains supported. "
                  "The launcher has not inspected the snapshot's version.")]


def system38_auxiliary_checks(vm):
    """Read-only declaration review; absent mate files are valid for a new drive."""
    import solstice_s38_storage as storage

    directory = Path(vm) / "storage"
    if not directory.exists() and not directory.is_symlink():
        return []  # The existing load-source check handles a missing directory.
    try:
        names = set(storage.image_names(vm))
        checks = []
        for name in sorted(names):
            if name.startswith("62PC"):
                continue
            path = directory / name
            checks.append(Check("OK" if path.is_file() else "ERROR",
                                "System/38 auxiliary disk", "storage/" + name))
        try:
            storage.private_images(vm)
        except (OSError, ValueError) as exc:
            # Preserve existing IPL behavior for externally managed images;
            # clone/import and guided creation have stricter ownership rules.
            checks.append(Check("WARN", "System/38 storage ownership", str(exc)))
        for ou in storage.DRIVE_OUS:
            models = [m for m in (1, 2) if names.intersection(storage.drive_names(m, ou))]
            if not models:
                continue
            pair = f"{ou:02X}/{ou + 1:02X}"
            if len(models) > 1:
                checks.append(Check("WARN", "3370 declaration conflict",
                                    pair + ": both models declared; Solstice sets this drive aside"))
            start = 0xC0 if ou < 0xC8 else 0xC8
            if any(f"{kind}-{addr:02X}.img" in names
                   for kind in ("9332", "9335") for addr in range(start, start + 8)):
                checks.append(Check("WARN", "System/38 MCR string conflict",
                                    pair + ": 3370 shares a string with 9332/9335; review guest MCR and OU precedence"))
        return checks
    except (OSError, ValueError) as exc:
        return [Check("WARN", "System/38 auxiliary storage", str(exc))]


def preflight(vm, executable, tape=None, ipl=None, *, cdrom=None, skip_native=False):
    """Read-only host and native configuration checks; not a guest IPL test."""
    import solstice_launcher as core
    import solstice_media_manager as media
    vm = Path(vm)
    checks = []
    def add(ok, name, detail):
        checks.append(Check("OK" if ok else "ERROR", name, detail))
    add(core.is_executable(executable), "Executable", executable or "Not configured")
    add(not core.is_template(vm), "Template", "Protected" if core.is_template(vm) else "Not protected")
    state = media.machine_state(vm)
    add(state == "stopped", "VM state", state)
    try:
        cfg = core.read_chassis(vm)
        add(True, "Chassis", "Readable TOML")
    except (OSError, ValueError) as exc:
        add(False, "Chassis", str(exc))
        return checks
    if core.is_executable(executable):
        if skip_native:
            checks.append(Check("WARN", "Native chassis", "Native configuration validation explicitly skipped by operator; actual IPL may fail"))
        else:
            checks.append(native_chassis_check(vm, executable))
    checks.extend(snapshot_compatibility_checks(vm, cfg))
    port = core.console_port(cfg)
    add(port is not None and core.port_is_available(port), "Console", f"TCP {port}" if port else "Missing console")
    warning = core.console_compatibility_warning(core.console_device(cfg), core.terminal_target_os(vm))
    if warning:
        checks.append(Check("WARN", "Console compatibility", warning))
    disks = cfg.get("disk_unit", {})
    for n, disk in disks.items():
        image = disk.get("image")
        add(bool(image and (vm / image).is_file()), f"Disk {n}", str(image or "Missing image path"))
    if core.is_system38(cfg):
        for drive in range(1, 7):
            image = Path("storage") / f"62PC{drive}.img"
            path = vm / image
            if path.exists() or (drive == 1 and (ipl or "50")[0] in "45"):
                add(path.is_file(), f"62PC drive {drive}", str(image))
        checks.extend(system38_auxiliary_checks(vm))
    elif not disks:
        add(False, "Disks", "No configured disk units")
    if tape:
        add(Path(tape).expanduser().is_file(), "Tape image", tape)
    if cdrom:
        add(bool(cfg.get("optical", {}).get("type")) and Path(cdrom).expanduser().is_file(), "Optical image", cdrom)
    if ipl == "D" and not (tape or cdrom):
        add(False, "Installation media", "D IPL requires a tape or optical image")
    if ipl == "D" and tape and cdrom:
        add(False, "Installation media", "Choose exactly one D IPL source: tape or optical disc")
    try:
        checks.extend(tap_checks(cfg))
    except OSError as exc:
        checks.append(Check("WARN", "TAP inspection", str(exc)))
    name = required_tap(cfg)
    if name:
        for other in core.list_vms(vm.parent):
            if other.resolve() == vm.resolve():
                continue
            try:
                if required_tap(core.read_chassis(other)) == name:
                    state = media.machine_state(other)
                    if state != "stopped":
                        checks.append(Check("ERROR", "TAP in use", f"{name} also configured by {other.name} ({state})"))
            except (OSError, ValueError):
                continue
    return checks


def trusted_binary(name):
    # Do not resolve a privileged program through a user-controlled PATH.
    for parent in ("/usr/sbin", "/usr/bin", "/sbin", "/bin"):
        p = Path(parent) / name
        if p.is_file() and os.access(p, os.X_OK):
            return str(p)
    raise ValueError(f"{name} not installed")


def _nm_output(args):
    try:
        result = subprocess.run([trusted_binary("nmcli"), *args], capture_output=True,
                                text=True, timeout=15, env={**os.environ, "LC_ALL": "C"})
    except (OSError, subprocess.SubprocessError) as exc:
        raise ValueError(f"NetworkManager query unavailable: {exc}") from exc
    if result.returncode:
        raise ValueError("NetworkManager query failed: " + (result.stderr or result.stdout).strip())
    return result.stdout.strip()


def nm_profiles():
    """Return UUID, type, active device and configured interface, not secrets."""
    result = []
    for line in _nm_output(["-t", "--escape", "no", "-f", "UUID,TYPE,DEVICE", "connection", "show"]).splitlines():
        fields = line.split(":", 2)
        if len(fields) != 3:
            raise ValueError("Unexpected NetworkManager profile inventory")
        key, kind, device = fields
        if not re.fullmatch(r"[0-9a-fA-F-]{36}", key):
            raise ValueError("Unexpected NetworkManager connection UUID")
        interface = ""
        if kind == "tun":
            interface = _nm_output(["-g", "connection.interface-name", "connection", "show", "uuid", key])
        result.append((key, kind, device, interface))
    return result


def inactive_tap_profiles(inventory, profiles=None):
    """Map absent interfaces to confirmed inactive TAP profile UUIDs, never TUNs."""
    if not sys.platform.startswith("linux"):
        return {}
    try:
        profiles = nm_profiles() if profiles is None else profiles
    except ValueError:
        return {}
    result = {}
    for key, kind, device, interface in profiles:
        if kind != "tun" or device not in ("", "--") or not interface or interface in inventory:
            continue
        try:
            tap_name(interface)
            mode = _nm_output(["-g", "tun.mode", "connection", "show", "uuid", key]).strip().lower()
        except ValueError:
            continue
        if mode in ("tap", "2", "2 (tap)"):
            result.setdefault(interface, []).append(key)
    return result


@dataclass(frozen=True)
class TapActivation:
    name: str
    profile_uuid: str
    commands: list


def activation_plan(name):
    """Only a unique, absent TAP with a currently inactive profile may be activated."""
    name = tap_name(name)
    inventory = links()
    if name in inventory or Path("/sys/class/net", name).exists():
        raise ValueError(f"{name} already exists; no existing link will be changed")
    candidates = inactive_tap_profiles(inventory).get(name, [])
    if len(candidates) != 1:
        raise ValueError("Expected exactly one inactive TAP profile; inspect NetworkManager profiles")
    key = str(uuid.UUID(candidates[0]))
    commands = [[trusted_binary("test"), "!", "-e", "/sys/class/net/" + name],
                [trusted_binary("nmcli"), "--wait", "30", "connection", "up", "uuid", key]]
    return TapActivation(name, key, commands)


def activate_tap(plan):
    """Revalidate the approved profile and never replace or reconfigure a live interface."""
    if plan != activation_plan(plan.name):
        raise ValueError("Host configuration changed; review TAP activation again")
    try:
        result = subprocess.run(privileged_batch(plan.commands), capture_output=True, text=True, timeout=180)
        if result.returncode:
            raise RuntimeError(result.stderr.strip() or result.stdout.strip() or f"Exit {result.returncode}")
    except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
        raise RuntimeError(f"TAP activation stopped: {exc}") from exc
    link = links().get(plan.name)
    if not link or link.kind != "tap" or not link.up:
        raise RuntimeError("Activation finished but an active TAP could not be confirmed")
    if not any(row[0] == plan.profile_uuid and row[2] == plan.name for row in nm_profiles()):
        raise RuntimeError("Activation finished but the selected profile could not be confirmed")
    return f"Activated existing TAP profile for {plan.name}."


def suggest_tap(inventory, reserved=()):
    used = set(inventory) | set(reserved)
    return next("as400tap" + str(n) for n in range(10000) if "as400tap" + str(n) not in used)


def creation_commands(name, bridge="", inventory=None, *, persistent=False, profiles=None):
    """Plan only new interfaces. Each command uses a trusted absolute executable."""
    if not sys.platform.startswith("linux"):
        raise ValueError("Host TAP creation is supported on Linux only")
    name = tap_name(name)
    inventory = links() if inventory is None else inventory
    if name in inventory or Path("/sys/class/net", name).exists():
        raise ValueError(f"{name} already exists; no existing interface will be modified")
    if bridge:
        tap_name(bridge)
        if bridge not in inventory or inventory[bridge].kind != "bridge":
            raise ValueError("Select an existing Linux bridge")
    # Recheck kernel names inside the privileged batch too.
    test = trusted_binary("test")
    commands = [[test, "!", "-e", "/sys/class/net/" + name]]
    if bridge:
        commands.append([test, "-d", "/sys/class/net/" + bridge + "/bridge"])
    if profiles is None:
        try:
            profiles = nm_profiles()
        except ValueError:
            if persistent:
                raise
            profiles = []
    key = str(uuid.uuid5(uuid.NAMESPACE_URL, "solstice-tap:" + name))
    if any(row[0] == key or row[3] == name for row in profiles):
        raise ValueError("A NetworkManager profile already exists; activate or inspect it instead")
    if persistent:
        nm = trusted_binary("nmcli")
        add = [nm, "--wait", "30", "connection", "add", "type", "tun", "ifname", name,
               "con-name", "solstice-tap-" + name, "connection.uuid", key,
               "tun.mode", "tap", "tun.owner", str(os.getuid()), "connection.autoconnect", "yes"]
        if bridge:
            active = [row[0] for row in profiles if row[1] == "bridge" and row[2] == bridge]
            if len(active) != 1:
                raise ValueError("Persistent TAP requires an active NetworkManager-managed bridge; no bridge will be changed")
            add.extend(["connection.master", active[0], "connection.slave-type", "bridge"])
        else:
            add.extend(["ipv4.method", "disabled", "ipv6.method", "disabled"])
        commands.extend([add, [nm, "--wait", "30", "connection", "up", "uuid", key]])
    else:
        ip = trusted_binary("ip")
        commands.append([ip, "tuntap", "add", "dev", name, "mode", "tap", "user", str(os.getuid())])
        if bridge:
            commands.append([ip, "link", "set", "dev", name, "master", bridge])
        commands.append([ip, "link", "set", "dev", name, "up"])
    return commands


def command_preview(commands):
    return "\n".join(shlex.join(cmd) for cmd in commands)


def privileged_batch(commands):
    """Exactly one authorization. No downloaded helper, PATH lookup or persistent sudo rule."""
    prefix = [] if os.geteuid() == 0 else [trusted_binary("pkexec")]
    # All commands originate in creation_commands, never free-form shell input.
    # shlex.join quotes each argument, and set -e prevents later steps after failure.
    return prefix + [trusted_binary("sh"), "-c", "set -e\n" + command_preview(commands)]


def create_tap(name, bridge="", approved_commands=None, *, persistent=False):
    """Replan and execute only the approved operations; inspect any partial result."""
    commands = creation_commands(name, bridge, persistent=persistent)
    if approved_commands != commands:
        raise ValueError("Host configuration changed or commands were not approved; reopen dialog")
    try:
        result = subprocess.run(privileged_batch(commands), capture_output=True, text=True, timeout=180)
        if result.returncode:
            raise RuntimeError(result.stderr.strip() or result.stdout.strip() or f"Exit {result.returncode}")
    except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
        raise RuntimeError(f"TAP provisioning stopped: {exc}\n"
                           "Any newly created interface or profile is retained for inspection; no existing links are removed.") from exc
    link = links().get(name)
    if (not link or link.kind != "tap" or not link.up or (bridge and link.master != bridge)
            or link.owner != os.getuid()):
        raise RuntimeError("Commands completed but TAP state/ownership could not be confirmed; inspect host interfaces")
    if persistent:
        if not any(row[1] == "tun" and row[2] == name and row[3] == name for row in nm_profiles()):
            raise RuntimeError("TAP exists but persistent NetworkManager profile activation could not be confirmed")
    return (f"Created {name}" + (f" on bridge {bridge}" if bridge else " (not connected to a bridge)")
            + (". Persistent NetworkManager profile; autoconnect enabled." if persistent
               else ". Temporary; exists until removed or host reboot."))
