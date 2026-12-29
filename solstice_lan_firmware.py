"""Acquire a user-owned 2617 boot ROM using the native, documented init command.

The disposable machine is never booted and is removed on success or failure.
The original tape and target VM are not modified by the launcher.
"""
from pathlib import Path
import subprocess
import tempfile

import solstice_hardware as hw


def extract_rom(executable, tape):
    tape = Path(tape).expanduser().resolve(strict=True)
    if not tape.is_file():
        raise ValueError("Select an existing V3R2 installation tape image")
    with tempfile.TemporaryDirectory(prefix="solstice-2617-") as tmp:
        scratch = Path(tmp) / "extract"
        result = subprocess.run([str(executable), "init", str(scratch), "--model", "A02",
                                 "--ethernet", "sol3", "--lan-code-from", str(tape)],
                                capture_output=True, text=True, timeout=180)
        if result.returncode:
            raise ValueError("Selected build could not extract 2617 ROM: " +
                             (result.stderr or result.stdout).strip())
        target = scratch / "storage" / hw.LAN_FIRMWARE["lan"][0]
        if target.is_symlink() or target.parent.is_symlink():
            raise ValueError("Native extraction did not produce a regular ROM")
        try:
            return hw.read_firmware("lan", target)
        except ValueError as exc:
            raise ValueError(f"Native extraction produced an invalid 2617 ROM: {exc}") from exc
