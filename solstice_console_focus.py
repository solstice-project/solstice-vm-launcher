"""Optional X11/XWayland or GNOME Wayland activation of an existing console.

Do not select a window by partial port, VM-name substring or PID alone.
Never send keyboard events or automatically start another terminal.
"""
from dataclasses import dataclass
import os
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys

import solstice_launcher as core
import solstice_media_manager as media


@dataclass(frozen=True)
class Window:
    xid: str
    pid: int
    title: str
    wm_class: str


def parse_windows(text):
    # wmctrl -l -p -x: ID, desktop, PID, class, hostname, title.
    for line in text.splitlines():
        cols = line.split(None, 5)
        if len(cols) != 6 or not re.fullmatch(r"0x[0-9a-fA-F]+", cols[0]):
            continue
        try:
            pid = int(cols[2])
        except ValueError:
            continue
        if pid > 0:
            yield Window(cols[0], pid, cols[5], cols[3])


def argv_for(pid):
    try:
        proc = Path("/proc") / str(pid)
        if proc.stat().st_uid != os.getuid():
            return []
        return [os.fsdecode(a) for a in (proc / "cmdline").read_bytes().split(b"\0") if a]
    except OSError:
        return []


def matching_windows(windows, command, read_argv=argv_for):
    """Match complete TTerm profile names, not similar names/ports.

    Otherwise require exact configured executable basename and full arguments.
    With a TTerm window titled for a different known session, never fall back
    to the process's startup profile: it may contain multiple session tabs.
    """
    executable = Path(command[0]).name
    profile = command[2] if (executable == "ttermlinux" and len(command) >= 3
                             and command[1] in ("-p", "--profile")) else None
    matches = []
    for window in windows:
        actual = read_argv(window.pid)
        if not actual:
            continue
        actual_exe = Path(actual[0]).name
        if actual_exe != executable:
            continue
        if profile is not None:
            title = window.title.strip()
            if title == profile or title in (profile + " - TTerm for Linux",
                                              "TTerm for Linux - " + profile,
                                              profile + " - TTerm",
                                              "TTerm - " + profile,
                                              "TTerm Linux - " + profile):
                matches.append(window)
            # A generic title does not establish the active TTerm session.
        elif actual[1:] == command[1:]:
            if executable == "em34xx-qt" and len(command) == 2:
                profile_name = Path(command[1]).stem
                if not (window.title.startswith(profile_name + " - ") or
                        window.title.startswith(profile_name + "* - ")):
                    continue
            matches.append(window)
    return matches


WAYLAND_HELP = ("Install and enable Window Calls using GNOME Extension Manager "
                "(Ubuntu: sudo apt install gnome-shell-extension-manager). "
                "https://extensions.gnome.org/extension/4724/window-calls/ "
                "Also ensure dbus-send is installed (Ubuntu: sudo apt install dbus-bin).")

WINDOW_CALLS = ("--session", "--print-reply=literal", "--dest=org.gnome.Shell",
                "/org/gnome/Shell/Extensions/Windows")


def parse_gnome_windows(text):
    rows = json.loads(text)
    if not isinstance(rows, list):
        raise ValueError("Invalid Window Calls list")
    for row in rows:
        if not isinstance(row, dict):
            continue
        wid, pid = row.get("id"), row.get("pid")
        title, wm_class = row.get("title"), row.get("wm_class")
        if (type(wid) is int and 0 < wid <= 0xffffffff
                and type(pid) is int and pid > 0
                and isinstance(title, str) and isinstance(wm_class, str)):
            yield Window(str(wid), pid, title, wm_class)


def list_gnome_windows(tool):
    listing = subprocess.run([tool, *WINDOW_CALLS,
                              "org.gnome.Shell.Extensions.Windows.List"],
                             capture_output=True, text=True, timeout=3, check=True)
    return list(parse_gnome_windows(listing.stdout))


def list_x11_windows(tool):
    listing = subprocess.run([tool, "-lpx"], capture_output=True, text=True,
                             timeout=3, check=True)
    return list(parse_windows(listing.stdout))


def mac_sessions(command):
    executable = Path(command[0]).resolve()
    pids = media._darwin_pids()
    if not pids:
        raise ValueError("Cannot inspect console processes. Check macOS permissions.")
    matches = []
    for pid in pids:
        if media._darwin_process_path(pid) != executable:
            continue
        args = media._darwin_process_argv(pid)
        if not args:
            raise ValueError("Cannot identify an existing em34xx session safely.")
        if args[1:] == [os.fsencode(command[1])]:
            matches.append(pid)
    return matches


def activate_mac(command, matches=None):
    if matches is None:
        matches = mac_sessions(command)
    if len(matches) != 1 or mac_sessions(command) != matches:
        return False, "No unique em34xx process for this profile."
    script = """tell application "System Events"
        set targetProcess to first application process whose unix id is %d
        tell targetProcess
            if (count of windows) is not 1 then error "Ambiguous console"
            set frontmost to true
            perform action "AXRaise" of window 1
        end tell
    end tell""" % matches[0]
    try:
        subprocess.run(["/usr/bin/osascript", "-e", script], check=True,
                       capture_output=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return False, "Check Accessibility and Automation access and keep one console window per process."
    return True, "Raised the matching em34xx console."


def focus(vm, settings):
    if sys.platform == "darwin" and core.terminal_mode(settings) == "em34xx":
        if media.machine_state(vm) != "running":
            return False, "VM is no longer confirmed running."
        cfg = core.read_chassis(vm)
        command = core.em34xx_command(settings["terminal"], core.console_host(cfg),
                                      core.console_port(cfg), vm, core.console_device(cfg), create=False)
        return activate_mac(command)
    if not sys.platform.startswith("linux"):
        return False, "Existing-window activation is unavailable on this desktop."
    if media.machine_state(vm) != "running":
        return False, "VM is no longer confirmed running."
    cfg = core.read_chassis(vm)
    port = core.console_port(cfg)
    if not port:
        return False, "VM has no configured console."
    terminal = settings.get("terminal", {})
    if core.terminal_mode(settings) in core.TN5250_CLIENTS:
        try:
            command = core.tn5250_client_command(terminal, core.console_host(cfg), port,
                                                core.console_device(cfg), create=False)
        except ValueError as exc:
            return False, str(exc)
    elif terminal.get("mode") == "em34xx":
        command = core.em34xx_command(terminal, core.console_host(cfg), port, vm,
                                      core.console_device(cfg), create=False)
    else:
        command = core.terminal_command(terminal.get("command", ""),
                                        core.console_host(cfg), port, vm,
                                        "IBM-" + core.console_device(cfg) if core.console_device(cfg) else "IBM-3179-2")
    wayland = (os.environ.get("XDG_SESSION_TYPE", "").lower() == "wayland"
               or bool(os.environ.get("WAYLAND_DISPLAY")))
    backend = None
    if wayland:
        tool = shutil.which("dbus-send")
        if tool:
            try:
                windows = list_gnome_windows(tool)
                backend = "gnome"
            except (OSError, subprocess.SubprocessError, ValueError):
                pass
    if backend is None:
        tool = shutil.which("wmctrl") if os.environ.get("DISPLAY") else None
        if not tool:
            return False, ("GNOME Wayland activation requires the optional Window Calls "
                           "extension and dbus-send. " + WAYLAND_HELP if wayland else
                           "Existing-window activation needs optional wmctrl (sudo apt install wmctrl).")
        try:
            windows = list_x11_windows(tool)
            backend = "x11"
        except (OSError, subprocess.SubprocessError):
            return False, "Window activation unavailable or refused by the desktop."
    try:
        matches = matching_windows(windows, command)
        if len(matches) != 1:
            if wayland and backend == "x11":
                return False, ("No unique existing XWayland console found. "
                               "For native GNOME Wayland windows, enable the Window Calls extension. " + WAYLAND_HELP)
            return False, "No unique existing console window found. Check the active terminal profile and window title."
        chosen = matches[0]
        # Recheck selected window and guest state immediately before activation.
        windows = (list_gnome_windows(tool) if backend == "gnome"
                   else list_x11_windows(tool))
        again = matching_windows(windows, command)
        if again != [chosen] or media.machine_state(vm) != "running":
            return False, "Console window or VM changed during lookup."
        args = ([tool, *WINDOW_CALLS, "org.gnome.Shell.Extensions.Windows.Activate",
                 "uint32:" + chosen.xid] if backend == "gnome" else
                [tool, "-ia", chosen.xid])
        subprocess.run(args, capture_output=True, text=True, timeout=3, check=True)
        return True, "Requested activation of " + vm.name + "'s console."
    except (OSError, subprocess.SubprocessError, ValueError):
        return False, "Window activation unavailable or refused by the desktop."
