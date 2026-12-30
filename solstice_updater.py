"""Local, transactional upstream Solstice builds (Linux and macOS).

Git credentials are supplied by the user's existing Git configuration.
No developer checkout, guest storage, or running process is modified.
"""
from contextlib import contextmanager
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time
from uuid import uuid4

import solstice_builds as build_info
import solstice_prerequisites as prerequisites

UPSTREAM = build_info.UPSTREAM
SHA = re.compile(r"[0-9a-f]{40}")
REVISION = re.compile(r"[0-9a-f]{40}-[0-9a-f]{12}")


def supported():
    return sys.platform.startswith("linux") or sys.platform == "darwin"


def root_for(settings_path):
    # Isolate alternate --config installations as well as test configurations.
    path = Path(settings_path).expanduser().resolve()
    return path.parent / (path.stem + "-managed-solstice")


def state(root):
    try:
        data = json.loads((root / "active.json").read_text())
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def executable(root, revision):
    if not isinstance(revision, str) or not REVISION.fullmatch(revision):
        return None
    path = root / "revisions" / revision / "crates" / "target" / "release" / "solstice"
    return path if path.is_file() and os.access(path, os.X_OK) else None


def active_executable(settings_path):
    root = root_for(settings_path)
    return executable(root, state(root).get("current"))


def _publish(root, data):
    temporary = root / (".active-" + uuid4().hex)
    try:
        with temporary.open("x", encoding="utf-8") as out:
            json.dump(data, out, indent=2)
            out.flush()
            os.fsync(out.fileno())
        os.replace(temporary, root / "active.json")
    finally:
        temporary.unlink(missing_ok=True)


@contextmanager
def _lock(root):
    if not supported():
        raise RuntimeError("Managed builds are supported on Linux and macOS; use an existing executable on this host.")
    import fcntl
    root.mkdir(parents=True, exist_ok=True)
    with (root / "update.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise RuntimeError("Another Solstice update is already running.") from exc
        yield


def _command(args, log, *, cwd=None, env=None, timeout=120, capture=False):
    # Never launch interactive authentication from the GUI.
    environ = dict(os.environ, GIT_TERMINAL_PROMPT="0", GCM_INTERACTIVE="Never")
    # Ignore environment overrides that could redirect git to a developer checkout.
    for name in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR",
                 "GIT_OBJECT_DIRECTORY", "GIT_ALTERNATE_OBJECT_DIRECTORIES"):
        environ.pop(name, None)
    # Desktop launchers may not inherit the shell PATH set by rustup.
    rustup_bin = Path.home() / ".cargo" / "bin"
    if not shutil.which("cargo", path=environ.get("PATH")) and (rustup_bin / "cargo").is_file():
        environ["PATH"] = str(rustup_bin) + os.pathsep + environ.get("PATH", "")
    if args[0] == "cargo":
        rust_env, detail = prerequisites.rust_environment()
        if rust_env is None:
            raise RuntimeError("No working Rust/Cargo toolchain. " + detail)
        environ["PATH"] = rust_env["PATH"]
    environ.update(env or {})
    log.write("$ " + " ".join(map(str, args)) + "\n")
    log.flush()
    if capture:
        result = subprocess.run(args, cwd=cwd, env=environ, stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=log, text=True,
                                errors="replace", timeout=timeout)
        log.write(result.stdout)
        log.flush()
    else:
        result = subprocess.run(args, cwd=cwd, env=environ, stdin=subprocess.DEVNULL,
                                stdout=log, stderr=subprocess.STDOUT, timeout=timeout)
    if result.returncode:
        raise RuntimeError(f"{args[0]} exited with status {result.returncode}")
    return result.stdout.strip() if capture else ""


def _valid(path, sha):
    if not path:
        return False
    data = build_info.inspect(str(path))
    commit = data.get("commit", "")
    return (isinstance(commit, str) and bool(re.fullmatch(r"[0-9a-f]{7,40}", commit))
            and sha.startswith(commit) and data.get("dirty") is False
            and data.get("profile") == "release" and bool(data.get("qa_runner")))


def _validate_qa(candidate, log):
    # The native CLI intentionally returns usage-error status 2 for --help.
    # Require recognizable capabilities, not merely an allowed exit status.
    from solstice_qa import capture
    runner = candidate.with_name("solstice-qa")
    log.write(f"$ {runner} --help\n")
    code, usage = capture([str(runner), "--help"], timeout=10)
    log.write(f"{usage}\nQA help exit status: {code}\n")
    if (code not in (0, 2)
            or not re.search(r"\bsolstice-qa\s+run\b", usage)
            or not re.search(r"\bsolstice-qa\s+check\b", usage)
            or not {"solstice", "results"} <= set(re.findall(r"--([a-z][a-z-]*)\b", usage))):
        raise RuntimeError("QA runner did not advertise the expected run/check interface")


def _reusable(root, tip, current, log):
    """Recover a complete copied pair, never execute from the shared Cargo cache."""
    for checkout in sorted((root / "revisions").glob(tip + "-*"), reverse=True):
        revision = checkout.name
        if revision == current or not REVISION.fullmatch(revision) or checkout.is_symlink():
            continue
        candidate = executable(root, revision)
        if not candidate or candidate.is_symlink() or candidate.with_name("solstice-qa").is_symlink():
            continue
        try:
            if not _valid(candidate, tip):
                continue
            if not (checkout / ".git").is_file():
                continue
            head = _command(["git", "-C", str(checkout), "rev-parse", "HEAD"],
                            log, capture=True)
            if head != tip:
                continue
            _validate_qa(candidate, log)
        except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as exc:
            log.write(f"Cannot reuse {revision}: {exc}\n")
            continue
        log.write(f"Reusing validated compiled revision {revision}\n")
        return revision
    return None


def update(settings_path, progress=lambda message: None, *, force=False, log_opened=None):
    """Build the exact fetched main revision; publish only after validation.

    A failed attempt cannot replace the active executable. Historical revision
    directories remain immutable with respect to the updater (including when a
    guest is running). No automatic deletion of registered/historical paths.
    """
    started = time.monotonic()
    root = root_for(settings_path)
    with _lock(root):
        logs = root / "logs"
        logs.mkdir(exist_ok=True)
        log_path = logs / ("update-" + datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
                           + "-" + uuid4().hex[:8] + ".log")
        with log_path.open("x", encoding="utf-8", buffering=1) as log:
            if log_opened is not None:
                log_opened(log_path)
            def completed(message):
                log.write(f"{message} (elapsed {time.monotonic() - started:.1f}s)\n")
                return message
            try:
                progress("Checking upstream main…")
                remote = _command(["git", "ls-remote", "--exit-code", UPSTREAM,
                                   "refs/heads/main"], log, capture=True, timeout=30)
                tip = remote.split()[0] if remote else ""
                if not SHA.fullmatch(tip):
                    raise RuntimeError("GitHub returned no valid main commit")
                old = state(root)
                current = old.get("current")
                active = executable(root, current)
                if _valid(active, tip):
                    return completed(f"Up to date — {tip[:12]}")
                if not force and old.get("hold") == tip and active and _valid(active, current.split("-")[0]):
                    return completed(f"Rollback active — {current[:12]}; check manually to update")
                progress("Fetching upstream source…")
                source = root / "repository"
                if not source.exists():
                    staging = root / ("clone-" + uuid4().hex)
                    try:
                        _command(["git", "clone", "--no-checkout", "--no-tags", UPSTREAM, str(staging)],
                                 log, timeout=900)
                        os.replace(staging, source)
                    finally:
                        if staging.exists():
                            shutil.rmtree(staging)
                if not (source / ".git").is_dir():
                    raise RuntimeError("Managed repository is not a Git checkout")
                # Fetch the trusted upstream URL explicitly, independent of remote aliases.
                _command(["git", "-C", str(source), "fetch", "--no-tags", UPSTREAM,
                          "+refs/heads/main:refs/remotes/origin/main"], log, timeout=900)
                tip = _command(["git", "-C", str(source), "rev-parse",
                                "refs/remotes/origin/main"], log, capture=True)
                if not SHA.fullmatch(tip):
                    raise RuntimeError("Invalid fetched commit")
                if _valid(active, tip):
                    return completed(f"Up to date — {tip[:12]}")
                progress("Checking for an existing compiled revision…")
                reusable = _reusable(root, tip, current, log)
                if reusable:
                    _publish(root, {"current": reusable, "previous": current if active else None,
                                    "upstream": tip, "hold": None})
                    return completed(f"Updated — {tip[:12]} (reused existing build)")
                revision = tip + "-" + uuid4().hex[:12]
                checkout = root / "revisions" / revision
                checkout.parent.mkdir(exist_ok=True)
                _command(["git", "-C", str(source), "worktree", "add", "--detach",
                          str(checkout), tip], log, timeout=300)
                workspace = checkout / "crates"
                if not (workspace / "Cargo.toml").is_file():
                    raise RuntimeError("Upstream crates/Cargo.toml not found")
                cache = root / "cargo-target"
                progress("Building Solstice and QA runner…")
                # Use a common Cargo cache, but never execute binaries from it.
                _command(["cargo", "build", "--release", "--locked", "-p", "solstice",
                          "-p", "solstice-qa"], log, cwd=workspace,
                         env={"CARGO_TARGET_DIR": str(cache)}, timeout=7200)
                binaries = ["solstice", "solstice-qa"]
                if (workspace / "solstice-as400-panel" / "Cargo.toml").is_file():
                    progress("Building optional AS/400 hardware panel…")
                    try:
                        _command(["cargo", "build", "--release", "--locked", "-p", "solstice-as400-panel"],
                                 log, cwd=workspace, env={"CARGO_TARGET_DIR": str(cache)}, timeout=7200)
                        candidate_panel = cache / "release" / "solstice-as400-panel"
                        if not candidate_panel.is_file() or not os.access(candidate_panel, os.X_OK):
                            raise RuntimeError("Build did not produce the AS/400 hardware panel")
                        binaries.append("solstice-as400-panel")
                    except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
                        log.write(f"Optional AS/400 hardware panel unavailable: {exc}\n")
                destination = workspace / "target" / "release"
                destination.parent.mkdir(parents=True, exist_ok=True)
                staging = destination.parent / (".release-" + uuid4().hex)
                staging.mkdir()
                try:
                    for name in binaries:
                        shutil.copy2(cache / "release" / name, staging / name)
                    os.replace(staging, destination)
                finally:
                    if staging.exists():
                        shutil.rmtree(staging)
                progress("Validating the new build…")
                build_info.refresh()
                candidate = executable(root, revision)
                if not _valid(candidate, tip):
                    raise RuntimeError("New emulator does not report the expected clean release commit or QA runner")
                _validate_qa(candidate, log)
                _publish(root, {"current": revision,
                                "previous": current if active else None,
                                "upstream": tip, "hold": None})
                return completed(f"Updated — {tip[:12]}")
            except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as exc:
                log.write(f"Update failed: {exc} (elapsed {time.monotonic() - started:.1f}s)\n")
                raise RuntimeError(f"{exc}. Existing build retained. Log: {log_path}") from exc


def latest_log(settings_path):
    logs = root_for(settings_path) / "logs"
    try:
        return max(logs.glob("update-*.log"), key=lambda p: p.stat().st_mtime_ns, default=None)
    except OSError:
        return None


def log_tail(path, limit=128 * 1024):
    """Read only a bounded recent portion; the complete log remains on disk."""
    with Path(path).open("rb") as stream:
        size = stream.seek(0, os.SEEK_END)
        stream.seek(max(0, size - limit))
        data = stream.read(limit)
    prefix = "[Earlier output omitted; open the full log for all details.]\n" if size > limit else ""
    return prefix + data.decode("utf-8", errors="replace").replace("\r\n", "\n").replace("\r", "\n")


def rollback(settings_path):
    root = root_for(settings_path)
    with _lock(root):
        old = state(root)
        previous = old.get("previous")
        if not previous or not _valid(executable(root, previous), previous.split("-")[0]):
            raise RuntimeError("No validated previous managed build available")
        _publish(root, {"current": previous, "previous": old.get("current"),
                        "upstream": old.get("upstream"), "hold": old.get("upstream")})
        return f"Rolled back — {previous[:12]}"
