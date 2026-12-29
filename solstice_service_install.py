"""Review a published VM and install independent systemd units via interactive SSH.

The launcher never receives a sudo password. The privileged program is supplied
by the local launcher, not loaded from a user-writable remote unit draft.
"""
import json
import re
import shlex
import shutil
import subprocess

import solstice_remote_hosts as hosts
from solstice_remote_import import Connection

# Shared by the local review and the fixed privileged program.
RENDER = r'''
def validate(d):
    import re
    from pathlib import PurePosixPath
    def path(value):
        if not isinstance(value, str) or not re.fullmatch(r"/[A-Za-z0-9_./-]+", value) or ".." in PurePosixPath(value).parts:
            raise ValueError("Unsafe service path")
    def name(value, pattern):
        if not isinstance(value, str) or not re.fullmatch(pattern, value):
            raise ValueError("Unsafe service identifier")
    for key in ("root", "home", "executable"):
        path(d[key])
    name(d["name"], r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
    if d["name"].startswith("tap-"):
        raise ValueError("Reserved service name")
    for key in ("username", "group"):
        name(d[key], r"[A-Za-z_][A-Za-z0-9_-]*")
    if type(d["uid"]) is not int or d["uid"] <= 0:
        raise ValueError("Service must run as an unprivileged user")
    for key in ("remote_sha256", "final_chassis_sha256"):
        name(d[key], r"[0-9a-f]{64}")
    if not isinstance(d["ports"], list) or not d["ports"] or len(set(d["ports"])) != len(d["ports"]):
        raise ValueError("Missing or duplicate listeners")
    if any(type(p) is not int or not 1024 <= p <= 65535 for p in d["ports"]):
        raise ValueError("Unsafe listener port")
    if d["tap"]:
        for key in ("tap", "bridge"):
            name(d[key], r"[A-Za-z0-9][A-Za-z0-9_.-]{0,14}")
        if d["tap"] == d["bridge"]:
            raise ValueError("TAP and bridge must be different")
    elif d["bridge"]:
        raise ValueError("Disconnected deployment cannot select a bridge")
    if type(d["enable"]) is not bool or type(d["start"]) is not bool:
        raise ValueError("Invalid service action")


def render(d):
    validate(d)
    vm = d["root"].rstrip("/") + "/" + d["name"]
    name = "solstice-" + d["name"] + ".service"
    tap_name = "solstice-tap-" + d["name"] + ".service"
    dependency = ("Requires=" + tap_name + "\nAfter=" + tap_name + "\n") if d["tap"] else ""
    result = {name: "[Unit]\nDescription=Solstice AS/400 " + d["name"] +
              "\nWants=network-online.target\nAfter=network-online.target\n" + dependency +
              "\n[Service]\nType=simple\nUser=" + d["username"] + "\nGroup=" + d["group"] +
              "\nWorkingDirectory=" + vm + "\nEnvironment=HOME=" + d["home"] +
              "\nExecStart=" + d["executable"] + " boot " + vm + " --ipl A --keyswitch N --lan-trace quiet" +
              "\nRestart=no\nTimeoutStopSec=30\n\n[Install]\nWantedBy=multi-user.target\n"}
    if d["tap"]:
        tap = "/sys/class/net/" + d["tap"]
        bridge = "/sys/class/net/" + d["bridge"]
        # No flush or deletion. An existing interface is reused only if its
        # TAP mode, owner, and master already match. Partial creation fails closed.
        shell = ("if /usr/bin/test -e " + tap + "; then "
                 "/usr/bin/test -f " + tap + "/tun_flags; "
                 "/usr/bin/test \"$(( $(/usr/bin/cat " + tap + "/tun_flags) & 2 ))\" -eq 2; "
                 "/usr/bin/test \"$(/usr/bin/cat " + tap + "/owner)\" = " + str(d["uid"]) + "; "
                 "/usr/bin/test " + tap + "/master -ef " + bridge + "; "
                 "else /usr/sbin/ip tuntap add dev " + d["tap"] + " mode tap user " + str(d["uid"]) + "; "
                 "/usr/sbin/ip link set dev " + d["tap"] + " master " + d["bridge"] + "; fi; "
                 "/usr/sbin/ip link set dev " + d["tap"] + " up")
        result[tap_name] = ("[Unit]\nDescription=Dedicated Solstice TAP " + d["tap"] +
                            "\nWants=network-online.target\nAfter=network-online.target systemd-networkd.service\n"
                            "\n[Service]\nType=oneshot\nRemainAfterExit=yes\n"
                            "ExecStartPre=/usr/bin/test -d " + bridge + "/bridge\n"
                            "ExecStart=:/bin/sh -ec '" + shell + "'\n"
                            "\n[Install]\nWantedBy=multi-user.target\n")
    return result
'''
_scope = {}
exec(RENDER, _scope)
render_units = _scope["render"]

DISCOVER = r'''
import json, os, stat, sys
from pathlib import Path
root = Path(sys.argv[1]).expanduser().resolve(strict=True)
rows = []
for vm in sorted(root.iterdir()):
    if vm.name.startswith(".") or vm.is_symlink() or not vm.is_dir():
        continue
    folder = vm / ".launcher-deployment"
    path = folder / "manifest.json"
    if not folder.is_dir() or folder.is_symlink() or path.is_symlink() or not path.is_file():
        continue
    try:
        if path.stat().st_size > 32 * 1024 * 1024:
            raise ValueError("Manifest exceeds inspection limit")
        data = json.loads(path.read_text())
        fields = ("root", "name", "uid", "username", "executable", "remote_sha256",
                  "final_chassis_sha256", "ports", "tap", "bridge")
        row = {key: data[key] for key in fields}
        if row["name"] != vm.name or row["root"] != str(root):
            raise ValueError("Manifest destination differs from actual directory")
        rows.append(row)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        rows.append({"name": vm.name, "error": str(exc)})
print(json.dumps(rows))
'''

PRIVILEGED = RENDER + r'''
import hashlib, json, os, pwd, grp, re, stat, subprocess, sys, tomllib
from pathlib import Path
d = json.loads(sys.argv[1])
units = render(d)
unit = "solstice-" + d["name"] + ".service"
root = Path(d["root"])
vm = root / d["name"]
written = []

def call(*args):
    subprocess.run(args, check=True, timeout=120)

def digest(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise ValueError("Expected regular file: " + str(path))
        h = hashlib.sha256()
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(chunk)
        return h.hexdigest()

def endpoints(cfg):
    result = []
    for group in ("station", "twinax_station", "work_station"):
        for station in cfg.get(group, {}).values():
            if "port" in station:
                result.append(station["port"])
    if "control_port" in cfg.get("listen", {}):
        result.append(cfg["listen"]["control_port"])
    return result

def check():
    if os.geteuid() != 0 or int(os.environ.get("SUDO_UID", "-1")) != d["uid"]:
        raise ValueError("Run through sudo as the deployment SSH account")
    account = pwd.getpwuid(d["uid"])
    if (account.pw_name, grp.getgrgid(account.pw_gid).gr_name, account.pw_dir) != (d["username"], d["group"], d["home"]):
        raise ValueError("Service account changed")
    if vm.resolve() != vm or vm.stat().st_uid != d["uid"] or not vm.is_dir():
        raise ValueError("Published directory changed or is not owned by deployment account")
    chassis = vm / "chassis.toml"
    executable = Path(d["executable"])
    if executable.resolve() != executable or digest(executable) != d["remote_sha256"]:
        raise ValueError("Published emulator fingerprint changed")
    if digest(chassis) != d["final_chassis_sha256"]:
        raise ValueError("Published chassis changed; review deployment again")
    with chassis.open("rb") as stream:
        config = tomllib.load(stream)
    if sorted(endpoints(config)) != sorted(d["ports"]) or (config.get("lan", {}).get("tap") or "") != d["tap"]:
        raise ValueError("Published listener/TAP configuration differs")
    if (vm / ".lock").exists() or (vm / ".lock").is_symlink():
        raise ValueError("Deployment already has a machine lock; inspect manually before installing")
    for other in root.iterdir():
        if other == vm or other.name.startswith(".") or not other.is_dir() or other.is_symlink():
            continue
        ch = other / "chassis.toml"
        if not ch.is_file():
            continue
        if ch.is_symlink():
            raise ValueError("Cannot safely inspect other VM chassis")
        with ch.open("rb") as stream:
            cfg = tomllib.load(stream)
        if set(endpoints(cfg)) & set(d["ports"]):
            raise ValueError("Port collision with " + other.name)
        if d["tap"] and cfg.get("lan", {}).get("tap") == d["tap"]:
            raise ValueError("TAP collision with " + other.name)
    result = subprocess.run(["/usr/bin/ss", "-H", "-ltn"], capture_output=True, text=True, check=True, timeout=10)
    for line in result.stdout.splitlines():
        fields = line.split()
        if len(fields) >= 4:
            port = re.search(r":(\d+)$", fields[3])
            if port and int(port.group(1)) in d["ports"]:
                raise ValueError("Listener port already in use: " + port.group(1))
    if d["tap"]:
        if (Path("/sys/class/net") / d["tap"]).exists():
            raise ValueError("Dedicated TAP already exists; refusing initial installation")
        if not (Path("/sys/class/net") / d["bridge"] / "bridge").is_dir():
            raise ValueError("Deployment bridge unavailable")
        if not Path("/usr/sbin/ip").is_file():
            raise ValueError("ip utility unavailable")
    for name in units:
        result = subprocess.run(["/usr/bin/systemctl", "show", "--property=LoadState", "--value", name],
                                capture_output=True, text=True, timeout=10)
        if result.stdout.strip() != "not-found":
            raise ValueError("Service exists or cannot be verified: " + name)

try:
    check()
    # All names and contents are regenerated from validated parameters. Never
    # install a file directly from the user-writable .launcher-deployment folder.
    for name, contents in units.items():
        path = Path("/etc/systemd/system") / name
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o644)
        written.append(str(path))
        with os.fdopen(fd, "w") as stream:
            stream.write(contents)
            stream.flush()
            os.fsync(stream.fileno())
    call("/usr/bin/systemctl", "daemon-reload")
    if d["enable"]:
        call("/usr/bin/systemctl", "enable", unit)
    if d["start"]:
        call("/usr/bin/systemctl", "start", unit)
    print("Installed:", *written, sep="\n")
    for name in units:
        subprocess.run(["/usr/bin/systemctl", "show", "--no-pager",
                        "-p", "LoadState", "-p", "ActiveState", "-p", "UnitFileState", name], check=False, timeout=10)
    print("Guest IPL completion is not established by systemd status.")
except Exception as exc:
    print("Service provisioning not completed:", exc, file=sys.stderr)
    if written:
        print("Newly written files retained for inspection:", *written, sep="\n", file=sys.stderr)
    sys.exit(1)
'''


def discover(profile):
    if profile.service_mode != "system":
        raise ValueError("Only system-level services are supported")
    report = hosts.probe(profile)
    conn = Connection(profile.host, profile.ssh_port)
    command = conn.ssh() + [conn.host, shlex.join(["python3", "-c", DISCOVER, profile.vm_root])]
    result = subprocess.run(command, capture_output=True, text=True, timeout=60)
    if result.returncode:
        raise RuntimeError(result.stderr.strip() or "Deployment discovery failed")
    rows = json.loads(result.stdout)
    if not isinstance(rows, list):
        raise ValueError("Invalid deployment discovery response")
    return report, rows


def specification(profile, report, row, *, enable=False, start=False):
    if report.get("configured_profile") != profile.record():
        raise ValueError("Host profile changed; inspect again")
    if row.get("error"):
        raise ValueError(row["error"])
    if not report.get("vm_inventory_complete") or report.get("listening_tcp_ports") is None:
        raise ValueError("Remote VM and listener inventory must be complete")
    if not report.get("tools", {}).get("sudo"):
        raise ValueError("Remote sudo is unavailable")
    if row["root"] != report["vm_root"]["path"] or row["uid"] != report["uid"] or row["username"] != report["username"]:
        raise ValueError("Published destination or account differs from current host")
    if row["executable"] != report["emulator"]["path"] or row["remote_sha256"] != report["emulator"].get("sha256"):
        raise ValueError("Remote build differs from the published fingerprint")
    vm = next((v for v in report["vms"] if v["name"] == row["name"]), None)
    if not vm or vm.get("state_observed") != "no lock observed":
        raise ValueError("Expected an unused published VM without a machine lock")
    if sorted(vm.get("ports", [])) != sorted(row["ports"]) or (vm.get("tap") or "") != row["tap"]:
        raise ValueError("Published configuration differs from discovery")
    if set(row["ports"]) & set(report["listening_tcp_ports"]):
        raise ValueError("A published port is already listening")
    for other in report["vms"]:
        if other["name"] != row["name"] and (set(row["ports"]) & set(other.get("ports", []))
                 or row["tap"] and other.get("tap") == row["tap"]):
            raise ValueError("Published configuration conflicts with " + other["name"])
    if row["tap"]:
        if row["bridge"] != profile.bridge:
            raise ValueError("Published bridge differs from host profile")
        if not any(x["name"] == row["bridge"] and x["kind"] == "bridge" and x["up"] for x in report["interfaces"]):
            raise ValueError("Published bridge unavailable")
        if any(x["name"] == row["tap"] for x in report["interfaces"]):
            raise ValueError("Dedicated TAP already exists")
    d = {**row, "group": report["group"], "home": report["home"], "enable": enable, "start": start}
    units = render_units(d)
    current = report["services"]["system"]["unit_files"]
    if not current.get("ok"):
        raise ValueError("System service inventory unavailable")
    existing = {line.split()[0] for line in current["output"].splitlines() if line.split()}
    if set(units) & existing:
        raise ValueError("One or more services already exist; installation never replaces units")
    return d


def install_command(profile, spec):
    render_units(spec)
    conn = Connection(profile.host, profile.ssh_port)
    return conn.ssh() + ["-t", conn.host, shlex.join(["sudo", "--", "/usr/bin/python3", "-c", PRIVILEGED,
                                                       json.dumps(spec, ensure_ascii=True)])]
