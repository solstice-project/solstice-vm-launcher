"""Read-only build provenance. Embedded metadata is never inferred from a checkout."""
from datetime import datetime, timezone
from functools import lru_cache
import hashlib
import os
from pathlib import Path
import re
import shutil
import subprocess

STAMP = re.compile(r"^solstice (\S+) (\S+?)(\+dirty)? \(([^)]+)\) (\S+), built ([^,]+), (.+)$")
UPSTREAM = "https://github.com/solstice-project/solstice.git"


def parse_version(line):
    line = line.strip()
    result = {"version_output": line}
    match = STAMP.fullmatch(line)
    if match:
        version, commit, dirty, branch, profile, built, rustc = match.groups()
        result.update(version=version, commit=commit, dirty=bool(dirty) if commit != "unknown" else None,
                      branch=branch, profile=profile, built_utc=built, rustc=rustc)
    else:
        short = re.match(r"^solstice (\S+)", line)
        if short:
            result["version"] = short.group(1)
    return result


def _run(args, timeout=4):
    env = dict(os.environ, GIT_TERMINAL_PROMPT="0", GIT_OPTIONAL_LOCKS="0")
    try:
        result = subprocess.run(args, capture_output=True, text=True, errors="replace",
                                timeout=timeout, env=env)
        if result.returncode == 0:
            return result.stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        pass
    return None


def _identity(path):
    st = path.stat()
    return (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)


@lru_cache(maxsize=128)
def _inspect(path, identity, fingerprint):
    st = Path(path).stat()
    result = {"executable": path, "file_modified_utc": datetime.fromtimestamp(
        st.st_mtime, timezone.utc).isoformat(timespec="seconds"), "size_bytes": st.st_size}
    output = _run([path, "--version"])
    if output:
        result.update(parse_version(output.splitlines()[0]))
    else:
        result["version_error"] = "Version unavailable"
    if fingerprint:
        h = hashlib.sha256()
        with open(path, "rb") as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                h.update(chunk)
        result["sha256"] = h.hexdigest()
    if _identity(Path(path)) != identity:
        return {"executable": path, "version_error": "Executable changed during inspection"}
    return result


def as400_panel_executable(executable):
    """Find the panel from the selected build, not another build on PATH."""
    if not executable:
        return None
    try:
        path = Path(shutil.which(str(executable)) or executable).expanduser().resolve(strict=True)
        if not path.is_file() or not os.access(path, os.X_OK):
            return None
        panel = path.with_name("solstice-as400-panel" + (".exe" if path.suffix.lower() == ".exe" else ""))
        if panel.is_file() and os.access(panel, os.X_OK):
            return str(panel)
    except (OSError, ValueError, RuntimeError):
        pass
    return None


def as400_panel_command(executable, vm, config):
    machine = config.get("machine", {})
    if not machine.get("model") or machine.get("model") == "S38" or machine.get("image") == "s38":
        raise ValueError("The AS/400 hardware panel does not support this machine.")
    panel = as400_panel_executable(executable)
    if not panel:
        raise ValueError("The selected Solstice build has no solstice-as400-panel executable next to it. "
                         "Build the matching solstice-as400-panel package or use the existing graphical panel.")
    return [panel, str(Path(vm).resolve())]


def inspect(executable, fingerprint=False):
    if not executable:
        return {"version_error": "No executable configured"}
    path = Path(executable).expanduser()
    try:
        path = Path(shutil.which(str(path)) or path).resolve()
        if not path.is_file() or not os.access(path, os.X_OK):
            raise OSError("Missing or not executable")
        result = dict(_inspect(str(path), _identity(path), fingerprint))
        qa = path.with_name("solstice-qa" + path.suffix if path.suffix == ".exe" else "solstice-qa")
        result["qa_runner"] = str(qa) if qa.is_file() and os.access(qa, os.X_OK) else None
        result["as400_panel"] = as400_panel_executable(path)
        return result
    except (OSError, ValueError, OverflowError, RuntimeError) as exc:
        return {"executable": str(path), "version_error": str(exc)}


def boot_panel_flags(executable):
    """Return boot modes whose native usage advertises --no-panel."""
    try:
        path = Path(shutil.which(executable) or executable).expanduser().resolve(strict=True)
        return _boot_panel_flags(str(path), _identity(path))
    except (OSError, ValueError, RuntimeError):
        return frozenset()


@lru_cache(maxsize=32)
def _boot_panel_flags(executable, identity):
    # With no machine directory, this cannot IPL. Some releases print usage
    # to stderr and exit nonzero even though the usage is available.
    try:
        result = subprocess.run([executable, "boot", "--help"], capture_output=True,
                                text=True, errors="replace", timeout=3)
    except (OSError, subprocess.TimeoutExpired):
        return frozenset()
    usage = (result.stdout + "\n" + result.stderr).replace("\\\n", " ")
    modes = set()
    for line in usage.splitlines():
        if re.match(r"^\s*(?:usage:\s*)?(?:\S*[/\\])?solstice(?:\.exe)?\s+boot\s+", line, re.I):
            if re.search(r"(?<![\w-])--no-panel(?![\w-])", line):
                modes.add("resume" if "--resume" in line else "ipl")
    return frozenset(modes)


def refresh():
    _inspect.cache_clear()
    _boot_panel_flags.cache_clear()


def checkout(executable, commit=None, upstream=False):
    """Read local Git data; explicit upstream check uses ls-remote, never fetch/pull."""
    if not executable:
        return {}
    path = Path(shutil.which(str(executable)) or executable).expanduser().resolve()
    if not path.parent.is_dir():
        return {}
    # Avoid accidentally treating an installed binary in an unrelated checkout as Solstice.
    root = next((p for p in path.parents if (p / ".git").exists()
                 and (p / "crates" / "solstice" / "Cargo.toml").is_file()), None)
    if root is None:
        return {"checkout_status": "Source checkout not identified"}
    git = ["git", "-C", str(root)]
    head = _run(git + ["rev-parse", "HEAD"])
    result = {"checkout": str(root), "checkout_head": head,
              "checkout_branch": _run(git + ["rev-parse", "--abbrev-ref", "HEAD"])}
    status = _run(git + ["status", "--porcelain", "--untracked-files=no"])
    result["checkout_dirty"] = bool(status) if status is not None else None
    result["rebuild_status"] = ("Checkout differs from compiled revision" if head and commit
                                and commit != "unknown" and not head.startswith(commit)
                                else "Checkout has tracked changes; rebuild may be needed" if status
                                else "Revision matches; binary identity is separate" if head and commit
                                and head.startswith(commit) else "Compiled revision unknown")
    if upstream:
        remote = _run(["git", "ls-remote", UPSTREAM, "refs/heads/main"], timeout=12)
        tip = remote.split()[0] if remote else None
        if not tip or not re.fullmatch(r"[0-9a-f]{40,64}", tip):
            result["upstream_status"] = "Upstream unavailable"
        else:
            result["upstream_main"] = tip
            if commit and tip.startswith(commit):
                result["upstream_status"] = "Compiled revision matches upstream main"
            elif not commit or not re.fullmatch(r"[0-9a-f]{7,64}", commit):
                result["upstream_status"] = "Compiled revision unknown"
            else:
                counts = _run(git + ["rev-list", "--left-right", "--count", commit + "..." + tip])
                if counts and re.fullmatch(r"\d+\s+\d+", counts):
                    ahead, behind = map(int, counts.split())
                    result.update(upstream_ahead=ahead, upstream_behind=behind,
                                  upstream_status=f"Compiled revision: {ahead} ahead, {behind} behind upstream main")
                    if behind:
                        result["recent_upstream"] = _run(git + ["log", "-5", "--oneline", commit + ".." + tip])
                else:
                    result["upstream_status"] = "Different revision; ancestry unavailable locally (no fetch performed)"
    return result


def provenance(executable, chassis):
    data = inspect(executable, fingerprint=True)
    machine = chassis.get("machine", {})
    clock = chassis.get("clock", {})
    result = {"build_metadata": data, "machine_at_launch": dict(machine),
              "clock_at_launch": dict(clock),
              "provenance_scope": "Pre-launch executable inspection and declared chassis; missing clock keys use emulator defaults"}
    if machine.get("image", "risc-i-base") == "risc-i-base" and machine.get("model") not in {"A02", "B10", "S38"}:
        result["risc_clock_defaults_reference"] = {"source": "host", "rate": 51200000, "idle_advance": True,
                                                   "idle_wait_max": 0.02, "fast_forward": "refused"}
    return result
