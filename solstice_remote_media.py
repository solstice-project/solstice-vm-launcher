"""Remote live removable media, executed under the existing SSH account.

The native emulator owns all media I/O. Only managed running services with
verified process identity are eligible. No launcher installation or sudo.
"""
REMOTE = r'''
def media_identity(row, svc):
    vm = root / row["name"]
    current = props(svc["unit"])
    if (current.get("ActiveState") != "active" or
            current.get("MainPID") != svc["MainPID"] or
            boot_vm(current) != (row["name"], svc["executable"]) or
            lock_state(vm) != "running"):
        raise ValueError("Managed running emulator changed; refresh remote inventory")
    pid = int(current["MainPID"])
    if pid <= 0:
        raise ValueError("No running service process")
    proc = Path("/proc") / str(pid)
    if not os.path.samestat((proc / "exe").stat(), Path(svc["executable"]).stat()):
        raise ValueError("Service executable changed or does not match running process")
    args = (proc / "cmdline").read_bytes().split(b"\0")
    if len(args) < 3 or args[1] != b"boot" or Path(os.fsdecode(args[2])).resolve() != vm:
        raise ValueError("Cannot verify running emulator command")
    ticks = (proc / "stat").read_text().rsplit(")", 1)[1].split()[19]
    session = (vm / "sessions/current").resolve(strict=True)
    if not session.is_dir() or session.parent != (vm / "sessions").resolve():
        raise ValueError("Current session is not a private VM session directory")
    return {"pid": pid, "start": ticks, "session": str(session),
            "chassis": hashlib.sha256(read_chassis(vm).encode()).hexdigest()}

def media_status(exe, vm, kind):
    args = [exe, "media", str(vm)] + (["--tape"] if kind == "tape" else [])
    output = checked(args + ["status"], 12)
    for line in output.splitlines():
        if kind == "tape":
            if line == "in the tape unit: no cartridge":
                return {"path": None, "volume": "", "line": line}
            match = re.fullmatch(r"in the tape unit: (.+?) \(volume (.*?)\)", line)
            if match:
                path = Path(match[1])
                if not path.is_absolute():
                    raise ValueError("Unrecognized relative mounted tape path")
                return {"path": str(path.resolve()), "volume": match[2], "line": line}
        else:
            if line == "in the drive: no media":
                return {"path": None, "volume": "", "line": line}
            match = re.fullmatch(r"in the drive: (.+) \(volume (.*?), \d+ blocks, since step \d+\)(.*)", line)
            if match:
                path, volume, origin = match.groups()
                for prefix in ("  decompressed from ", "  fetched from "):
                    if origin.startswith(prefix):
                        path = origin[len(prefix):]
                        break
                return {"path": path, "volume": volume, "line": line}
    raise ValueError("Solstice did not report recognized " + kind + " status")

def media_suffix(path, kind):
    return path.name.lower().endswith((".tap",) if kind == "tape" else
        (".iso", ".iso.gz", ".iso.bz2", ".udf", ".udf.gz", ".udf.bz2"))

def media_directory(directory, kind):
    base = Path(directory).expanduser().resolve(strict=True)
    if not base.is_dir():
        raise ValueError("Select an existing directory on the remote host")
    entries, truncated = [], False
    for index, path in enumerate(base.iterdir()):
        if index >= 5000:
            truncated = True
            break
        if path.name.startswith(".") or path.is_symlink():
            continue
        if path.is_dir():
            entries.append({"path": str(path), "directory": True})
        elif path.is_file() and media_suffix(path, kind):
            entries.append({"path": str(path), "directory": False, "size": path.stat().st_size})
    return {"directory": str(base), "entries": sorted(entries, key=lambda e: (not e["directory"], e["path"].casefold())),
            "truncated": truncated}

def media_candidate(directory, name, kind):
    base = Path(directory).expanduser().resolve(strict=True)
    path = Path(name)
    if not path.is_absolute() or path.parent != base or path.is_symlink() or not media_suffix(path, kind):
        raise ValueError("Select a regular media image from the current remote directory")
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or (kind == "tape" and info.st_nlink != 1):
        raise ValueError("Tape must be a private regular file without hard links; optical must be regular")
    return path, (info.st_dev, info.st_ino)

def media_snapshot(row, svc, kind, directory):
    if kind not in ("tape", "optical"):
        raise ValueError("Unknown removable drive")
    vm = root / row["name"]
    token = media_identity(row, svc)
    cfg = tomllib.loads(read_chassis(vm))
    if not cfg.get(kind, {}).get("type"):
        raise ValueError("No configured " + kind + " drive")
    mounted = media_status(svc["executable"], vm, kind)
    listing = media_directory(directory, kind)
    if media_identity(row, svc) != token:
        raise ValueError("Running session changed during inspection")
    return {"identity": token, "mounted": mounted, **listing}

def media_check_sharing(row, path, kind):
    for other in inventory():
        if other.get("error"):
            raise ValueError("Incomplete VM inventory: " + other["name"])
        vm = root / other["name"]
        cfg = tomllib.loads(read_chassis(vm))
        for disk in cfg.get("disk_unit", {}).values():
            if (vm / disk["image"]).resolve() == path:
                raise ValueError("Media path is configured as a disk: " + other["name"])
        if kind != "tape" or other["name"] == row["name"] or not cfg.get("tape", {}).get("type"):
            continue
        if other["state"] == "stopped":
            continue
        peer = other.get("service")
        if other["state"] != "running" or not peer:
            raise ValueError("Cannot verify tape use by " + other["name"])
        before = media_identity(other, peer)
        mounted = media_status(peer["executable"], vm, "tape")
        if media_identity(other, peer) != before:
            raise ValueError("Peer session changed during tape inspection")
        if mounted["path"] and (Path(mounted["path"]).resolve() == path or
                                os.path.samefile(mounted["path"], path)):
            raise ValueError("Tape is already mounted by " + other["name"])

def media_change(row, svc, payload):
    kind, op = payload["kind"], payload["operation"]
    if kind not in ("tape", "optical") or op not in ("load", "eject") or payload.get("confirmed") is not True:
        raise ValueError("Invalid or unconfirmed media operation")
    vm = root / row["name"]
    if row["protected"] or (vm / ".solstice-template").exists():
        raise ValueError("Protected template")
    fd = os.open(root / ".launcher-media.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError("Invalid media operation lock")
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        def verify():
            if ((vm / ".solstice-template").exists() or
                    media_identity(row, svc) != payload["identity"]):
                raise ValueError("Running session changed or VM is protected; refresh")
        def status():
            return media_status(svc["executable"], vm, kind)
        def invoke(action, path=None):
            verify()
            args = [svc["executable"], "media", str(vm)] + (["--tape"] if kind == "tape" else [])
            checked(args + [action] + ([str(path)] if path is not None else []), 45)
            verify()
        verify()
        mounted = status()
        if mounted != payload["mounted"]:
            raise ValueError("Mounted media changed; refresh")
        if not tomllib.loads(read_chassis(vm)).get(kind, {}).get("type"):
            raise ValueError("No configured drive")
        if op == "eject":
            if not mounted["path"]:
                raise ValueError("Drive is already empty")
            invoke("eject")
            actual = status()
            if actual["path"] is not None:
                raise RuntimeError("Eject not confirmed by current drive status")
        else:
            path, fingerprint = media_candidate(payload["directory"], payload["path"], kind)
            if mounted["path"] == str(path):
                raise ValueError("Selected image is already mounted")
            media_check_sharing(row, path, kind)
            verify()
            if status() != mounted:
                raise ValueError("Drive changed before exchange")
            if media_candidate(payload["directory"], payload["path"], kind)[1] != fingerprint:
                raise ValueError("Selected media file changed")
            if kind == "tape" and mounted["path"]:
                invoke("eject")
                if status()["path"] is not None:
                    raise RuntimeError("Tape eject not confirmed; no new tape loaded")
                # Recheck after eject. A failed exchange can leave the drive empty.
                media_check_sharing(row, path, kind)
                if status()["path"] is not None:
                    raise ValueError("Tape drive changed before mount")
            if media_candidate(payload["directory"], payload["path"], kind)[1] != fingerprint:
                raise ValueError("Selected media file changed before mount")
            invoke("load", path)
            actual = status()
            if not actual["path"] or Path(actual["path"]).resolve() != path:
                raise RuntimeError("Load not confirmed by current drive status")
        verify()
        return actual
    finally:
        os.close(fd)
'''
