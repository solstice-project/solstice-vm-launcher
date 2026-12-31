#!/usr/bin/env python3
"""Install a user launcher on Linux or macOS using this checkout's virtual environment."""
import os
from pathlib import Path
import shutil
import shlex
import tempfile
import subprocess
import sys

APP_ID = "solstice-vm-manager"
COMMAND_MARKER = "# Managed by the Solstice VM Manager desktop installer"
PATH_MARKER = "# Solstice VM Manager: user commands"
PATH_EXPORT = 'export PATH="$PATH:$HOME/.local/bin"'


def desktop_quote(value):
    # Exec arguments use desktop-entry escaping, not shell escaping.
    value = str(value)
    if any(c in value for c in "\r\n\0"):
        raise ValueError("Launcher paths cannot contain line breaks or NUL")
    value = value.replace("%", "%%")
    value = "".join("\\" + c if c in '\\\"$' + chr(96) else c for c in value)
    return '"' + value.replace("\\", "\\\\") + '"'


def ensure_environment(root):
    """Bootstrap only the checkout-local environment; never install system packages."""
    if sys.version_info < (3, 11):
        raise SystemExit("Python 3.11 or newer is required.")
    env = root / ".venv"
    python = env / "bin/python"
    requirements = root / "requirements-gui.txt"
    if not requirements.is_file():
        raise SystemExit(f"Missing requirements file: {requirements}")
    if env.is_symlink():
        raise SystemExit("Refusing a symlinked .venv; use a local virtual environment.")
    if not python.is_file():
        if env.exists() and (not env.is_dir() or any(env.iterdir()) and not (env / "pyvenv.cfg").is_file()):
            raise SystemExit(f"Not a recognized virtual environment: {env}. Inspect it before retrying.")
        print(f"Creating virtual environment: {env}", flush=True)
        try:
            subprocess.run([sys.executable, "-m", "venv", str(env)], check=True)
        except (OSError, subprocess.CalledProcessError) as exc:
            hint = ("On macOS, install Python 3.11+ with venv support from python.org."
                    if sys.platform == "darwin" else
                    "On Ubuntu, install Python venv support with: sudo apt install python3-venv")
            raise SystemExit(f"Could not create .venv. {hint}\nThen run this installer again.") from exc
    else:
        print(f"Using existing virtual environment: {env}", flush=True)

    # The venv executable may be a symlink to system Python; invoke it via
    # its original path and verify its prefix before making any pip changes.
    probe = subprocess.run(
        [str(python), "-c", "import sys; print(sys.prefix)"],
        capture_output=True, text=True)
    if probe.returncode or Path(probe.stdout.strip()).resolve() != env.resolve():
        raise SystemExit(f"Invalid virtual environment: {env}. No packages installed.")
    pip = [str(python), "-m", "pip"]
    if subprocess.run(pip + ["--version"], capture_output=True).returncode:
        try:
            subprocess.run([str(python), "-m", "ensurepip", "--upgrade"], check=True)
        except (OSError, subprocess.CalledProcessError) as exc:
            hint = ("Install a supported Python with ensurepip from python.org and retry."
                    if sys.platform == "darwin" else "On Ubuntu, install python3-venv and retry.")
            raise SystemExit(f"Could not install pip in .venv. {hint}") from exc
    print("Checking GUI requirements (existing compatible packages are retained)…", flush=True)
    try:
        subprocess.run(pip + ["--disable-pip-version-check", "install", "--no-input",
                              "-r", str(requirements)], check=True)
    except (OSError, subprocess.CalledProcessError) as exc:
        raise SystemExit("GUI dependency installation failed. Check the pip output and network access, then retry.") from exc
    imports = "import PySide6.QtWidgets; from pyte import Screen, ByteStream"
    if sys.platform == "darwin":
        imports += "; import Foundation, AppKit"
    check = subprocess.run([str(python), "-c", imports],
                           capture_output=True, text=True)
    if check.returncode:
        raise SystemExit("GUI dependencies could not be imported:\n" + check.stderr)
    return python


def install_command(root, python, directory):
    """Register a per-user command, without changing PATH or replacing unrelated files."""
    directory.mkdir(parents=True, exist_ok=True)
    command = directory / APP_ID
    if command.is_symlink() or command.exists():
        try:
            owned = False
            if not command.is_symlink() and command.is_file():
                with command.open(encoding="utf-8") as stream:
                    owned = stream.readline(256) == "#!/bin/sh\n" and stream.readline(256).rstrip("\n") == COMMAND_MARKER
        except (OSError, UnicodeError):
            owned = False
        if not owned:
            print(f"Keeping existing command {command}; use the checkout directly with .venv/bin/python launch.py.", file=sys.stderr)
            return None
    contents = "#!/bin/sh\n" + COMMAND_MARKER + "\nexec " + shlex.join([str(python), str(root / "launch.py")]) + ' "$@"\n'
    fd, temporary = tempfile.mkstemp(prefix="." + APP_ID + "-", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(contents)
        os.chmod(temporary, 0o755)
        os.replace(temporary, command)
    finally:
        Path(temporary).unlink(missing_ok=True)
    return command


def offer_macos_path(command):
    """Offer a narrow, idempotent zsh PATH change, never edit shell files silently."""
    print(f"Installed {command}")
    found = shutil.which(APP_ID)
    if found:
        if Path(found).resolve() == command.resolve():
            print(f"Run {APP_ID} from any directory.")
        else:
            print(f"Another {APP_ID} is already on PATH at {found}; use {command} explicitly.")
        return
    if Path(os.environ.get("SHELL", "")).name == "zsh":
        rc = Path(os.environ.get("ZDOTDIR") or Path.home()) / ".zshrc"
        try:
            if rc.is_symlink() or (rc.exists() and not rc.is_file()):
                print(f"Keeping existing shell configuration {rc} unchanged.")
            else:
                existing = rc.read_text(encoding="utf-8") if rc.exists() else ""
                if PATH_EXPORT in existing.splitlines():
                    print(f"PATH is already configured in {rc}; open a new terminal.")
                elif sys.stdin.isatty():
                    try:
                        answer = input(f"Add ~/.local/bin to PATH in {rc} for future zsh sessions? [y/N] ")
                    except EOFError:
                        answer = ""
                    if answer.strip().lower() in ("y", "yes"):
                        with rc.open("a", encoding="utf-8") as stream:
                            stream.write(("" if not existing or existing.endswith("\n") else "\n")
                                         + "\n" + PATH_MARKER + "\n" + PATH_EXPORT + "\n")
                        print(f"Updated {rc}. Open a new terminal to use the command.")
        except (OSError, UnicodeError) as exc:
            print(f"Could not update {rc}: {exc}", file=sys.stderr)
    print(f"For this terminal, run: {PATH_EXPORT}")
    print(f"Then run {APP_ID}, or use {command} directly.")


def install_bundle(root, python, applications):
    import ctypes
    import plistlib
    name = "Solstice VM Manager"
    target = applications / (name + ".app")
    applications.mkdir(parents=True, exist_ok=True)
    identifier = "org.solstice-project.vm-manager"
    replacing = target.exists()
    if target.is_symlink() or (replacing and not (target / "Contents/.solstice-managed").is_file()):
        print(f"Keeping unrelated application at {target}", file=sys.stderr)
        return None
    with tempfile.TemporaryDirectory(dir=applications, prefix=".solstice-") as temporary:
        staged = Path(temporary) / target.name
        contents = staged / "Contents"
        binary = contents / "MacOS" / APP_ID
        binary.parent.mkdir(parents=True)
        resources = contents / "Resources"
        resources.mkdir()
        shutil.copyfile(root / "solstice-manager.icns", resources / "Solstice.icns")
        (contents / ".solstice-managed").touch()
        (contents / "Info.plist").write_bytes(plistlib.dumps(dict(
            CFBundleIdentifier=identifier, CFBundleName=name, CFBundleDisplayName=name,
            CFBundlePackageType="APPL", CFBundleExecutable=APP_ID,
            CFBundleIconFile="Solstice.icns", CFBundleVersion="1",
            NSHighResolutionCapable=True)))
        command = shlex.join([str(python), str(root / "launch.py")])
        binary.write_text("#!/bin/sh\nexport PATH=\"$HOME/.cargo/bin:/usr/local/bin:$PATH\"\n"
                          + 'exec ' + command + ' "$@"\n')
        binary.chmod(0o755)
        # Publish the complete bundle atomically. Never merge directories.
        libc = ctypes.CDLL(None, use_errno=True)
        if libc.renamex_np(os.fsencode(staged), os.fsencode(target), 2 if replacing else 4):
            code = ctypes.get_errno()
            raise OSError(code, os.strerror(code), str(target))
    return target


def install():
    macos = sys.platform == "darwin"
    if not macos and not sys.platform.startswith("linux"):
        raise SystemExit("This installer supports Linux and macOS.")
    root = Path(__file__).resolve().parent
    gui = root / "solstice_gui.py"
    if not gui.is_file() or not (root / "launch.py").is_file() or (not macos and not (root / "solstice-manager.svg").is_file()):
        raise SystemExit("Incomplete checkout: missing launch script, GUI or icon.")
    env_python = ensure_environment(root)
    # The macOS command uses the verified environment directly, even when
    # python3 on PATH changes. Do not resolve away the venv executable path.
    python = env_python if macos else Path(sys.executable).resolve()
    command = install_command(root, python, Path.home() / ".local/bin")
    if macos:
        if command:
            offer_macos_path(command)
        if (root / "solstice-manager.icns").is_file():
            bundle = install_bundle(root, python, Path.home() / "Applications")
            if bundle:
                print(f"Open {bundle} in Finder or Spotlight. Drag it to the Dock for quick access.")
        else:
            print("Application icon missing. Only command-line setup is available.", file=sys.stderr)
        return
    data = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share")
    apps = data / "applications"
    icons = data / "icons/hicolor/scalable/apps"
    apps.mkdir(parents=True, exist_ok=True)
    icons.mkdir(parents=True, exist_ok=True)
    icon = icons / (APP_ID + ".svg")
    shutil.copyfile(root / "solstice-manager.svg", icon)
    launcher = apps / (APP_ID + ".desktop")
    contents = (
        "[Desktop Entry]\n"
        "Type=Application\n"
        "Name=Solstice VM Manager\n"
        "Comment=Manage AS/400 virtual machines and Solstice media\n"
        f"Exec={desktop_quote(python)} {desktop_quote(root / 'launch.py')}\n"
        f"Icon={str(icon.resolve()).replace(chr(92), chr(92) * 2)}\n"
        f"StartupWMClass={APP_ID}\n"
        "Terminal=false\n"
        "Categories=System;Emulator;\n"
        "StartupNotify=true\n"
        "Keywords=AS400;OS400;Solstice;Virtual Machine;\n"
    )
    launcher.write_text(contents, encoding="utf-8")
    launcher.chmod(0o755)
    updater = shutil.which("update-desktop-database")
    if updater:
        subprocess.run([updater, str(apps)], check=False)
    print(f"Installed {launcher}")
    print(f"Installed {icon}")
    if command:
        print(f"Installed {command}")
        print("Run solstice-vm-manager (or ~/.local/bin/solstice-vm-manager if not on PATH).")
    print("Search for Solstice VM Manager in Ubuntu's application menu.")
    print("To pin it, launch it and use the dock's Add to Favorites option if available.")


if __name__ == "__main__":
    install()
