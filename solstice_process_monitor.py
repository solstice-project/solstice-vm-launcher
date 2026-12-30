"""Read-only Linux and macOS host activity for verified Solstice boot processes."""
from collections import deque
from dataclasses import dataclass
import os
from pathlib import Path
import shutil
import sys
import time

import solstice_media_manager as media


@dataclass(frozen=True)
class Snapshot:
    pid: int
    start: int
    at: float
    cpu_seconds: float
    rss: int
    read_bytes: int | None
    write_bytes: int | None
    uptime: float | None


@dataclass(frozen=True)
class Reading:
    at: float
    cpu: float | None
    rss: int
    read_rate: float | None
    write_rate: float | None
    uptime: float | None
    duration: float = 0


def read_snapshot(pid, proc_root=Path("/proc"), *, now=None, io=True):
    """Read cumulative process counters, without assuming a simple comm field."""
    proc = proc_root / str(pid)
    hz = os.sysconf("SC_CLK_TCK")
    fields = (proc / "stat").read_text().rsplit(")", 1)[1].split()
    if fields[0] in ("Z", "X", "x"):
        raise ValueError("Process exited")
    start = int(fields[19])
    cpu = (int(fields[11]) + int(fields[12])) / hz
    rss = max(0, int(fields[21])) * os.sysconf("SC_PAGE_SIZE")
    counters = {}
    if io:
        try:
            counters = {k: int(v) for k, v in
                        (line.split(":", 1) for line in (proc / "io").read_text().splitlines())}
        except (OSError, ValueError):
            pass
    try:
        uptime = max(0, float((proc_root / "uptime").read_text().split()[0]) - start / hz)
    except (OSError, ValueError, IndexError):
        uptime = None
    # Reject a PID that disappeared or was reused during these reads.
    if int(media._start_ticks(proc)) != start:
        raise ValueError("Process identity changed")
    return Snapshot(pid, start, time.monotonic() if now is None else now, cpu, rss,
                    counters.get("read_bytes"), counters.get("write_bytes"), uptime)


def delta(previous, current):
    same = previous and (previous.pid, previous.start) == (current.pid, current.start)
    elapsed = current.at - previous.at if same else 0
    def rate(old, new):
        if elapsed <= 0 or old is None or new is None or new < old:
            return None
        return (new - old) / elapsed
    cpu = rate(previous.cpu_seconds, current.cpu_seconds) if same else None
    return Reading(current.at, None if cpu is None else cpu * 100, current.rss,
                   rate(previous.read_bytes, current.read_bytes) if same else None,
                   rate(previous.write_bytes, current.write_bytes) if same else None,
                   current.uptime, elapsed if elapsed > 0 else 0)


def allowed_executables(settings, vm):
    paths = [settings.get("solstice"), *settings.get("builds", {}).values()]
    paths += [s.get("executable") for s in settings.get("sessions", [])
              if s.get("vm") == str(vm.resolve())]
    preference = settings.get("vm_builds", {}).get(str(vm.resolve()), {})
    if isinstance(preference, dict):
        paths.append(preference.get("executable"))
    return {Path(shutil.which(p) or p).expanduser().resolve()
            for p in paths if isinstance(p, str) and p}


def supported():
    return sys.platform.startswith("linux") or sys.platform == "darwin"


def mac_usage(pid, io):
    """Darwin sys/resource.h rusage_info_v2. CPU and start are Mach ticks."""
    import ctypes as c

    class Usage(c.Structure):
        _fields_ = [("uuid", c.c_uint8 * 16), ("user", c.c_uint64),
                    ("system", c.c_uint64), ("events", c.c_uint64 * 4),
                    ("resident", c.c_uint64), ("footprint", c.c_uint64),
                    ("start", c.c_uint64), ("exit_and_children", c.c_uint64 * 7),
                    ("reads", c.c_uint64), ("writes", c.c_uint64)]

    libc = c.CDLL(None)
    data = Usage()
    scale = (c.c_uint32 * 2)()
    libc.mach_absolute_time.restype = c.c_uint64
    if (libc.mach_timebase_info(c.byref(scale)) or not scale[1]
            or libc.proc_pid_rusage(pid, 2, c.byref(data)) or not data.start):
        raise OSError("Process counters unavailable")
    seconds = scale[0] / scale[1] / 1e9
    return Snapshot(pid, data.start, time.monotonic(), (data.user + data.system) * seconds,
                    data.resident, data.reads if io else None, data.writes if io else None,
                    (libc.mach_absolute_time() - data.start) * seconds)


def mac_snapshot(pid, vm, allowed, io):
    if not media.darwin_process_executable(pid, vm, allowed):
        return None
    try:
        first = mac_usage(pid, io)
        if (media.darwin_process_executable(pid, vm, allowed)
                and mac_usage(pid, False).start == first.start):
            return first
    except (OSError, AttributeError):
        pass
    return None


def verified_snapshot(pid, vm, allowed, proc_root, io=True):
    try:
        if not isinstance(pid, int) or pid <= 0:
            return None
        proc = proc_root / str(pid)
        snap = read_snapshot(pid, proc_root, io=io)
        if (media.process_executable(pid, vm, allowed, proc_root)
                and media._owns_machine_lock(proc, vm)
                and int(media._start_ticks(proc)) == snap.start):
            return snap
    except (OSError, ValueError, IndexError):
        pass
    return None


class Monitor:
    """Keep only recent in-memory samples for currently running VMs."""
    def __init__(self, proc_root=Path("/proc")):
        self.proc_root = proc_root
        self.previous = {}
        self.history = {}

    def clear(self):
        self.previous.clear()
        self.history.clear()

    def find(self, settings, vm, io):
        allowed = allowed_executables(settings, vm)
        if not allowed:
            return None
        if sys.platform == "darwin" and self.proc_root == Path("/proc"):
            if media.machine_state(vm) != "running":
                return None
            old = self.previous.get(vm)
            if old and (snap := mac_snapshot(old.pid, vm, allowed, io)) and snap.start == old.start:
                return snap
            matches = [s for pid in media._darwin_pids()
                       if (s := mac_snapshot(pid, vm, allowed, io))]
            return matches[0] if len(matches) == 1 else None
        old = self.previous.get(vm)
        pids = ([old.pid] if old else []) + [
            s.get("pid") for s in reversed(settings.get("sessions", []))
            if s.get("vm") == str(vm.resolve())]
        for pid in pids:
            snap = verified_snapshot(pid, vm, allowed, self.proc_root, io)
            if snap:
                return snap
        # Terminal-started or reattached guests may have no recorded PID.
        # Check executable and VM argv before reading per-process I/O.
        matches = []
        try:
            for proc in self.proc_root.iterdir():
                if proc.name.isdecimal():
                    pid = int(proc.name)
                    if media.process_executable(pid, vm, allowed, self.proc_root):
                        snap = verified_snapshot(pid, vm, allowed, self.proc_root, io)
                        if snap:
                            matches.append(snap)
        except OSError:
            return None
        return matches[0] if len(matches) == 1 else None

    def sample(self, settings, running, history_seconds=300, io=True):
        running = set(running) if supported() else set()
        for vm in set(self.previous) | set(self.history):
            if vm not in running:
                self.previous.pop(vm, None)
                self.history.pop(vm, None)
        for vm in running:
            snap = self.find(settings, vm, io)
            old = self.previous.get(vm)
            if not snap:
                self.previous.pop(vm, None)
                self.history.pop(vm, None)
                continue
            if not old or (old.pid, old.start) != (snap.pid, snap.start):
                self.history[vm] = deque()
            history = self.history[vm]
            history.append(delta(old, snap))
            while history and history[0].at < snap.at - history_seconds:
                history.popleft()
            self.previous[vm] = snap

    def latest(self, vm):
        history = self.history.get(vm)
        return history[-1] if history else None

    def average(self, vm, seconds=60):
        history = self.history.get(vm)
        if not history:
            return None
        end = history[-1].at
        weighted = [(r.cpu, min(r.duration, r.at - (end - seconds)))
                    for r in history if r.cpu is not None and r.at > end - seconds
                    and r.duration > 0]
        weight = sum(t for _, t in weighted)
        return sum(v * t for v, t in weighted) / weight if weight else None
