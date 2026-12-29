import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import QSettings, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

import solstice_hardware as hw
from solstice_panel_terminal import NativePanel, PanelProcess, TerminalView, pyte


@unittest.skipUnless(pyte is not None and os.name == "posix", "Embedded panel requires pyte and POSIX")
class PanelTerminalTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def wait_until(self, condition):
        deadline = time.monotonic() + 3
        while not condition():
            self.assertLess(time.monotonic(), deadline, "Timed out waiting for terminal")
            QTest.qWait(15)

    def test_render_colors_cursor_and_keys(self):
        view = TerminalView()
        self.addCleanup(view.close)
        view.resize(800, 400)
        view.show()
        view.reset()
        view.feed(b"\x1b[3;5H\x1b[1;38;5;159;48;5;235mSRC\x1b[?25l")
        self.assertEqual(view.screen.display[2][4:7], "SRC")
        cell = view.screen.buffer[2][4]
        self.assertEqual((cell.fg, cell.bg, cell.bold), ("afffff", "262626", True))
        self.assertTrue(view.screen.cursor.hidden)
        pixmap = view.grab().toImage()
        self.assertEqual(pixmap.pixelColor(4 + 4 * view.cell_width, 4 + 2 * view.cell_height).name(), "#262626")
        received = []
        view.input.connect(received.append)
        QTest.keyClicks(view, "f24")
        for key in (Qt.Key.Key_Return, Qt.Key.Key_Up, Qt.Key.Key_Tab, Qt.Key.Key_Escape):
            QTest.keyClick(view, key)
        self.assertEqual(b"".join(received), b"f24\r\x1b[A\t\x1b")

    def test_pty_input_resize_and_independent_process(self):
        child = r"""
import os, tty
tty.setraw(0)
assert os.isatty(0) and os.isatty(1) and os.isatty(2)
with open("/dev/tty", "rb") as terminal:
    assert os.isatty(terminal.fileno())
size = os.get_terminal_size()
print(f"\x1b[2J\x1b[2;1HSTART {size.columns}x{size.lines}", flush=True)
while True:
    key = os.read(0, 1)
    if key == b"q":
        break
    size = os.get_terminal_size()
    print(f"\x1b[2J\x1b[2;1HKEY {key.hex()} SIZE {size.columns}x{size.lines}", flush=True)
"""
        with patch("solstice_panel_terminal.panel_command", return_value=[sys.executable, "-c", child]), \
             patch("solstice_panel_terminal.media.machine_state", return_value="running"):
            prefs = QSettings(str(self.root / "settings.ini"), QSettings.Format.IniFormat)
            pane = NativePanel(lambda vm: sys.executable, prefs)
            self.addCleanup(pane.close)
            pane.resize(880, 500)
            pane.show()
            pane.set_context(self.root, True)
            self.wait_until(lambda: "START" in pane.terminal.screen.display[1])
            client = pane.session.process
            self.assertIsInstance(pane.session, PanelProcess)
            self.assertEqual(os.getpgid(client.pid), client.pid)
            initial = (pane.terminal.cols, pane.terminal.rows)
            pane.resize(1050, 650)
            QTest.qWait(30)
            cols, rows = pane.terminal.cols, pane.terminal.rows
            self.assertNotEqual((cols, rows), initial)
            QTest.keyClick(pane.terminal, Qt.Key.Key_F, Qt.KeyboardModifier.ControlModifier)
            self.wait_until(lambda: f"KEY 06 SIZE {cols}x{rows}" in pane.terminal.screen.display[1])
            pane.set_context(self.root / "different-vm", True)
            self.assertIsNotNone(client.returncode)
            self.assertNotEqual(pane.session.process.pid, client.pid)
            pane.close()
            self.assertIsNone(pane.session)

    def test_manual_attachment_stays_available_with_auto_attach_disabled(self):
        prefs = QSettings(str(self.root / "settings.ini"), QSettings.Format.IniFormat)
        pane = NativePanel(lambda vm: sys.executable, prefs)
        self.addCleanup(pane.close)
        with patch("solstice_panel_terminal.media.machine_state", return_value="running"), \
             patch.object(pane, "attach", wraps=pane.attach) as attach, \
             patch.object(pane, "command_for_vm", side_effect=ValueError("fixture command")):
            pane.set_context(self.root, True, auto_attach=False)
            attach.assert_not_called()
            self.assertTrue(pane.attach_button.isEnabled())
            self.assertTrue(pane.window_button.isEnabled())
            pane.attach_button.click()
            attach.assert_called_once()

    def test_hardware_panel_uses_sibling_and_refuses_shutdown(self):
        self.root.joinpath("chassis.toml").write_text(
            hw.chassis("B10", 16, ["6100-015"], "6341-001", "3179-2", 2325))
        executable = self.root / "solstice"
        panel = self.root / "solstice-as400-panel"
        for path in (executable, panel):
            path.touch()
            path.chmod(0o755)
        prefs = QSettings(str(self.root / "settings.ini"), QSettings.Format.IniFormat)
        pane = NativePanel(lambda vm: str(executable), prefs)
        self.addCleanup(pane.close)
        with patch("solstice_panel_terminal.media.machine_state", return_value="running"), \
             patch("solstice_panel_terminal.QProcess.startDetached", return_value=(True, 123)) as detached:
            pane.set_context(self.root, True, auto_attach=False)
            self.assertTrue(pane.hardware_button.isEnabled())
            pane.hardware_button.click()
            detached.assert_called_once_with(str(panel), [str(self.root)])
            pane.set_context(self.root, True, blocked=True, auto_attach=False)
            self.assertFalse(pane.hardware_button.isEnabled())
            pane.open_hardware()
            detached.assert_called_once()
            self.assertIn("shutdown", pane.status.text())

    def test_stopped_and_external_arguments(self):
        self.root.joinpath("chassis.toml").write_text(
            hw.chassis("B10", 16, ["6100-015"], "6341-001", "3179-2", 2325, own_code=True))
        prefs = QSettings(str(self.root / "settings.ini"), QSettings.Format.IniFormat)
        pane = NativePanel(lambda vm: sys.executable, prefs)
        self.addCleanup(pane.close)
        pane.set_context(self.root, True)
        self.assertIn("VM is stopped", pane.status.text())
        self.assertIsNone(pane.session)
        with patch("solstice_panel_terminal.media.machine_state", return_value="running"), \
             patch("solstice_panel_terminal.shutil.which", side_effect=lambda x: "/usr/bin/xterm" if x == "x-terminal-emulator" else None), \
             patch("solstice_panel_terminal.QProcess.startDetached", return_value=(True, 123)) as detached:
            pane.state = ""
            pane.open_external()
            detached.assert_called_once_with("/usr/bin/xterm", ["-e", str(Path(sys.executable).resolve()), "panel", str(self.root)])
            pane.open_graphical()
            detached.assert_called_with(str(Path(sys.executable).resolve()), ["panel", str(self.root), "--window"])
