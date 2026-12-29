"""Read-only log discovery and launcher-observed process exit metadata."""
from datetime import datetime
import shlex
from pathlib import Path


def discover_logs(vm):
    """Find operator, terminal and native session logs, including stopped VMs."""
    vm = Path(vm).resolve()
    candidates = []
    for folder in (vm / "launcher-logs", vm / "sessions"):
        if not folder.is_dir():
            continue
        if folder.name == "launcher-logs":
            candidates.extend(folder.glob("*.log"))
        else:
            for session in folder.iterdir():
                if session.is_dir():
                    candidates.extend(session.glob("*.log"))
    found = {}
    for path in candidates:
        try:
            actual = path.resolve(strict=True)
            if not actual.is_relative_to(vm) or not actual.is_file():
                continue
            found[actual] = actual.stat().st_mtime_ns
        except OSError:
            continue
    return sorted(found, key=lambda p: (found[p], str(p)), reverse=True)


def log_label(vm, path):
    relative = path.relative_to(Path(vm).resolve())
    if relative.parts[0] == "launcher-logs":
        return ("Operator" if path.name.startswith("boot-") else "Launcher") + " | " + path.name
    return "Session | " + str(Path(*relative.parts[1:]))


def read_tail(path, limit=262144):
    """Bound the amount read even for multi-gigabyte IPL traces."""
    with Path(path).open("rb") as stream:
        size = stream.seek(0, 2)
        start = max(0, size - limit)
        stream.seek(start)
        data = stream.read(limit)
    return data.decode("utf-8", errors="replace"), start, size


def latest_ipl_sessions(settings):
    """Index the latest recorded launch per VM, ignoring invalid timestamps.

    A launch timestamp is not evidence that the guest completed its IPL.
    Older launcher records contain local, offset-free ISO timestamps.
    """
    latest = {}
    for session in settings.get("sessions", []):
        if not isinstance(session, dict):
            continue
        vm, started = session.get("vm"), session.get("started")
        if not isinstance(vm, str) or not vm or not isinstance(started, str):
            continue
        try:
            when = datetime.fromisoformat(started)
            instant = when.timestamp()
        except (ValueError, OverflowError, OSError):
            continue
        previous = latest.get(vm)
        if previous is None or instant >= previous[0]:
            latest[vm] = (instant, when, session)
    return latest


def exit_diagnostic(settings, vm, pid, log, returncode, elapsed):
    """Bounded plain-text diagnostics for the exact observed launch."""
    vm = Path(vm).resolve()
    session = next((s for s in reversed(settings.get("sessions", []))
                    if s.get("vm") == str(vm) and s.get("pid") == pid
                    and s.get("log") == str(log)), {})
    command = session.get("command")
    lines = [f"VM: {vm.name}", f"Exit status: {returncode} after {elapsed:.1f}s",
             "Build: " + str(session.get("build") or "Not recorded"),
             "Executable: " + str(session.get("executable") or "Not recorded"),
             "Command: " + (shlex.join(command) if command else "Not recorded"),
             f"Log: {log}"]
    try:
        output, start, size = read_tail(log, limit=4096)
        if output:
            panel = [line for line in output.splitlines() if line.lstrip().startswith(("MFIOP|", "PANEL|"))]
            if panel:
                lines.append(f"2507 or panel messages in operator log excerpt: {len(panel)}")
        lines += ["", "Last 4096 bytes of operator log:" if start else "Operator log:",
                  output.strip() or "(No output captured)"]
    except OSError as exc:
        lines += ["", f"Cannot read operator log: {exc}"]
    return "\n".join(lines)


def record_exit(settings, vm, pid, log, returncode, elapsed):
    """Annotate only the matching launch, not an older session with a reused PID."""
    for session in reversed(settings.get("sessions", [])):
        if (session.get("vm") == str(Path(vm).resolve())
                and session.get("pid") == pid and session.get("log") == str(log)):
            session.update(returncode=returncode,
                           exited=datetime.now().isoformat(timespec="seconds"),
                           observed_elapsed_seconds=round(elapsed, 1))
            return True
    return False
