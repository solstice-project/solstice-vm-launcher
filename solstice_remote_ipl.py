"""One-time remote service IPL override.

The ordinary unit is not edited. A runtime drop-in is installed only for the
explicit start operation, and removed after systemd accepts or rejects it.
A one-use token consumed by the unprivileged service also protects against
repeating the special IPL if the temporary override cannot be cleaned up.
"""
# This fixed program runs in the administrator's interactive sudo session.
# Only simple, explicit Solstice boot commands are supported.
LOGIC = r'''
import re
import shlex

def boot_args(raw):
    match = re.fullmatch(r"\{\s*path=([^ ;]+)\s*;\s*argv\[\]=([^;]+)\s*;.*\}\s*", raw)
    if not match or raw.count("argv[]=") != 1:
        raise ValueError("Unsupported systemd boot command")
    args = shlex.split(match.group(2))
    if len(args) < 3 or args[0] != match.group(1):
        raise ValueError("Unsupported boot command")
    if not re.fullmatch(r"/[A-Za-z0-9_./-]+/solstice", args[0]) or args[1] != "boot":
        raise ValueError("Expected an explicit Solstice boot command")
    if not re.fullmatch(r"/[A-Za-z0-9_./-]+", args[2]):
        raise ValueError("Unsupported VM path")
    if any(".." in x.split("/") for x in (args[0], args[2])):
        raise ValueError("Unsafe boot path")
    options = args[3:]
    if len(options) % 2:
        raise ValueError("Unsupported boot options")
    pairs = list(zip(options[::2], options[1::2]))
    allowed = {"--ipl", "--keyswitch", "--lan-trace"}
    if any(k not in allowed or not re.fullmatch(r"[A-Za-z0-9_.-]+", v) for k,v in pairs):
        raise ValueError("Custom boot options require a separate review; no override applied")
    settings = dict(pairs)
    if len(settings) != len(pairs) or settings.get("--ipl") not in ("A", "B", "C") or settings.get("--keyswitch") not in ("N", "M"):
        raise ValueError("Expected an explicit normal disk IPL configuration")
    return args

def override_args(args, ipl, keyswitch):
    if ipl not in ("A", "B", "C") or keyswitch not in ("N", "M"):
        raise ValueError("Choose A/B/C and Normal/Manual; D requires media selection")
    result = list(args)
    result[result.index("--ipl") + 1] = ipl
    result[result.index("--keyswitch") + 1] = keyswitch
    return result

def override_text(args, ipl, keyswitch, token):
    if not re.fullmatch(r"[0-9a-f]{32}", token):
        raise ValueError("Invalid one-time IPL token")
    changed = override_args(args, ipl, keyswitch)
    # Every path and argument came from a strictly validated effective unit.
    # The shell runs as the existing non-root service user. Consume the token
    # before exec; if cleanup was interrupted, subsequent starts use defaults.
    marker = args[2] + "/.launcher-ipl-once-" + token
    script = ("if /usr/bin/test -f " + marker + "; then /usr/bin/rm -- " + marker +
              " || exit 1; exec " + " ".join(changed) +
              "; else exec " + " ".join(args) + "; fi")
    return "[Service]\nExecStart=\nExecStart=:/bin/sh -ec '" + script + "'\n"
'''
_scope = {}
exec(LOGIC, _scope)
boot_args = _scope["boot_args"]
override_args = _scope["override_args"]
override_text = _scope["override_text"]

HELPER = LOGIC + r'''
import json, os, pwd, signal, stat, subprocess, sys, time
from pathlib import Path

d = json.loads(sys.argv[1])
unit = d["unit"]
if not re.fullmatch(r"solstice-[A-Za-z0-9][A-Za-z0-9_.-]*\.service", unit) or unit.startswith("solstice-tap"):
    raise ValueError("Not a supported emulator service")
uid = int(os.environ.get("SUDO_UID", "-1"))
if os.geteuid() != 0 or uid <= 0:
    raise ValueError("Use interactive sudo as the deployment account")
account = pwd.getpwuid(uid).pw_name

def ctl(*args):
    return subprocess.run(["/usr/bin/systemctl", *args], check=True,
                          capture_output=True, text=True, timeout=120).stdout

def properties():
    keys = ("Id", "LoadState", "ActiveState", "MainPID", "User", "ExecStart",
            "FragmentPath", "NeedDaemonReload", "Type", "Restart", "DropInPaths")
    out = ctl("show", "--no-pager", *["--property=" + k for k in keys], unit)
    return dict(line.split("=", 1) for line in out.splitlines() if "=" in line)

def verify():
    p = properties()
    args = boot_args(p.get("ExecStart", ""))
    if (p.get("Id") != unit or p.get("LoadState") != "loaded"
            or p.get("ActiveState") not in ("inactive", "failed") or p.get("MainPID") != "0"
            or p.get("User") != account or p.get("NeedDaemonReload") != "no"
            or p.get("Type") not in ("simple", "exec") or p.get("Restart") != "no"
            or p.get("DropInPaths") or p.get("FragmentPath") != d["fragment"]
            or args != d["args"]):
        raise ValueError("Service changed, is active, has existing overrides, or is unsupported")
    return args

def interrupt(signum, frame):
    raise InterruptedError("One-time IPL interrupted")

for sig in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT):
    signal.signal(sig, interrupt)

args = verify()
text = override_text(args, d["ipl"], d["keyswitch"], d["token"])
parent = Path("/run/systemd/system")
directory = parent / (unit + ".d")
path = directory / "90-solstice-launcher-one-time-ipl.conf"
# Do not use a user-controlled path for root writes, or replace any existing
# drop-ins. Refuse even an existing empty directory for this first implementation.
if parent.is_symlink() or not parent.is_dir() or parent.stat().st_uid != 0:
    raise ValueError("Unexpected systemd runtime directory")
created = False
written = False
try:
    directory.mkdir(mode=0o755)
    created = True
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o644)
    written = True
    with os.fdopen(fd, "w") as stream:
        stream.write(text)
        stream.flush()
        os.fsync(stream.fileno())
    ctl("daemon-reload")
    ctl("start", unit)
    # Type=simple start may return before the shell executes Solstice. Do
    # not let the caller remove its unused token or report success yet.
    wanted = override_args(args, d["ipl"], d["keyswitch"])
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        state = properties()
        pid = state.get("MainPID", "0")
        if state.get("ActiveState") not in ("active", "activating") or not pid.isdigit() or pid == "0":
            raise ValueError("Emulator exited before the selected IPL could be verified")
        try:
            actual = Path("/proc", pid, "cmdline").read_bytes().rstrip(b"\0").split(b"\0")
            if actual == [os.fsencode(a) for a in wanted]:
                break
        except (FileNotFoundError, ProcessLookupError):
            pass
        time.sleep(0.1)
    else:
        raise ValueError("Unable to verify the selected emulator boot arguments; inspect the guest and journal")
    print("One-time IPL process verified:", d["ipl"], d["keyswitch"])
    print(ctl("show", "--no-pager", "-p", "ActiveState", "-p", "MainPID", unit))
finally:
    # Do not stop the launched guest. Only restore the next boot command.
    # Even if the helper is killed, a consumed token makes the wrapper fall
    # back to the original command on the following start.
    try:
        if written:
            path.unlink()
        if created:
            directory.rmdir()
        if created:
            ctl("daemon-reload")
            restored = properties()
            if boot_args(restored.get("ExecStart", "")) != args:
                raise ValueError("Could not verify restored default boot command")
            print("Default service IPL restored; running guest unchanged.")
    except Exception as exc:
        print("ATTENTION: runtime override cleanup failed:", exc, file=sys.stderr)
        print("Inspect this exact runtime override before further service changes:", path, file=sys.stderr)
        raise
'''
