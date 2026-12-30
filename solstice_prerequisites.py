"""Read-only build prerequisite checks and explicitly authorized Ubuntu/Debian repair."""
from dataclasses import dataclass
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import tempfile
import sys

# Upstream's workspace declares Rust 1.71 as its minimum; current stable is recommended.
MIN_RUST = (1, 71)
ALLOWED_PACKAGES = ("git", "build-essential", "rustc", "cargo")
APT = Path("/usr/bin/apt-get")
PKEXEC = Path("/usr/bin/pkexec")


@dataclass(frozen=True)
class Report:
    missing: tuple[str, ...]
    details: tuple[str, ...]
    apt_supported: bool
    can_install: bool

    @property
    def ready(self):
        return not self.missing

    @property
    def command(self):
        if not self.apt_supported or not self.missing:
            return ""
        return "sudo apt-get update && sudo apt-get install --no-install-recommends " + shlex.join(self.missing)


def _run(args, env=None, *, input=None, cwd=None):
    try:
        result = subprocess.run(args, input=input, stdin=subprocess.DEVNULL if input is None else None,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                                errors="replace", timeout=12, env=env, cwd=cwd)
        return result.returncode == 0, result.stdout.strip()
    except (OSError, subprocess.SubprocessError) as exc:
        return False, str(exc)


def _version(program, output):
    match = re.search(r"^" + re.escape(program) + r" (\d+)\.(\d+)", output)
    return tuple(map(int, match.groups())) if match else (0, 0)


def rust_environment():
    """Find a working matching Rust/Cargo pair, including distro fallback for broken rustup."""
    original = dict(os.environ)
    path = original.get("PATH", os.defpath)
    rustup = str(Path(original.get("CARGO_HOME") or Path.home() / ".cargo") / "bin")
    # Prefer configured PATH, then the user's Cargo bin, then distro tools ahead of stale shims.
    choices = dict.fromkeys((path, rustup + os.pathsep + path, "/usr/bin" + os.pathsep + path))
    failures = []
    with tempfile.TemporaryDirectory(prefix="solstice-rust-check-") as directory:
        for candidate in choices:
            env = dict(original, PATH=candidate, RUSTUP_AUTO_INSTALL="0")
            rust = shutil.which("rustc", path=candidate)
            cargo = shutil.which("cargo", path=candidate)
            if not rust or not cargo:
                failures.append("Rust or Cargo was not found on PATH.")
                continue
            rust_ok, rust_text = _run([rust, "--version"], env, cwd=directory)
            cargo_ok, cargo_text = _run([cargo, "--version"], env, cwd=directory)
            if (rust_ok and cargo_ok and _version("rustc", rust_text) >= MIN_RUST
                    and _version("cargo", cargo_text) >= MIN_RUST):
                return env, f"{rust_text.splitlines()[0]}; {cargo_text.splitlines()[0]}"
            failures.append(f"Rust: {rust_text}; Cargo: {cargo_text}")
    return None, "; ".join(dict.fromkeys(failures)) or "No working Rust and Cargo pair."


def _apt_supported():
    try:
        info = {}
        for line in Path("/etc/os-release").read_text().splitlines():
            if "=" in line:
                key, value = line.split("=", 1)
                info[key] = value.strip('"')
        return APT.is_file() and bool({"ubuntu", "debian"} & set(
            (info.get("ID", "") + " " + info.get("ID_LIKE", "")).split()))
    except OSError:
        return False


def check():
    missing = []
    details = []
    if sys.platform == "darwin":
        selected, _ = _run(["xcode-select", "-p"])
        found, sdk = _run(["xcrun", "--show-sdk-path"]) if selected else (False, "")
        try:
            header = (Path(sdk) / "System/Library/Frameworks/vmnet.framework/Headers/vmnet.h").read_text() if found else ""
        except OSError:
            header = ""
        if not all(key in header for key in ("vmnet_network_identifier_key",
                                             "vmnet_host_ip_address_key", "vmnet_host_subnet_mask_key")):
            missing.append("Apple SDK")
            details.append("Install current Command Line Tools with xcode-select --install or update via Software Update. Check xcode-select -p and xcrun --show-sdk-path.")
        else:
            details.append("Apple SDK: " + sdk)
        details.append("For Git and clang install Apple Command Line Tools. For Rust and Cargo use https://rustup.rs and rustup default stable.")
    git, version = _run(["git", "--version"])
    if not git:
        missing.append("git")
    details.append("Git: " + (version if git else "not usable — " + version))
    # A working compile/link verifies headers and linker as well as the compiler command.
    with tempfile.TemporaryDirectory(prefix="solstice-cc-check-") as directory:
        cc, message = _run(["cc", "-x", "c", "-", "-o", str(Path(directory) / "check")],
                           input="#include <stdlib.h>\nint main(void) { return EXIT_SUCCESS; }\n")
    if not cc:
        missing.append("build-essential")
    details.append("C compiler and linker: " + ("ready" if cc else "not usable — " + message))
    env, rust = rust_environment()
    if env is None:
        missing.extend(("rustc", "cargo"))
    details.append("Rust and Cargo: " + rust)
    apt = _apt_supported()
    return Report(tuple(missing), tuple(details), apt, apt and PKEXEC.is_file())


def install(packages, log_path):
    """Install only the fixed distro prerequisites, after an explicit UI decision.

    No other command or package is elevated. Polkit handles authentication.
    """
    if not packages or any(package not in ALLOWED_PACKAGES for package in packages):
        raise ValueError("Invalid build prerequisite package list")
    if not _apt_supported() or not PKEXEC.is_file():
        raise RuntimeError("Automatic installation is unavailable; use the displayed terminal command.")
    path = Path(log_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8", buffering=1) as log:
        for args in ([str(PKEXEC), str(APT), "update"],
                     [str(PKEXEC), str(APT), "install", "--yes", "--no-install-recommends", *packages]):
            log.write("$ " + shlex.join(args) + "\n")
            result = subprocess.run(args, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT)
            if result.returncode:
                raise RuntimeError(f"Package installation stopped (exit {result.returncode}). See {path}")
    return check()
