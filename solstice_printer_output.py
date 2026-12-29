"""Read-only Solstice cable and numbered printer output, locally and over SSH."""
import json
import shlex
import subprocess
from solstice_remote_import import Connection

SCANNER = r'''
import os, re, stat, time, tomllib
from pathlib import Path
LIMIT = 1024 * 1024
MAX_JOBS = 2000
JOB = re.compile(r"([0-9]{6,})\.txt", re.ASCII)

def regular(path):
    try:
        st = path.lstat()
        return st if stat.S_ISREG(st.st_mode) else None
    except FileNotFoundError:
        return None

def read_preview(path):
    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_NOFOLLOW", 0)
    if not regular(path):
        return None
    try:
        fd = os.open(path, flags)
    except FileNotFoundError:
        return None
    with os.fdopen(fd, "rb") as stream:
        before = os.fstat(stream.fileno())
        if not stat.S_ISREG(before.st_mode):
            return None
        start = max(0, before.st_size - LIMIT)
        stream.seek(start)
        data = stream.read(LIMIT)
        after = os.fstat(stream.fileno())
    def signature(st):
        return (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)
    current = regular(path)
    if current is None or signature(before) != signature(after) or signature(before) != signature(current):
        return None
    if start and b"\n" in data:
        data = data.split(b"\n", 1)[1]
    return {"text": data.decode("utf-8", errors="replace"), "truncated": bool(start)}

def snapshot(vm, printer=None, job=None, follow=True, cleared=None, show_cleared=False):
    cutoff = time.time_ns()
    vm = Path(vm)
    config = tomllib.loads((vm / "chassis.toml").read_text(encoding="utf-8"))
    printers = []
    for addr, p in sorted(config.get("printer", {}).items()):
        output = p.get("output")
        if isinstance(output, str) and output:
            folder = Path(output)
            if not folder.is_absolute():
                folder = vm / folder
            printers.append({"address": addr, "device": str(p.get("device", "")), "folder": str(folder)})
    for addr, p in sorted(config.get("twinax_station", {}).items()):
        if p.get("device") in ("5225-1", "3812-1") and re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", addr):
            printers.append({"address": addr, "device": p["device"], "folder": str(vm / "printers" / addr),
                             "cable": True})
    result = {"printers": printers, "printer": None, "jobs": [], "job": None,
              "preview": None, "older_jobs_omitted": False, "clear_before_ns": cutoff,
              "clearable_count": 0, "cleared_count": 0, "folder": None}
    if not printers:
        return result
    chosen = next((p for p in printers if p["address"] == printer), printers[0])
    result["printer"] = chosen["address"]
    folder = Path(chosen["folder"])
    result["folder"] = str(folder)
    marker = (cleared or {}).get(chosen["address"], {})
    previous = marker.get("before_ns", 0) if marker.get("folder") == str(folder) else 0
    if type(previous) is not int or previous < 0:
        previous = 0
    if not folder.exists():
        return result
    if not folder.is_dir():
        raise ValueError("Configured printer output is not a directory: " + str(folder))
    jobs = []
    for path in folder.iterdir():
        match = JOB.fullmatch(path.name)
        if not match:
            continue
        st = regular(path)
        if st is None:
            continue
        raw = regular(path.with_suffix(".scs"))
        # Keep unfinished jobs visible even if they predate a clear action.
        # A later rewrite, new raw companion, or reused number has newer
        # timestamps and will become visible again. Use host-side clock.
        finished_ns = max(st.st_mtime_ns, st.st_ctime_ns, raw.st_mtime_ns, raw.st_ctime_ns) if raw else None
        hidden = finished_ns is not None and finished_ns <= previous
        if hidden:
            result["cleared_count"] += 1
            if not show_cleared:
                continue
        elif finished_ns is not None and finished_ns <= cutoff:
            result["clearable_count"] += 1
        jobs.append({"id": match.group(1), "size": st.st_size, "mtime_ns": st.st_mtime_ns,
                     "scs": raw is not None, "path": str(path), "cleared": hidden})
    jobs.sort(key=lambda j: (int(j["id"]), j["id"]), reverse=True)
    result["older_jobs_omitted"] = len(jobs) > MAX_JOBS
    if chosen.get("cable"):
        text = folder / "printer.txt"
        raw = folder / "printer.scs"
        active_text, active_scs = regular(text), regular(raw)
        if active_text or active_scs:
            st = active_text or active_scs
            jobs.insert(0, {"id": "Active", "size": st.st_size, "mtime_ns": st.st_mtime_ns, "active": True,
                            "scs": active_scs is not None, "path": str(text), "cleared": False})
    selected = next((j for j in jobs if j["id"] == job), None)
    visible = jobs[:MAX_JOBS]
    if selected and selected not in visible:
        visible.append(selected)
    result["jobs"] = visible
    if jobs:
        selected = jobs[0] if follow or selected is None else selected
        result["job"] = selected["id"]
        result["preview"] = read_preview(Path(selected["path"]))
    return result
'''
_scope = {}
exec(SCANNER, _scope)
snapshot = _scope["snapshot"]

REMOTE = SCANNER + r'''
import json, sys
root = Path(sys.argv[1]).expanduser().resolve(strict=True)
d = json.loads(sys.argv[2])
name = d["vm"]
if not isinstance(name, str) or name in ("", ".", "..") or Path(name).name != name or name.startswith("."):
    raise ValueError("Invalid VM directory")
vm = root / name
if vm.is_symlink() or not vm.is_dir() or (vm / "chassis.toml").is_symlink():
    raise ValueError("VM or chassis unavailable")
print(json.dumps(snapshot(vm, d.get("printer"), d.get("job"), d.get("follow", True),
                          d.get("cleared"), d.get("show_cleared", False))))
'''

def remote_snapshot(profile, vm, printer=None, job=None, follow=True, cleared=None, show_cleared=False):
    c = Connection(profile.host, profile.ssh_port)
    payload = {"vm": vm, "printer": printer, "job": job, "follow": follow,
               "cleared": cleared or {}, "show_cleared": show_cleared}
    command = c.ssh() + [c.host, shlex.join(["python3", "-c", REMOTE, profile.vm_root, json.dumps(payload)])]
    result = subprocess.run(command, capture_output=True, text=True, timeout=15)
    if result.returncode:
        raise ValueError(result.stderr.strip() or "Remote printer inspection failed")
    return json.loads(result.stdout)

def display_text(text):
    return text.replace("\f", "\n" + "-" * 40 + " PAGE BREAK " + "-" * 40 + "\n")
