#!/usr/bin/env python3
"""User-facing launcher. No dependency downloads during ordinary startup."""
import os
from pathlib import Path
import shlex
import subprocess
import sys


def main(argv=None, root=None):
    args = list(sys.argv[1:] if argv is None else argv)
    root = Path(root or Path(__file__).resolve().parent).resolve()
    repair = shlex.join([sys.executable, str(root / "install-desktop.py")])

    if args and args[0] in ("-h", "--help"):
        print("""Solstice VM Manager
Usage: solstice-vm-manager [--setup] [--config PATH]
       solstice-vm-manager --text [text launcher options]
       solstice-vm-manager --repair
From the checkout, use python3 launch.py with the same options.
Use --text --help for the text launcher options.
""")
        return 0
    if sys.version_info < (3, 11):
        print("Solstice VM Manager requires Python 3.11 or newer.", file=sys.stderr)
        return 1

    if args[:1] == ["--text"]:
        command = [sys.executable, str(root / "solstice_launcher.py"), *args[1:]]
    elif args[:1] == ["--repair"]:
        if len(args) != 1:
            print("--repair does not accept additional arguments.", file=sys.stderr)
            return 2
        # Explicit repair only: the existing installer reuses the environment.
        command = [sys.executable, str(root / "install-desktop.py")]
    else:
        env = root / ".venv"
        python = env / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
        if env.is_symlink() or not python.is_file():
            print(f"GUI setup is missing or invalid. Run: {repair}", file=sys.stderr)
            return 1
        # Verify the interpreter really belongs to the managed environment.
        # Import the declared GUI dependencies locally; never invoke pip, Git or a network check here.
        try:
            probe = subprocess.run(
                [str(python), "-c", "import sys; print(sys.prefix); import PySide6.QtWidgets; from pyte import Screen, ByteStream"],
                capture_output=True, text=True, timeout=30,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            print(f"GUI startup check failed: {exc}\nRun: {repair}", file=sys.stderr)
            return 1
        if probe.returncode or Path(probe.stdout.strip()).resolve() != env.resolve():
            print("GUI requirements are missing or the local Python environment is invalid.", file=sys.stderr)
            if probe.stderr:
                print(probe.stderr.strip(), file=sys.stderr)
            print(f"Run: {repair}", file=sys.stderr)
            return 1
        command = [str(python), str(root / "solstice_gui.py"), *args]
    try:
        os.execv(command[0], command)
    except OSError as exc:
        print(f"Could not launch Solstice VM Manager: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
