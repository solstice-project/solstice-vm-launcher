"""Native QA runner integration, job persistence and bounded result access."""
from dataclasses import dataclass
from datetime import datetime
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from uuid import uuid4

import solstice_import as vm_import
import solstice_launcher as core
import solstice_hardware as hw
import solstice_meridian as meridian
import solstice_qa_pack as pack


MAX_OUTPUT = 256 * 1024
MAX_SUMMARY = 8 * 1024 * 1024
OPTIONS = {"media", "solstice", "results", "phases", "from", "repeat", "isolate", "keep"}
REQUIRED_OPTIONS = {"solstice", "results"}
ARTIFACTS = (
    "report.html", "summary.json", "junit.xml", "console.txt", "operator.log",
    "events.jsonl", "trace.log", "boot.out",
)
COMPONENT = re.compile(r"[^/\\\x00-\x1f]+")
STAMP = re.compile(r"^\[\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\]\s?")


def state_dir(config):
    config = Path(config).expanduser().resolve()
    return config.with_name(config.name + ".qa")


def timestamp():
    return datetime.now().astimezone().isoformat(timespec="seconds")


def read_json(path, limit=MAX_SUMMARY):
    try:
        with path.open("rb") as stream:
            data = stream.read(limit + 1)
        if len(data) <= limit:
            value = json.loads(data)
            return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        pass
    return {}


def write_json(path, data):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, filename = tempfile.mkstemp(dir=path.parent, prefix=".qa-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(data, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
        os.replace(filename, path)
    finally:
        Path(filename).unlink(missing_ok=True)


def executable(value):
    if value:
        path = Path(value).expanduser()
        if not path.is_file() and "/" not in value:
            path = Path(shutil.which(value) or value)
        if path.is_file() and core.is_executable(str(path)):
            # Keep the registered entry point, including symlinks and their basename.
            return str(path.absolute())
    return ""


def runner_for(build, override=""):
    if override:
        return str(Path(override).expanduser().absolute())
    if not build:
        return ""
    path = Path(build).expanduser().absolute()
    sibling = path.with_name("solstice-qa" + path.suffix if path.suffix == ".exe" else "solstice-qa")
    compiled = path.resolve().with_name(sibling.name)
    return str(sibling if executable(str(sibling)) or not executable(str(compiled)) else compiled)


def capture(argv, timeout=20):
    # A temporary file keeps unexpected program output out of process memory.
    with tempfile.TemporaryFile() as output:
        result = subprocess.run(argv, stdin=subprocess.DEVNULL, stdout=output,
                                stderr=subprocess.STDOUT, timeout=timeout, check=False)
        size = output.tell()
        output.seek(0)
        text = output.read(MAX_OUTPUT).decode("utf-8", errors="replace").strip()
        return result.returncode, text + ("\n[Output truncated]" if size > MAX_OUTPUT else "")


def version(program):
    if not executable(program):
        return "Unavailable"
    code, output = capture([program, "--version"], timeout=5)
    return output.splitlines()[0] if code == 0 and output else "Version unavailable"


@dataclass(frozen=True)
class Capabilities:
    emulator: str
    runner: str
    emulator_version: str
    runner_version: str
    options: frozenset
    check: bool
    run: bool
    error: str = ""


def probe(build, runner):
    if not executable(runner):
        root = pack.checkout_for(build)
        source = str(root / "crates") if root else "the Solstice checkout's crates directory"
        return Capabilities(build, runner, version(build), "Unavailable", frozenset(), False, False,
                            f"Build the QA runner in {source} with cargo build --release -p solstice -p solstice-qa, "
                            "then register that build or browse to solstice-qa.")
    emulator_version = version(build)
    runner_version = version(runner)
    _, usage = capture([runner, "--help"], timeout=5)
    if not re.search(r"\bsolstice-qa\s+run\b", usage):
        _, usage = capture([runner], timeout=5)
    options = frozenset(re.findall(r"--([a-z][a-z-]*)\b", usage)) & OPTIONS
    can_check = bool(re.search(r"\bsolstice-qa\s+check\b", usage))
    can_run = bool(re.search(r"\bsolstice-qa\s+run\b", usage))
    error = ""
    if not can_check or not can_run or not REQUIRED_OPTIONS <= options:
        error = "The runner did not advertise check, run, --solstice and --results."
    elif emulator_version == "Unavailable":
        error = "Select an available registered Solstice emulator build."
    elif emulator_version == "Version unavailable":
        error = "The emulator did not report a version. The native runner requires solstice --version."
    return Capabilities(build, runner, emulator_version, runner_version, options, can_check, can_run, error)


def native_check(runner, source, pack_path=None):
    if not executable(runner):
        raise ValueError("Select an executable solstice-qa runner")
    if pack_path is not None:
        return capture([runner, "check", str(pack_path)])
    with tempfile.TemporaryDirectory(prefix="solstice-qa-check-") as directory:
        path = Path(directory) / "draft.pack"
        path.write_bytes(source.encode("utf-8"))
        return capture([runner, "check", str(path)])


@dataclass(frozen=True)
class Request:
    state: Path
    id: str
    pack_path: Path
    source: str
    mappings: dict
    media_root: str
    result_root: Path
    capabilities: Capabilities
    build_name: str
    phases: tuple[int, ...] = ()
    retained: Path | None = None
    isolate: bool = False
    keep: bool = True
    repeat: int = 1

    @property
    def job(self):
        return self.state / "jobs" / self.id

    @property
    def results(self):
        return self.result_root / ("qa-" + self.id)

    @property
    def execution_pack(self):
        return self.job / self.pack_path.name

    @property
    def media_dir(self):
        return self.job / "media"

    def command(self):
        caps = self.capabilities
        argv = [caps.runner, "run", str(self.execution_pack), "--solstice", caps.emulator,
                "--results", str(self.results)]
        if "media" in caps.options:
            argv += ["--media", str(self.media_dir)]
        for flag, value, include in (
            ("phases", ",".join(map(str, self.phases)), bool(self.phases)),
            ("from", str(self.retained), self.retained is not None),
            ("repeat", str(self.repeat), self.repeat != 1),
            ("isolate", None, self.isolate),
            ("keep", None, self.keep),
        ):
            if include:
                argv.append("--" + flag)
                if value is not None:
                    argv.append(value)
        return argv

    def command_text(self):
        return shlex.join(self.command())


def job_id():
    return uuid4().hex[:12]


def available_flag(request, flag, enabled):
    if enabled and flag not in request.capabilities.options:
        raise ValueError(f"The selected QA runner does not advertise --{flag}")


def _safe_component(value):
    return bool(COMPONENT.fullmatch(value)) and value not in (".", "..")


def _private_paths(metadata):
    """Guard launcher-owned results and known external chassis write targets."""
    for label, value in [("release", metadata.release)] + [
        (f"line {m.line} generated medium", m.name) for m in metadata.media if m.span is None
    ] + [(f"phase {p.number} retained state", name) for p in metadata.phases
         for name in (p.from_state, p.keep) if name]:
        try:
            tokens, _ = pack.tokenize(value)
            name = tokens[0].value if len(tokens) == 1 else ""
        except ValueError:
            name = ""
        if not _safe_component(name):
            raise ValueError(f"Unsafe path component for {label}: {value}")
    if any(arg.split("=", 1)[0] in ("--chassis", "--from") for arg in metadata.machine):
        raise ValueError("External machine templates are unsafe in QA packs. Use pack chassis settings or a phase with retained-state input.")
    for _, key, value, line in metadata.chassis:
        if re.search(r"(?:^|[-_.])(?:output|image|path|file|root|storage|directory|swap)(?:$|[-_.])", key.lower()):
            path = Path(value)
            if path.is_absolute() or ".." in path.parts or value.startswith("~") or "://" in value:
                raise ValueError(f"Line {line}: chassis {key} must stay within the new machine directory")


def _ports(metadata):
    ports = []
    flags = metadata.machine
    for i, arg in enumerate(flags):
        flag, sep, value = arg.partition("=")
        if flag not in ("--station", "--control-port"):
            continue
        if not sep:
            value = flags[i + 1] if i + 1 < len(flags) else ""
        if flag == "--station":
            _, sep, value = value.rpartition(":")
            if not sep:
                continue
        if value.isdecimal() and 0 < int(value) <= 65535:
            ports.append(int(value))
    for section, key, value, _ in metadata.chassis:
        if (section, key) in (("meridian.dlsw", "listen"), ("meridian.summary", "http")):
            ports.append(meridian.address(value, 2065 if key == "listen" else None)[1])
        if section == "mfiop" and key == "line":
            kind, _, port = hw.sdlc_endpoint(value)
            if kind == "listen":
                ports.append(port)
        if ((section.startswith(("station.", "work_station.", "twinax_station.")) and key == "port")
                or (section == "listen" and key == "control_port")):
            try:
                port = int(value.replace("_", ""), 0)
            except ValueError:
                continue
            if 0 < port <= 65535:
                ports.append(port)
    return ports


def preflight(request, metadata):
    caps = request.capabilities
    if not sys.platform.startswith("linux"):
        raise ValueError("Managed QA execution requires Linux")
    if caps.error or not caps.check or not caps.run:
        raise ValueError(caps.error or "The native runner must support check and run")
    if not executable(caps.runner) or not executable(caps.emulator):
        raise ValueError("The runner or emulator is missing or no longer executable")
    for flag, enabled in (
        ("keep", request.keep), ("isolate", request.isolate), ("repeat", request.repeat != 1),
        ("phases", bool(request.phases)), ("from", request.retained is not None),
    ):
        available_flag(request, flag, enabled)
    if not 1 <= request.repeat <= 2**32 - 1:
        raise ValueError("Repeat count must be at least 1 and fit the runner's 32-bit limit")
    if request.isolate and not shutil.which("bwrap"):
        raise ValueError("Install bubblewrap (bwrap) to use network isolation")
    _private_paths(metadata)
    if metadata.unreadable_media:
        numbers = ", ".join(map(str, metadata.unreadable_media))
        raise ValueError(f"Cannot safely map media declarations on lines {numbers}")
    if len({m.name for m in metadata.media}) != len(metadata.media):
        raise ValueError("Media names must be unique")
    selection = set(request.phases)
    phases = [p for p in metadata.phases if not selection or p.number in selection]
    if selection - {p.number for p in phases}:
        raise ValueError("Select phase numbers declared by this pack")
    kept = set()
    external_ports = []
    external_udp = []
    for i, phase in enumerate(metadata.phases):
        if phase not in phases:
            continue
        if phase.boot == "continue" and (i == 0 or metadata.phases[i - 1] not in phases):
            raise ValueError(f"Phase {phase.number} needs the preceding continued phase")
        if phase.from_state and phase.from_state not in kept:
            if not request.retained:
                raise ValueError(f"Phase {phase.number}: choose a retained-state directory holding {phase.from_state}")
            machine = request.retained / phase.from_state
            if machine.is_symlink() or not (machine / "chassis.toml").is_file():
                raise ValueError(f"Missing retained machine: {machine}")
            cfg = vm_import.check_source(machine)
            vm_import.check_tree(machine, allow_linked_cache=True)
            external_ports += hw.listener_ports(cfg)
            external_udp += hw.udp_endpoints(cfg)
            for table in ("work_station", "twinax_station"):
                for station in cfg.get(table, {}).values():
                    output = station.get("output")
                    if output and (Path(output).is_absolute() or ".." in Path(output).parts):
                        raise ValueError(f"Retained machine has an external printer output: {output}")
        if phase.keep:
            kept.add(phase.keep)
    if request.retained and not request.retained.is_dir():
        raise ValueError("The retained-state directory is unavailable")
    if not request.isolate:
        ports = _ports(metadata) + external_ports
        udp = list(external_udp)
        for section, key, value, _ in metadata.chassis:
            if (section == "mfiop" or section.startswith("communications_line.")) and key == "line":
                spec = hw.parse_sdlc_line(value)
                if spec.kind == "udp":
                    udp.append((spec.host.strip("[]"), spec.port))
        busy_udp = [endpoint for endpoint in sorted(set(udp)) if not core.udp_port_is_available(*endpoint)]
        if busy_udp:
            raise ValueError(f"Known UDP endpoints in use: {busy_udp}. Stop overlapping listeners or select network isolation.")
        busy = [port for port in sorted(set(ports)) if not core.port_is_available(port)]
        if busy:
            raise ValueError("Known listener ports in use: " + ", ".join(map(str, busy))
                             + ". Stop overlapping listeners or select network isolation.")
    return phases


def stage_media(request, metadata, phases):
    required = metadata.required_media(phases)
    replacements = {}
    failures = []
    copies = []
    for medium in metadata.media:
        if medium.span is None:
            continue
        if medium.name not in required:
            # Keep declarations for unselected phases without exposing the
            # original medium or making unnecessary copies.
            replacements[medium.name] = str(request.media_dir / f"unused-{medium.line}")
            continue
        original, status = pack.resolve_medium(medium, request.mappings, request.media_root)
        declared, actual = pack.media_kind(medium.location), pack.media_kind(original)
        if status != "Available" and not status.startswith("Remote"):
            failures.append(f"{medium.name}: {status} ({original})")
        elif (declared == "Tape" and actual != "Tape") or (declared == "Optical" and actual == "Tape"):
            failures.append(f"{medium.name}: the runner identifies tape images by their filename suffix "
                            f"({original} does not match the declared {declared.lower()} medium)")
        elif status.startswith("Remote"):
            if not shutil.which("curl"):
                failures.append(f"{medium.name}: install curl for HTTP(S) media")
            replacements[medium.name] = original
        elif actual == "Optical" and medium.name not in metadata.diskette_media:
            replacements[medium.name] = original
        else:
            target = request.media_dir / str(medium.line) / Path(original).name
            copies.append((Path(original), target))
            replacements[medium.name] = str(target)
    if failures:
        raise ValueError("\n".join(failures))
    for source, target in copies:
        target.parent.mkdir(mode=0o700)
        subprocess.run(["cp", "--reflink=auto", "--sparse=always", "--", str(source), str(target)],
                       check=True, stdin=subprocess.DEVNULL)
        if os.access(source, os.W_OK):
            target.chmod(0o600)
    return replacements


def prepare(request):
    request.state.mkdir(mode=0o700, parents=True, exist_ok=True)
    request.job.parent.mkdir(mode=0o700, exist_ok=True)
    request.job.mkdir(mode=0o700)
    request.media_dir.mkdir(mode=0o700)
    try:
        code, output = native_check(request.capabilities.runner, request.source)
        if code:
            raise ValueError(output or f"Native validation exited with status {code}")
        metadata = pack.inspect(request.source)
        phases = preflight(request, metadata)
        replacements = stage_media(request, metadata, phases)
        request.execution_pack.write_bytes(pack.execution_source(
            request.source, metadata, replacements).encode("utf-8"))
        code, output = native_check(request.capabilities.runner, "", request.execution_pack)
        if code:
            raise ValueError(output or f"Execution pack validation exited with status {code}")
        return output
    except BaseException:
        # No native run exists here. Remove only this job's fresh staging data.
        shutil.rmtree(request.job)
        raise


def _process_identity(pid):
    try:
        stat = Path(f"/proc/{pid}/stat").read_text()
        fields = stat[stat.rindex(")") + 2:].split()
        if fields[0] != "Z":
            boot = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
            return [pid, fields[19], boot]
    except (OSError, IndexError, ValueError):
        pass
    return None


def _alive(identity):
    return (isinstance(identity, list) and len(identity) == 3 and
            isinstance(identity[0], int) and identity[0] > 0 and _process_identity(identity[0]) == identity)


def launch_prepared(request):
    try:
        return launch(request)
    except (OSError, ValueError):
        # A pre-launch refusal can leave a large prepared tape. Once a
        # manifest exists, keep evidence and never remove its job directory.
        if not (request.job / "job.json").is_file():
            shutil.rmtree(request.job)
        raise


def launch(request):
    """Transfer the management lock to a detached supervisor and return promptly."""
    import fcntl

    metadata = pack.inspect(request.source)
    preflight(request, metadata)
    lock = request.state / "active.lock"
    with lock.open("a+b") as stream:
        try:
            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise ValueError("A managed QA run is already active for this launcher configuration") from exc
        if any(job.active for job in jobs(request.state)):
            raise ValueError("A previous QA runner is still active. Wait for it to finish before starting another.")
        request.results.mkdir(mode=0o700, parents=True)
        cache = request.results / "cache"
        cache.mkdir(mode=0o700)
        private_downloads = any(
            pack.is_url(value) and (pack.media_kind(value) != "Optical" or m.name in metadata.diskette_media)
            for m in metadata.media
            for value, _ in [pack.resolve_medium(m, request.mappings, request.media_root)]
        )
        if not private_downloads:
            downloads = request.state / "downloads"
            downloads.mkdir(mode=0o700, exist_ok=True)
            (cache / "media").symlink_to(downloads, target_is_directory=True)
        manifest = {
            "id": request.id, "pack": str(request.pack_path), "release": metadata.release,
            "build": request.build_name, "emulator": request.capabilities.emulator,
            "build_version": request.capabilities.emulator_version, "runner": request.capabilities.runner,
            "runner_version": request.capabilities.runner_version, "results": str(request.results),
            "started": timestamp(), "command": request.command(), "working_directory": str(request.job),
        }
        write_json(request.job / "job.json", manifest)
        write_json(request.state / "latest.json", {"id": request.id})
        with (request.job / "runner.log").open("ab") as log:
            supervisor = subprocess.Popen(
                [sys.executable, str(Path(__file__).resolve()), "supervise", str(request.job), str(stream.fileno())],
                stdin=subprocess.DEVNULL, stdout=log, stderr=log, start_new_session=True,
                cwd=request.job, pass_fds=(stream.fileno(),),
            )
        # Reap the detached child in a management process that stays open.
        import threading
        threading.Thread(target=supervisor.wait, daemon=True).start()
    return request.id


def supervise(job, lock_fd):
    manifest = read_json(job / "job.json")
    state = {"state": "starting", "supervisor": _process_identity(os.getpid())}
    state_file = job / "state.json"
    cancelled = False
    child = None
    write_json(state_file, state)
    try:
        if (job / "cancel").exists():
            state["state"] = "cancelled"
            return
        # Use a process group so the isolated runner also receives the
        # equivalent of Ctrl-C. The emulator owns its separate stop lifecycle.
        environment = os.environ.copy()
        environment.pop("SOLSTICE_QA_ISOLATED", None)
        # A desktop-launched process can inherit ignored SIGINT. Reset it in
        # this single-threaded supervisor before spawning the runner.
        signal.signal(signal.SIGINT, signal.SIG_DFL)
        child = subprocess.Popen(manifest["command"], cwd=job, env=environment,
                                 stdin=subprocess.DEVNULL, start_new_session=True, pass_fds=(lock_fd,))
        state.update(state="running", runner=_process_identity(child.pid))
        write_json(state_file, state)
        while child.poll() is None:
            if not cancelled and (job / "cancel").exists():
                try:
                    os.killpg(child.pid, signal.SIGINT)
                except ProcessLookupError:
                    pass
                else:
                    cancelled = True
                    state["state"] = "cancelling"
                    write_json(state_file, state)
            time.sleep(0.15)
        code = child.returncode
        state.update(exit_code=code)
        state["state"] = ("cancelled" if cancelled else
                          {0: "passed", 1: "failed", 2: "failed"}.get(code, "unknown"))
    except (OSError, ValueError, KeyError) as exc:
        state.update(state="unknown", error=str(exc))
        if child is not None:
            # Keep the supervisory lock and let a launched runner finish,
            # even if recording its state failed.
            child.wait()
    finally:
        state["finished"] = timestamp()
        write_json(state_file, state)


@dataclass(frozen=True)
class Job:
    path: Path
    manifest: dict
    status: dict

    @property
    def id(self):
        return self.manifest["id"]

    @property
    def active(self):
        return self.state in ("starting", "running", "cancelling")

    @property
    def state(self):
        state = self.status.get("state", "unknown")
        if state in ("starting", "running", "cancelling") and not _alive(self.status.get("supervisor")):
            return "running" if _alive(self.status.get("runner")) else "unknown"
        return state

    def cancel(self):
        if not self.active or not _alive(self.status.get("supervisor")):
            raise ValueError("The runner's supervisor is not available. Check its process and the results directory.")
        (self.path / "cancel").touch(mode=0o600)


def load_job(path):
    manifest = read_json(path / "job.json")
    if manifest.get("id") == path.name and isinstance(manifest.get("results"), str):
        return Job(path, manifest, read_json(path / "state.json"))
    return None


def latest_job(state):
    job_id = read_json(state / "latest.json").get("id")
    if isinstance(job_id, str) and re.fullmatch(r"[0-9a-f]{12}", job_id):
        return load_job(state / "jobs" / job_id)
    return None


def jobs(state):
    found = [job for path in (state / "jobs").glob("*") if (job := load_job(path))]
    return sorted(found, key=lambda job: job.manifest.get("started", ""), reverse=True)


class Tail:
    """Incremental byte reader with bounded memory, including partial long lines."""

    def __init__(self):
        self.offset = 0
        self.pending = b""
        self.skipping = False

    def read(self, path, limit=MAX_OUTPUT, *, finished=False):
        try:
            with path.open("rb") as stream:
                size = os.fstat(stream.fileno()).st_size
                if size < self.offset:
                    self.offset, self.pending, self.skipping = 0, b"", False
                stream.seek(self.offset)
                data = stream.read(limit)
                self.offset = stream.tell()
        except OSError:
            return []
        if not data:
            if finished and self.pending and not self.skipping:
                line = self.pending.decode("utf-8", errors="replace").rstrip("\r")
                self.pending = b""
                return [line]
            return []
        chunks = (self.pending + data).split(b"\n")
        self.pending = chunks.pop()
        if self.skipping and chunks:
            chunks.pop(0)
            self.skipping = False
        if len(self.pending) >= limit:
            self.pending = b""
            self.skipping = True
        return [line.decode("utf-8", errors="replace").rstrip("\r") for line in chunks]


def tail_text(path, limit=MAX_OUTPUT):
    if not path.is_file():
        raise ValueError("Select a regular log or report file")
    with path.open("rb") as stream:
        size = os.fstat(stream.fileno()).st_size
        stream.seek(max(0, size - limit))
        data = stream.read(limit)
    return ("[Showing final bytes of a large file]\n" if size > limit else "") + data.decode("utf-8", errors="replace")


class Progress:

    def __init__(self):
        self.phase = ""
        self.step = ""
        self.outcomes = {}
        self.media = ""
        self.failure = ""
        self.screen = []
        self.src = ""
        self.run_directory = ""
        self.iteration = ""

    def feed(self, line):
        line = STAMP.sub("", line)
        if re.fullmatch(r"===== run \d+ of \d+ =====", line):
            self.__init__()
            self.iteration = line.strip("= ")
        if line.startswith("solstice-qa: the run's directory is "):
            self.run_directory = line.removeprefix("solstice-qa: the run's directory is ")
        phase = re.fullmatch(r"== phase (\d+) (.*?) ==", line)
        if phase:
            self.phase = " · ".join(phase.groups())
            self.step = ""
        record = re.fullmatch(r"phase (\d+): (.*)", line)
        if record:
            number, message = record.groups()
            if re.match(r"step \d+ .* reached at ", message):
                self.step = message
            if re.match(r"(?:PASS|FAIL|REFUSED)(?: in | after |:)", message):
                self.outcomes[number] = message
                if not message.startswith("PASS"):
                    self.failure = f"Phase {number} · {message}"
                    self.screen = []
            if message.lstrip().startswith(("media ", "the disc in the drive:")):
                self.media = message.strip()
            src = re.search(r'\b(?:SRC |src ")([0-9A-Fa-f]{8})(?:\b|")', message)
            if src and ("reached at " in message or message.startswith(("FAIL", "REFUSED"))):
                self.src = src[1].upper()
            line = message
        if line.startswith("  |") and self.failure and len(self.screen) < 32:
            self.screen.append(line[3:])


def event_src(line):
    try:
        event = json.loads(line)
        if isinstance(event, dict) and str(event.get("kind", "")).startswith("SRC"):
            return next((word.upper() for word in str(event.get("text", "")).split()
                         if re.fullmatch(r"[0-9A-Fa-f]{8}", word)), "")
    except ValueError:
        pass
    return ""


@dataclass(frozen=True)
class Result:
    path: Path
    summary: dict
    job: Job | None

    @property
    def outcome(self):
        verdict = str(self.summary.get("verdict", "")).lower()
        if any(p.get("failure_kind") == "INTERRUPTED" for p in self.phases):
            return "cancelled"
        if verdict in ("pass", "fail"):
            return {"pass": "passed", "fail": "failed"}[verdict]
        if self.job:
            if self.job.active:
                return "running"
            if self.job.state == "cancelled":
                return "cancelled"
        return "unknown"

    @property
    def phases(self):
        phases = self.summary.get("phases")
        return [p for p in phases if isinstance(p, dict)] if isinstance(phases, list) else []

    @property
    def retained(self):
        candidates = [self.path / "machine", *(self.path / "kept").glob("*")]
        return [p for p in candidates if not p.is_symlink() and p.resolve().is_relative_to(self.path)
                and (p / "chassis.toml").is_file()]

    def provenance(self, source=None):
        manifest = self.job.manifest if self.job else {}
        return {
            "pack": manifest.get("pack") or self.summary.get("pack") or "Unknown",
            "run_id": self.path.name, "job_id": manifest.get("id"),
            "build": manifest.get("build"), "emulator": manifest.get("emulator"),
            "build_version": self.summary.get("solstice") or manifest.get("build_version"),
            "started": self.summary.get("started") or manifest.get("started"),
            "outcome": self.outcome, "release": self.summary.get("release") or manifest.get("release"),
            "retained": str(source.relative_to(self.path)) if source else None,
        }

    def artifacts(self):
        found = []
        sources = [self.path, *sorted(self.path.glob("phase-*"))]
        for root in sources:
            if root.is_symlink() or not root.is_dir():
                continue
            displays = sorted(root.glob("display-*.txt"))
            for path in [*(root / name for name in ARTIFACTS), *displays]:
                if path.is_file() and path.resolve().is_relative_to(self.path):
                    found.append(path)
        if self.job and (self.job.path / "runner.log").is_file():
            found.append(self.job.path / "runner.log")
        return found


def results(jobs_, external=()):
    matches = {}
    for job in jobs_:
        root = Path(job.manifest["results"])
        for path in run_dirs(root, include_incomplete=True):
            matches[path] = Result(path, read_json(path / "summary.json"), job)
    for root in external:
        for path in run_dirs(Path(root).expanduser(), include_self=True):
            if path not in matches:
                matches[path] = Result(path, read_json(path / "summary.json"), None)
    return sorted(matches.values(), key=lambda r: (r.provenance()["started"] or "", str(r.path)), reverse=True)


def run_dirs(root, include_incomplete=False, include_self=False):
    candidates = [root] if include_self else []
    try:
        candidates.extend(path for path in root.iterdir() if path.name != "cache")
    except OSError:
        pass
    return [path.resolve() for path in candidates if not path.is_symlink() and path.is_dir()
            and ((path / "summary.json").is_file() or (path / "report.html").is_file()
                 or (include_incomplete and not path.name.startswith(".")))]


if __name__ == "__main__" and len(sys.argv) == 4 and sys.argv[1] == "supervise":
    # Keep the inherited flock description open until the runner is reaped.
    with os.fdopen(int(sys.argv[3]), "rb") as lock:
        supervise(Path(sys.argv[2]), lock.fileno())
