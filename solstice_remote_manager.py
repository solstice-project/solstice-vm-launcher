"""Remote VM inventory, service operations and direct console integration.

Only system services whose effective boot command matches a VM and the SSH
account are eligible. Never infer service names from VM directory names.
"""
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import subprocess

import solstice_launcher as core
import solstice_hardware as hw
import solstice_remote_ipl as remote_ipl
import solstice_remote_disks as remote_disks
import solstice_remote_media as remote_media
from solstice_remote_import import Connection

REMOTE = "ONE_TIME_HELPER = " + repr(remote_ipl.HELPER) + "\n" + remote_disks.REMOTE + "\n" + remote_media.REMOTE + "\n" + r'''
import datetime, fcntl, hashlib, ipaddress, json, os, pwd, re, shlex, stat, subprocess, sys, tempfile, tomllib, uuid
from pathlib import Path

mode, raw, payload = sys.argv[1:4]
root = Path(raw).expanduser().resolve(strict=True)
data = json.loads(payload)
account = pwd.getpwuid(os.getuid()).pw_name
UNIT = re.compile(r"solstice-[A-Za-z0-9][A-Za-z0-9_.-]*\.service")

def run(args, timeout=15):
    return subprocess.run(args, capture_output=True, text=True, errors="replace", timeout=timeout,
                          env={**os.environ, "LC_ALL": "C", "SYSTEMD_PAGER": "cat"})

def checked(args, timeout=15):
    result = run(args, timeout)
    if result.returncode:
        raise ValueError(result.stderr.strip() or "Command failed: " + args[0])
    return result.stdout

def read_chassis(vm):
    path = vm / "chassis.toml"
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 1024*1024:
        raise ValueError("Invalid chassis file")
    return path.read_text()

def lock_state(vm):
    path = vm / ".lock"
    if path.is_symlink():
        return "unknown"
    if not path.exists():
        return "stopped"
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                return "unknown"
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                return "stopped"
            except BlockingIOError:
                return "running"
        finally:
            os.close(fd)
    except OSError:
        return "unknown"

def props(unit):
    if not UNIT.fullmatch(unit):
        raise ValueError("Invalid Solstice service name")
    names = ("Id", "LoadState", "ActiveState", "SubState", "UnitFileState", "MainPID",
             "User", "ExecStart", "FragmentPath", "NeedDaemonReload")
    output = checked(["systemctl", "show", "--no-pager", *["--property=" + n for n in names], unit])
    return dict(line.split("=", 1) for line in output.splitlines() if "=" in line)

def boot_vm(p):
    if p.get("LoadState") != "loaded" or p.get("User") != account or p.get("NeedDaemonReload") == "yes":
        return None
    # Simple, explicit boot commands only. No wrappers, aliases or shell
    # fragments. The legacy service may have a different name from the VM.
    raw = p.get("ExecStart", "")
    if raw.count("argv[]=") != 1:
        return None
    match = re.fullmatch(r"\{\s*path=([^ ;]+)\s*;\s*argv\[\]=([^;]+)\s*;.*\}\s*", raw)
    if not match:
        return None
    args = shlex.split(match.group(2))
    if len(args) < 3 or args[0] != match.group(1) or Path(args[0]).name != "solstice" or args[1] != "boot":
        return None
    path = Path(args[2])
    if not path.is_absolute() or path.parent != root or path.is_symlink() or not path.is_dir():
        return None
    return path.name, args[0]

def console(cfg):
    native = any(str(slot).strip().lstrip("0") == "2" for slot in cfg.get("twinax_controller", {}))
    if not native:
        return "station", "0.0"
    for addr in cfg.get("twinax_station", {}):
        if re.fullmatch(r"0*2\.0+\.0+", addr):
            return "twinax_station", addr
    return "twinax_station", "2.0.0"

def station_protocol(group, station):
    if group != "twinax_station":
        return "TN5250"
    return "TWX1" if station.get("link") == "twinax" else "Plain Telnet"

def ports(cfg):
    result = [station["port"] for group in ("station", "twinax_station", "work_station")
              for station in cfg.get(group, {}).values() if "port" in station]
    if "control_port" in cfg.get("listen", {}):
        result.append(cfg["listen"]["control_port"])
    line = cfg.get("mfiop", {}).get("line", "").split()
    if line and line[0] == "listen":
        result.append(int(line[1].rsplit(":", 1)[1]))
    for group, key, default in (("dlsw", "listen", 2065), ("summary", "http", None)):
        value = cfg.get("meridian", {}).get(group, {}).get(key)
        if not value:
            continue
        try:
            ipaddress.ip_address(value)
            port = default
        except ValueError:
            match = re.search(r":([0-9]+)$", value)
            port = int(match.group(1)) if match else default
        if port is None or not 1 <= port <= 65535:
            raise ValueError("Invalid Meridian listener port")
        result.append(port)
    return result

def inventory():
    listing = checked(["systemctl", "list-unit-files", "--type=service", "--no-legend", "--no-pager", "solstice*.service"])
    mapping = {}
    for line in listing.splitlines():
        unit = line.split()[0] if line.split() else ""
        if not UNIT.fullmatch(unit) or unit.startswith("solstice-tap"):
            continue
        p = props(unit)
        match = boot_vm(p)
        if match and p.get("Id") == unit:
            name, exe = match
            mapping.setdefault(name, []).append({**p, "unit": unit, "executable": exe})
    ss = run(["ss", "-H", "-ltn"])
    listening = {}
    if ss.returncode == 0:
        for line in ss.stdout.splitlines():
            fields = line.split()
            if len(fields) >= 4:
                addr, _, port = fields[3].rpartition(":")
                if port.isdigit():
                    listening.setdefault(int(port), []).append(addr.strip("[]"))
    rows = []
    for vm in sorted(root.iterdir()):
        if vm.name.startswith(".") or vm.is_symlink() or not vm.is_dir() or not (vm / "chassis.toml").is_file():
            continue
        row = {"name": vm.name, "state": lock_state(vm), "protected": (vm / ".solstice-template").exists()}
        try:
            text = read_chassis(vm)
            cfg = tomllib.loads(text)
            primary = console(cfg)
            station = cfg.get(primary[0], {}).get(primary[1], {})
            protocol = station_protocol(primary[0], station)
            port = station.get("port")
            displays = [{"group": group, "address": address,
                         "device": "External display" if station_protocol(group, item) == "TWX1" else item.get("device", "3179-2"),
                         "link": item.get("link", ""), "port": item["port"], "primary": (group, address) == primary,
                         "listeners": listening.get(item["port"], []) if ss.returncode == 0 else None}
                        for group in ("station", "twinax_station")
                        for address, item in cfg.get(group, {}).items()
                        if type(item.get("port")) is int and 1 <= item["port"] <= 65535
                        and item.get("device") not in ("5225-1", "3812-1")]
            listeners = ports(cfg)
            service = mapping.get(vm.name, [])
            row.update(model=cfg.get("machine", {}).get("model"), ram=cfg.get("machine", {}).get("main_store"),
                       port=port, console_device="External display" if protocol == "TWX1" else station.get("device"), console_protocol=protocol, ports=listeners, displays=displays, addresses=cfg.get("listen", {}).get("addresses", ["127.0.0.1"]),
                       tap=cfg.get("lan", {}).get("tap") or "", services=len(service),
                       service=service[0] if len(service) == 1 else None,
                       listeners=listening.get(port, []) if ss.returncode == 0 else None,
                       busy_ports=[p for p in listeners if p in listening] if ss.returncode == 0 else None,
                       chassis_sha256=hashlib.sha256(text.encode()).hexdigest())
        except (OSError, ValueError, TypeError, AttributeError) as exc:
            row["error"] = str(exc)
        rows.append(row)
    return rows

def target(rows):
    matches = [r for r in rows if r["name"] == data["name"]]
    if len(matches) != 1 or matches[0].get("error"):
        raise ValueError("VM unavailable or invalid")
    row = matches[0]
    svc = row.get("service")
    if not svc or svc["unit"] != data["unit"]:
        raise ValueError("No unique matching service; refresh the VM inventory")
    if svc["FragmentPath"] != data["fragment"] or svc["ExecStart"].split(" ; start_time=")[0] != data["exec"]:
        raise ValueError("Service definition changed; refresh")
    return row, svc

def start_safe(row, rows):
    if row["state"] != "stopped" or row["protected"]:
        raise ValueError("VM must be stopped and unprotected")
    if row["busy_ports"] is None or row["busy_ports"]:
        raise ValueError("Listener inventory unavailable or one of the VM ports is occupied")
    for other in rows:
        if other["name"] != row["name"]:
            if other.get("error"):
                raise ValueError("Incomplete VM inventory")
            if set(other.get("ports", [])) & set(row["ports"]):
                raise ValueError("Configured port collision with " + other["name"])
            if row["tap"] and other.get("tap") == row["tap"]:
                raise ValueError("Configured TAP collision with " + other["name"])

def hardware_policy(original, changed, row, rows, *, disks=False):
    # Configuration-only remote milestone. Disk layout, disk controller and
    # service-provisioned TAP attachment are not edited by this workflow.
    allowed = {"machine", "iop", "listen", "station", "twinax_station", "work_station",
               "printer", "tape", "tape_controller", "optical", "optical_controller", "log", "lan", "clock", "mfiop", "twinax_controller"}
    if disks:
        allowed.update(("disk_unit", "disk_controller"))
    for key in set(original) | set(changed):
        if key not in allowed and original.get(key) != changed.get(key):
            raise ValueError("Remote hardware editor cannot change " + key)
    old_lan, new_lan = original.get("lan"), changed.get("lan")
    if old_lan != new_lan:
        if not isinstance(old_lan, dict) or not isinstance(new_lan, dict):
            raise ValueError("Adding or removing a remote LAN adapter requires a service/network review")
        if {k:v for k,v in old_lan.items() if k != "type"} != {k:v for k,v in new_lan.items() if k != "type"}:
            raise ValueError("Remote TAP and LAN topology are managed separately")
    old_line = original.get("mfiop", {}).get("line", "")
    new_line = changed.get("mfiop", {}).get("line", "")
    if old_line != new_line and any(line.split()[:1] in (["udp"], ["meridian"]) for line in (old_line, new_line)):
        raise ValueError("Remote UDP or Meridian endpoint changes require host-side review")
    listeners = ports(changed)
    if any(type(port) is not int or not 1024 <= port <= 65535 for port in listeners):
        raise ValueError("Listener ports must be integers 1024–65535")
    if len(set(listeners)) != len(listeners):
        raise ValueError("Duplicate listener ports")
    for key, filename, size in (("rom", "mfiop-2507.rom", 65536), ("panel", "panel-b10.rom", 8192)):
        if changed.get("mfiop", {}).get(key) == "image" and original.get("mfiop", {}).get(key) != "image":
            path = root / row["name"] / "storage" / filename
            if path.parent.is_symlink() or path.is_symlink() or not path.is_file() or path.stat().st_size != size:
                raise ValueError("Missing or invalid firmware in remote VM storage: " + filename)
    desired = set(listeners)
    new_ports = desired - set(ports(original))
    for other in rows:
        if other["name"] != row["name"]:
            if other.get("error"):
                raise ValueError("Remote VM inventory is incomplete")
            if desired & set(other.get("ports", [])):
                raise ValueError("Port collision with " + other["name"])
    if new_ports:
        ss = checked(["ss", "-H", "-ltn"])
        for line in ss.splitlines():
            fields = line.split()
            if len(fields) >= 4:
                match = re.search(r":(\d+)$", fields[3])
                if match and int(match.group(1)) in new_ports:
                    raise ValueError("New TCP port is already listening")
    if original.get("listen", {}).get("addresses") != changed.get("listen", {}).get("addresses"):
        addresses = changed.get("listen", {}).get("addresses")
        if not isinstance(addresses, list) or not addresses or len(set(addresses)) != len(addresses):
            raise ValueError("Enter distinct listener IP addresses")
        for address in addresses:
            ipaddress.ip_address(address)

def edit(row, svc, hardware=False, validate_only=False):
    if row["protected"] or row["state"] != "stopped" or svc["ActiveState"] not in ("inactive", "failed") or svc.get("MainPID") != "0":
        raise ValueError("Shut down the guest and stop its service before editing")
    vm = root / row["name"]
    chassis = vm / "chassis.toml"
    old = read_chassis(vm)
    if hashlib.sha256(old.encode()).hexdigest() != data["sha256"]:
        raise ValueError("Chassis changed; reload before editing")
    new = data["text"]
    if len(new.encode()) > 1024*1024:
        raise ValueError("Chassis too large")
    original, changed = tomllib.loads(old), tomllib.loads(new)
    # Limit first hardware editor to the bind-address field. Verify all
    # other parsed configuration values are identical.
    disks = hardware and data.get("disk_operations") is True
    blank = data.get("blank", {})
    if not disks and blank:
        raise ValueError("Blank plan requires disk operations")
    if hardware:
        hardware_policy(original, changed, row, rows, disks=disks)
    else:
        addresses = changed.get("listen", {}).get("addresses")
        if not isinstance(addresses, list) or not addresses or len(set(addresses)) != len(addresses):
            raise ValueError("Enter distinct IP addresses")
        for address in addresses:
            ipaddress.ip_address(address)
        original.setdefault("listen", {})["addresses"] = addresses
        if original != changed:
            raise ValueError("Only listener addresses may change in this editor")
    lock = vm / ".lock"
    fd = os.open(lock, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ValueError("Invalid VM lock")
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if props(svc["unit"])["ActiveState"] not in ("inactive", "failed") or read_chassis(vm) != old:
            raise ValueError("VM or chassis changed")
        plan = disk_plan(vm, original, changed, blank) if disks else []
        created = []
        temp_fd, temp_name = tempfile.mkstemp(prefix=".chassis-review-", suffix=".toml", dir=vm)
        try:
            with os.fdopen(temp_fd, "w") as stream:
                stream.write(new)
                stream.flush()
                os.fsync(stream.fileno())
            os.chmod(temp_name, stat.S_IMODE(chassis.stat().st_mode))
            checked([svc["executable"], "config", "--config", temp_name], 60)
            if props(svc["unit"])["ActiveState"] not in ("inactive", "failed") or read_chassis(vm) != old:
                raise ValueError("VM or chassis changed during validation")
            if hardware:
                # The lock we hold makes inventory report this VM as running.
                # Instead recheck the managed service, protection and chassis
                # while still holding our exclusive lock.
                fresh = inventory()
                current, current_svc = target(fresh)
                if (current["protected"] or current_svc["ActiveState"] not in ("inactive", "failed")
                        or current_svc.get("MainPID") != "0" or read_chassis(vm) != old):
                    raise ValueError("VM protection, service or chassis changed during validation")
                hardware_policy(original, changed, row, fresh, disks=disks)
                if disks:
                    plan = disk_plan(vm, original, changed, blank)
                if ((vm / ".solstice-template").exists() or read_chassis(vm) != old
                        or props(svc["unit"])["ActiveState"] not in ("inactive", "failed")):
                    raise ValueError("VM changed before commit")
            if validate_only:
                return "Native configuration validation passed"
            if new == old:
                return "No changes"
            stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
            backup = vm / ("chassis.toml.before-remote-edit-" + stamp)
            with backup.open("x") as stream:
                stream.write(old)
                stream.flush()
                os.fsync(stream.fileno())
            if disks:
                create_blank_disks(vm, plan, created)
                disk_plan(vm, original, changed, blank, created=created)
                if ((vm / ".solstice-template").exists() or read_chassis(vm) != old
                        or props(svc["unit"])["ActiveState"] not in ("inactive", "failed")):
                    raise ValueError("VM changed before disk configuration commit")
            os.replace(temp_name, chassis)
            return str(backup)
        except Exception as exc:
            if created:
                raise RuntimeError("Apply failed; new files retained for inspection: " + ", ".join(created) + ": " + str(exc)) from exc
            raise
        finally:
            if os.path.exists(temp_name):
                os.unlink(temp_name)
    finally:
        os.close(fd)

rows = inventory()
if mode == "inventory":
    print(json.dumps(rows))
else:
    row, svc = target(rows)
    unit = svc["unit"]
    if mode == "panel":
        vm = root / row["name"]
        if (row["protected"] or row["state"] != "running" or row.get("model") == "S38"
                or svc["ActiveState"] != "active"):
            raise ValueError("The native panel requires a running, unprotected AS/400")
        boot = boot_vm(svc)
        if boot is None or boot[0] != row["name"] or not os.isatty(0) or not os.isatty(1):
            raise ValueError("The native panel requires a verified associated executable and an SSH terminal")
        executable = boot[1]
        os.execv(executable, [executable, "panel", str(vm)])
    elif mode == "logs":
        print(checked(["journalctl", "--no-pager", "-u", unit, "-n", "250", "-o", "short-iso"]))
    elif mode in ("read", "hardware_read"):
        vm = root / row["name"]
        text = read_chassis(vm)
        snapshot = {"text": text, "sha256": hashlib.sha256(text.encode()).hexdigest()}
        if mode == "hardware_read":
            if row["protected"] or row["state"] != "stopped" or svc["ActiveState"] not in ("inactive", "failed") or svc["MainPID"] != "0":
                raise ValueError("Remote hardware requires a stopped, unprotected VM")
            snapshot["storage"] = storage_snapshot(vm)
            snapshot["panel_firmware"] = (vm / "storage/panel-b10.rom").is_file()
        print(json.dumps(snapshot))
    elif mode == "edit":
        print(edit(row, svc))
    elif mode in ("hardware_validate", "hardware_edit"):
        print(edit(row, svc, hardware=True, validate_only=mode == "hardware_validate"))
    elif mode == "media_read":
        print(json.dumps(media_snapshot(row, svc, data["kind"], data["directory"])))
    elif mode == "media_change":
        print(json.dumps(media_change(row, svc, data)))
    elif mode == "ipl_once":
        if svc["ActiveState"] not in ("inactive", "failed"):
            raise ValueError("Complete guest shutdown and stop its service first")
        start_safe(row, rows)
        if data["ipl"] not in ("A", "B", "C") or data["keyswitch"] not in ("N", "M"):
            raise ValueError("Invalid one-time IPL mode")
        token = uuid.uuid4().hex
        marker = root / row["name"] / (".launcher-ipl-once-" + token)
        args_match = re.fullmatch(r"\{\s*path=([^ ;]+)\s*;\s*argv\[\]=([^;]+)\s*;.*\}\s*", svc["ExecStart"])
        if not args_match:
            raise ValueError("Unsupported effective service command")
        args = shlex.split(args_match.group(2))
        payload = {"unit": unit, "fragment": svc["FragmentPath"], "args": args,
                   "ipl": data["ipl"], "keyswitch": data["keyswitch"], "token": token}
        fd = os.open(marker, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        os.close(fd)
        try:
            sys.exit(subprocess.call(["sudo", "--", "/usr/bin/python3", "-c", ONE_TIME_HELPER, json.dumps(payload)]))
        finally:
            marker.unlink(missing_ok=True)
    elif mode == "control":
        action = data["action"]
        if action not in ("start", "stop", "restart", "enable", "disable"):
            raise ValueError("Unsupported service operation")
        if action in ("start", "restart") and svc["ActiveState"] in ("inactive", "failed"):
            start_safe(row, rows)
        elif action == "start":
            raise ValueError("Service is already active or transitioning")
        elif action in ("stop", "restart"):
            if svc["ActiveState"] != "active" or not data.get("shutdown_confirmed"):
                raise ValueError("Normal guest shutdown must be confirmed before stopping an active emulator")
            if svc["MainPID"] != data["pid"]:
                raise ValueError("Emulator process changed; refresh and confirm again")
        if action == "enable" and row["protected"]:
            raise ValueError("Cannot enable protected template")
        result = subprocess.run(["sudo", "--", "systemctl", action, unit])
        if result.returncode:
            sys.exit(result.returncode)
        print(checked(["systemctl", "show", "--no-pager", "-p", "ActiveState", "-p", "SubState", "-p", "UnitFileState", unit]))
    elif mode == "follow":
        sys.exit(subprocess.call(["sudo", "--", "journalctl", "--no-pager", "-u", unit, "-n", "100", "-f"]))
    else:
        raise ValueError("Unsupported request")
'''


def command(profile, mode, data=None, tty=False):
    c = Connection(profile.host, profile.ssh_port)
    return c.ssh() + (["-t"] if tty else []) + [c.host, shlex.join(["python3", "-c", REMOTE, mode, profile.vm_root, json.dumps(data or {})])]


def request(profile, mode, data=None):
    result = subprocess.run(command(profile, mode, data), capture_output=True, text=True, timeout=300 if mode.startswith("media_") else 100)
    if result.returncode:
        raise ValueError(result.stderr.strip() or "Remote operation failed")
    return json.loads(result.stdout) if mode in ("inventory", "read", "hardware_read", "media_read", "media_change") else result.stdout.strip()


def selection(row):
    s = row.get("service")
    if not s:
        raise ValueError("No unique matching systemd service")
    return {"name": row["name"], "unit": s["unit"], "fragment": s["FragmentPath"],
            "exec": s["ExecStart"].split(" ; start_time=")[0], "pid": s["MainPID"]}


def control_command(profile, row, action, shutdown_confirmed=False):
    if action not in ("start", "stop", "restart", "enable", "disable"):
        raise ValueError("Invalid service action")
    if action in ("stop", "restart") and row["service"]["ActiveState"] == "active" and not shutdown_confirmed:
        raise ValueError("Confirm guest shutdown first")
    return command(profile, "control", {**selection(row), "action": action,
                                        "shutdown_confirmed": shutdown_confirmed}, tty=True)


def panel_command(profile, row):
    service = row.get("service") or {}
    if (row.get("state") != "running" or row.get("protected") or row.get("model") == "S38"
            or service.get("ActiveState") != "active"):
        raise ValueError("The native panel requires a running, unprotected AS/400")
    return command(profile, "panel", selection(row), tty=True)


def ipl_once_command(profile, row, ipl, keyswitch):
    if not row.get("service") or row["service"]["ActiveState"] not in ("inactive", "failed") or row.get("state") != "stopped" or row.get("protected"):
        raise ValueError("One-time IPL requires a stopped, unprotected VM with an inactive service")
    args = remote_ipl.boot_args(row["service"]["ExecStart"])
    remote_ipl.override_args(args, ipl, keyswitch)
    return command(profile, "ipl_once", {**selection(row), "ipl": ipl, "keyswitch": keyswitch}, tty=True)


def console_displays(row):
    displays = [hw.ConsoleDisplay(item["group"], item["address"], item["device"], item["port"], item["primary"],
                                  item.get("link", ""))
                for item in row.get("displays", ())]
    return sorted(displays, key=lambda display: (not display.primary, display.group, display.address))


def display_row(row, display):
    if display is None:
        return row
    if display not in console_displays(row):
        raise ValueError("The selected remote display changed")
    entry = next(item for item in row["displays"] if (item["group"], item["address"]) == (display.group, display.address))
    return {**row, "port": display.port, "listeners": entry["listeners"],
            "console_protocol": display.protocol, "console_device": display.device}


def console_endpoint(profile, row):
    port = row.get("port")
    if type(port) is not int or not 1 <= port <= 65535:
        raise ValueError("No console listener configured")
    addresses = row.get("listeners")
    if not addresses:
        raise ValueError("Console listener not observed; refresh after startup")
    import ipaddress
    host = profile.console_host or profile.host.rsplit("@", 1)[-1]
    if not any(a in ("*", "0.0.0.0", "::") or
               (not ipaddress.ip_address(a.split("%")[0]).is_loopback)
               for a in addresses):
        raise ValueError("Console is loopback-only. Use an SSH tunnel or edit listener addresses after guest shutdown.")
    return host, port


def launch_console(profile, row, settings):
    host, port = console_endpoint(profile, row)
    if row.get("console_protocol") == "TWX1":
        raise ValueError(hw.twx1_instructions(host, port))
    template = settings.get("terminal", {}).get("command", "")
    tterm = settings.get("tterm", {})
    # A synthetic path provides a name only; never read local VM data for
    # a remote VM or create a local VM directory.
    name = re.sub(r"[^A-Za-z0-9_.-]", "-", row["name"])
    terminal = settings.get("terminal", {})
    if row.get("console_protocol") == "Plain Telnet":
        argv = core.plain_telnet_command(host, port, settings=settings)
        return subprocess.Popen(argv, stdin=subprocess.DEVNULL, start_new_session=True)
    if core.terminal_mode(settings) in core.TN5250_CLIENTS:
        argv = core.tn5250_client_command(terminal, host, port, row.get("console_device") or "")
        options = ({"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt"
                   else {"start_new_session": True})
        return subprocess.Popen(argv, stdin=subprocess.DEVNULL, **options)
    if terminal.get("mode") == "em34xx":
        argv = core.em34xx_command(terminal, host, port, Path(name), row.get("console_device") or "",
                                  target_os_override="Unknown", remote=True)
        return subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL, start_new_session=True)
    device = row.get("console_device") or "3179-2"
    if tterm.get("enabled") and device == "3476-EA":
        raise ValueError("The managed TTerm 3179-2 template cannot announce IBM-3476-EA; choose a compatible TN5250 client")
    argv = core.terminal_command(template, host, port, Path(name), "IBM-" + device, target_os_override="Unknown")
    if tterm.get("enabled"):
        core.tterm_managed_template(template)
        suffix = hashlib.sha256(host.encode()).hexdigest()[:8]
        argv[2] = core.validate_tterm_profile_name(f"Solstice Remote {name[:64]} {port} {suffix}")
        core.ensure_tterm_profile(Path(tterm["db_path"]).expanduser(), tterm["template"],
                                  tterm.get("prefix") or "Solstice", host, port, profile_name=argv[2])
    elif "{host}" not in template and "{address}" not in template:
        raise ValueError("Remote console command must include {host} or {address}")
    return subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL, start_new_session=True)
