import unittest
import json
import subprocess
from pathlib import Path
from unittest.mock import patch, Mock

import solstice_console_focus as focus


class FocusTests(unittest.TestCase):
    def test_exact_profile_and_not_similar_port(self):
        rows = list(focus.parse_windows(
            "0x01 0 10 TTerm.TTerm host Solstice V2R3 - 2325\n"
            "0x02 0 11 TTerm.TTerm host Solstice V2R3 - 23250\n"
            "0x03 0 12 TTerm.TTerm host TTerm for Linux\n"
            "0x04 0 13 other.Other host Solstice V2R3 - 2325\n"))
        command = ["ttermlinux", "-p", "Solstice V2R3 - 2325"]
        args = lambda pid: command if pid != 13 else ["unrelated"]
        self.assertEqual([w.xid for w in focus.matching_windows(rows, command, args)], ["0x01"])

    def test_generic_exact_command_and_ambiguity(self):
        rows = list(focus.parse_windows("0x01 0 10 term.Term host Console\n"
                                        "0x02 0 11 term.Term host Console\n"))
        command = ["terminal", "localhost:2325"]
        self.assertEqual(len(focus.matching_windows(rows, command, lambda pid: command)), 2)
        self.assertEqual(focus.matching_windows(rows, command, lambda pid: ["terminal", "localhost:23250"]), [])

    def test_focus_rechecks_identity_and_requests_activation(self):
        command = ["ttermlinux", "-p", "Solstice 2325"]
        output = Mock(stdout="0x01 0 10 TTerm.TTerm host Solstice 2325\n")
        with patch.dict(focus.os.environ, {"DISPLAY": ":0", "XDG_SESSION_TYPE": "x11", "WAYLAND_DISPLAY": ""}), \
             patch.object(focus.shutil, "which", return_value="/usr/bin/wmctrl"), \
             patch.object(focus.media, "machine_state", return_value="running"), \
             patch.object(focus.core, "read_chassis", return_value={}), \
             patch.object(focus.core, "console_port", return_value=2325), \
             patch.object(focus.core, "console_host", return_value="127.0.0.1"), \
             patch.object(focus.core, "terminal_command", return_value=command), \
             patch.object(focus, "matching_windows", wraps=lambda windows, cmd:
                          focus_matches(windows, cmd, lambda pid: command)), \
             patch.object(focus.subprocess, "run", return_value=output) as run:
            result = focus.focus(Path("/vms/test"), {})
            self.assertTrue(result[0])
            self.assertEqual(run.call_args.args[0], ["/usr/bin/wmctrl", "-ia", "0x01"])


    def test_observed_gnome_tterm_title_and_exact_matching(self):
        profile = "Solstice 2344 V2R3"
        command = ["ttermlinux", "-p", profile]
        rows = [
            {"id": 1710955896, "pid": 115658, "wm_class": "ttermlinux",
             "title": "TTerm Linux - " + profile},
            {"id": 1710955895, "pid": 115655, "wm_class": "org.solstice.panel",
             "title": "b10 - 5250 console 127.0.0.1:2344"},
            {"id": 7, "pid": 115658, "wm_class": "ttermlinux",
             "title": "TTerm Linux - Solstice 23440 V2R3"},
            {"id": 8, "pid": 115658, "wm_class": "ttermlinux",
             "title": "TTerm Linux"},
            {"id": 9, "pid": 123, "wm_class": "unrelated",
             "title": "TTerm Linux - " + profile},
            {"id": -1, "pid": 115658, "wm_class": "ttermlinux",
             "title": "TTerm Linux - " + profile},
        ]
        windows = list(focus.parse_gnome_windows(json.dumps(rows)))
        matches = focus.matching_windows(
            windows, command, lambda pid: command if pid == 115658 else ["other"])
        self.assertEqual([w.xid for w in matches], ["1710955896"])

    def wayland_focus(self, listings, running=None):
        command = ["ttermlinux", "-p", "Solstice 2344 V2R3"]
        with patch.dict(focus.os.environ, {"XDG_SESSION_TYPE": "wayland",
                                          "WAYLAND_DISPLAY": "wayland-0", "DISPLAY": ":0"}), \
             patch.object(focus.shutil, "which", side_effect=lambda name: "/usr/bin/" + name), \
             patch.object(focus.media, "machine_state", side_effect=running or ["running", "running"]), \
             patch.object(focus.core, "read_chassis", return_value={}), \
             patch.object(focus.core, "console_port", return_value=2344), \
             patch.object(focus.core, "console_host", return_value="127.0.0.1"), \
             patch.object(focus.core, "terminal_command", return_value=command), \
             patch.object(focus, "matching_windows", wraps=lambda windows, cmd:
                          focus_matches(windows, cmd, lambda pid: command)), \
             patch.object(focus.subprocess, "run", side_effect=listings) as run:
            result = focus.focus(Path("/vms/test"), {})
            return result, [c.args[0] for c in run.call_args_list]

    def test_wayland_activates_exact_window_without_x11(self):
        listing = Mock(stdout=json.dumps([{"id": 1710955896, "pid": 115658,
                    "wm_class": "ttermlinux", "title": "TTerm Linux - Solstice 2344 V2R3"}]))
        result, calls = self.wayland_focus([listing, listing, Mock()])
        self.assertTrue(result[0])
        self.assertEqual(calls[0][-1], "org.gnome.Shell.Extensions.Windows.List")
        self.assertEqual(calls[1], calls[0])
        self.assertEqual(calls[2][-2:], ["org.gnome.Shell.Extensions.Windows.Activate",
                                         "uint32:1710955896"])

    def test_wayland_refuses_ambiguous_or_changed_windows(self):
        row = {"id": 17, "pid": 115658, "wm_class": "ttermlinux",
               "title": "TTerm Linux - Solstice 2344 V2R3"}
        first = Mock(stdout=json.dumps([row]))
        duplicate = Mock(stdout=json.dumps([row, dict(row, id=18)]))
        for listings in ([duplicate], [first, duplicate],
                         [first, Mock(stdout="[]")]):
            with self.subTest(listings=listings):
                result, calls = self.wayland_focus(listings)
                self.assertFalse(result[0])
                self.assertTrue(all(c[-1].endswith(".List") for c in calls))

    def test_wayland_missing_extension_falls_back_to_xwayland(self):
        listing = Mock(stdout="0x01 0 115658 TTerm.TTerm host TTerm Linux - Solstice 2344 V2R3\\n")
        # The X11 listing is a real newline, not an escaped literal.
        listing.stdout = listing.stdout.replace("\\n", "\n")
        error = subprocess.CalledProcessError(1, "dbus-send")
        result, calls = self.wayland_focus([error, listing, listing, Mock()])
        self.assertTrue(result[0])
        self.assertEqual(calls[-1], ["/usr/bin/wmctrl", "-ia", "0x01"])


focus_matches = focus.matching_windows

if __name__ == "__main__":
    unittest.main()
