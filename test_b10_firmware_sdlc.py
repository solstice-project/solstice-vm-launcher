"""B10 firmware status and modern/legacy SDLC regression tests."""
import os
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from pathlib import Path
import socket
import sys
import tempfile
import unittest
from unittest.mock import patch
import tomllib

import solstice_hardware as hw
import solstice_launcher as core
from solstice_editor import HardwareEdit
import solstice_import as vm_import

try:
    from PySide6.QtWidgets import QApplication, QLabel, QLineEdit, QComboBox
    import solstice_gui as gui
except ImportError as exc:
    if exc.name != "PySide6" and not str(exc.name).startswith("PySide6."):
        raise
    gui = None


class B10Fixture(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.vm = self.root / "b10"
        self.storage = self.vm / "storage"
        self.storage.mkdir(parents=True)
        self.chassis = self.vm / "chassis.toml"
        self.chassis.write_text(hw.chassis("B10", 16, ["6100-015"], "6341-001",
                                         "3179-2", 2325, own_code=True))
        self.edit = HardwareEdit(self.vm, sys.executable, self.root)

    def rom(self, key):
        file, size = hw.FIRMWARE[key]
        source = self.root / file
        source.write_bytes(bytes(size))
        return source

    def install(self, key):
        target = self.edit.firmware_target(key)
        target.write_bytes(self.rom(key).read_bytes())
        self.edit.set("mfiop", key, "image")
        return target


class FirmwareTests(B10Fixture):
    def test_firmware_states_and_reopen_after_save(self):
        for key in hw.FIRMWARE:
            with self.subTest(key=key):
                self.assertIn("Not required", self.edit.firmware_status(key, False))
                self.assertIn("Missing", self.edit.firmware_status(key, True))
                target = self.edit.firmware_target(key)
                target.write_bytes(b"x")
                self.assertIn("Invalid size", self.edit.firmware_status(key, True))
                target.unlink()
                self.edit.stage_firmware(key, self.rom(key))
                self.assertIn("Staged", self.edit.firmware_status(key, True))
                self.assertFalse(target.exists())
        with patch.object(self.edit, "check_disks"), patch("solstice_editor.subprocess.run") as native:
            native.return_value.returncode = 0
            native.return_value.stdout = "accepted"
            self.edit.commit()
        reopened = HardwareEdit(self.vm, sys.executable, self.root)
        self.assertEqual(reopened.firmware, {})
        for key in hw.FIRMWARE:
            self.assertIn("Installed", reopened.firmware_status(key, True))
        self.assertFalse(reopened.has_changes())

    def test_manually_installed_and_invalid_private_file(self):
        target = self.install("rom")
        self.assertIn("Installed", self.edit.firmware_status("rom", True))
        self.assertIn("Not required; Installed", self.edit.firmware_status("rom", False))
        target.unlink()
        target.symlink_to(self.rom("rom"))
        self.assertIn("Invalid file", self.edit.firmware_status("rom", True))


class LineTests(B10Fixture):
    def test_udp_peer_optional_ipv6_legacy_and_meridian(self):
        for line in ("", "meridian", "listen 127.0.0.1:24001", "connect [::1]:24001",
                     "udp 127.0.0.1:24001", "udp [::1]:24001 [::1]:24002"):
            spec = hw.parse_sdlc_line(line)
            self.assertEqual(hw.sdlc_line(spec.kind, spec.host, spec.port, spec.peer_host, spec.peer_port), line)
        for line in ("udp localhost:42", "udp 127.0.0.1:0", "udp 127.0.0.1:24001 bad",
                     "meridian extra", "udp ::1:24001", "udp 127.0.0.1:24001 127.0.0.1:24002 extra"):
            with self.subTest(line=line), self.assertRaises(ValueError):
                hw.parse_sdlc_line(line)
        with self.assertRaises(ValueError):
            hw.sdlc_line("udp", "127.0.0.1", 24001, "127.0.0.1")

    def test_udp_not_tcp_or_peer_reservation(self):
        self.edit.set("mfiop", "line", "udp 127.0.0.1:2325 127.0.0.1:2326")
        self.assertEqual(hw.listener_ports(self.edit.config), [2325])
        self.assertEqual(hw.udp_endpoints(self.edit.config), [("127.0.0.1", 2325)])
        with patch.object(core, "udp_port_is_available", return_value=True) as check:
            self.edit.check_ports()
            check.assert_called_once_with("127.0.0.1", 2325)
        with patch.object(core, "udp_port_is_available", return_value=False), self.assertRaisesRegex(ValueError, "UDP"):
            self.edit.check_ports()

    def test_udp_collision_with_existing_vm_and_import(self):
        other = self.root / "other"
        other.mkdir()
        (other / "chassis.toml").write_text(self.chassis.read_text().replace("port = 2325", "port = 24444"))
        other_edit = HardwareEdit(other, sys.executable, self.root)
        other_edit.set("mfiop", "line", "udp 0.0.0.0:24001")
        (other / "chassis.toml").write_text(other_edit.text)
        self.edit.set("mfiop", "line", "udp 127.0.0.1:24001")
        with self.assertRaisesRegex(ValueError, "already reserved"):
            self.edit.check_ports()
        with self.assertRaisesRegex(ValueError, "already reserved"):
            vm_import.check_udp_import(self.edit.config, self.root)

    def test_real_udp_bind_independent_of_tcp(self):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as tcp:
            tcp.bind(("127.0.0.1", 0))
            port = tcp.getsockname()[1]
            self.assertTrue(core.udp_port_is_available("127.0.0.1", port))
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as udp:
                udp.bind(("127.0.0.1", port))
                self.assertFalse(core.udp_port_is_available("127.0.0.1", port))
        self.assertTrue(core.udp_port_is_available("127.0.0.1", port))

    def test_meridian_arrays_preserved_on_unrelated_edit(self):
        self.edit.set("mfiop", "line", "meridian")
        self.edit.stage_raw(self.edit.text + '\n[[meridian.line]]\nmachine = "mfiop"\nstation = "C1"\nrole = "secondary"\n')
        before = self.edit.config["meridian"]
        self.edit.set("mfiop", "rate", 8)
        self.assertEqual(self.edit.config["meridian"], before)
        self.assertEqual(hw.listener_ports(self.edit.config), [2325])
        self.assertEqual(hw.udp_endpoints(self.edit.config), [])
        self.edit.check_ports()


@unittest.skipIf(gui is None, "optional PySide6 not installed")
class DialogTests(B10Fixture):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def dialog(self):
        dialog = gui.HardwareDialog(None, self.vm, sys.executable, self.root, editor=self.edit)
        self.addCleanup(dialog.deleteLater)
        return dialog

    @staticmethod
    def field(form, label):
        for i in range(form.form.rowCount()):
            item = form.form.itemAt(i, gui.QFormLayout.ItemRole.LabelRole)
            if item and item.widget().text() == label:
                return form.form.itemAt(i, gui.QFormLayout.ItemRole.FieldRole).widget()
        raise AssertionError(label)

    @staticmethod
    def press_ok(form):
        form.buttons.button(gui.QDialogButtonBox.StandardButton.Ok).click()
        return form.result() == gui.QDialog.DialogCode.Accepted

    def test_import_both_reopen_staged_and_installed_no_reimport(self):
        dialog = self.dialog()
        def select(form):
            for key, (filename, _) in hw.FIRMWARE.items():
                self.field(form, "Import " + filename).findChild(QLineEdit).setText(str(self.rom(key)))
            return self.press_ok(form)
        with patch.object(gui.Form, "run", select):
            dialog.configure_mfiop()
        self.assertEqual(set(self.edit.firmware), set(hw.FIRMWARE))
        def review(form, expected):
            labels = [label.text() for label in form.findChildren(QLabel)]
            for filename, _ in hw.FIRMWARE.values():
                self.assertTrue(any(expected in label and filename in label for label in labels))
                self.assertEqual(self.field(form, "Import " + filename).findChild(QLineEdit).text(), "")
            return self.press_ok(form)
        staged = self.edit.firmware.copy()
        with patch.object(gui.Form, "run", lambda f: review(f, "Staged")), patch.object(gui, "yes") as confirm:
            dialog.configure_mfiop()
            confirm.assert_not_called()
        self.assertEqual(self.edit.firmware, staged)
        with patch.object(self.edit, "check_disks"), patch("solstice_editor.subprocess.run") as native:
            native.return_value.returncode = 0
            native.return_value.stdout = "accepted"
            self.edit.commit()
        self.edit = HardwareEdit(self.vm, sys.executable, self.root)
        other = self.dialog()
        with patch.object(gui.Form, "run", lambda f: review(f, "Installed")), patch.object(gui, "yes") as confirm:
            other.configure_mfiop()
            confirm.assert_not_called()
        self.assertFalse(self.edit.has_changes())

    def test_existing_udp_and_meridian_survive_dialog(self):
        for line in ("udp 127.0.0.1:24001 127.0.0.1:24002", "meridian", "listen 127.0.0.1:24001"):
            self.edit.set("mfiop", "line", line)
            dialog = self.dialog()
            with patch.object(gui.Form, "run", self.press_ok), patch.object(gui, "error") as error:
                dialog.configure_mfiop()
                error.assert_not_called()
            self.assertEqual(self.edit.config["mfiop"]["line"], line)


    def test_required_udp_port_keeps_dialog_open_and_preserves_inputs(self):
        self.install("rom")
        self.install("panel")
        original_text = self.edit.text
        dialog = self.dialog()

        def enter(form):
            form.show()
            form.activateWindow()
            self.app.processEvents()
            self.field(form, "6152 line").setCurrentText("UDP serial pseudowire")
            port = self.field(form, "Local / TCP port")
            rate = self.field(form, "2507 rate (1–16, default 4)")
            rate.setText("6")
            for value in ("", "not a port", "65536"):
                port.setText(value)
                self.assertFalse(self.press_ok(form))
                self.assertTrue(form.isVisible())
                self.assertEqual(self.edit.text, original_text)
                self.assertIn("6152 port", str(error.call_args.args[1]))
                self.assertEqual(rate.text(), "6")
                self.assertIs(form.focusWidget(), port)
            port.setText("24001")
            peer_ip = self.field(form, "UDP peer IP (optional)")
            peer_ip.setText("127.0.0.1")
            self.assertFalse(self.press_ok(form))
            self.assertTrue(form.isVisible())
            self.assertIn("both UDP peer address and port", str(error.call_args.args[1]))
            self.assertEqual(self.edit.text, original_text)
            peer_ip.clear()
            self.assertTrue(self.press_ok(form))
            return True

        with patch.object(gui.Form, "run", enter), patch.object(gui, "error") as error:
            dialog.configure_mfiop()
        self.assertEqual(self.edit.config["mfiop"]["line"], "udp 127.0.0.1:24001")
        self.assertEqual(self.edit.config["mfiop"]["rate"], 6)
        for key in hw.FIRMWARE:
            self.assertEqual(self.edit.config["mfiop"][key], "image")
            self.assertIn("Installed", self.edit.firmware_status(key, True))
        self.assertFalse(self.edit.firmware)

    def test_invalid_optional_number_keeps_dialog_open_then_cancel(self):
        dialog = self.dialog()
        original = self.edit.text
        def enter(form):
            form.show()
            self.field(form, "Line speed (600–19200, default 9600)").setText("bad")
            self.assertFalse(self.press_ok(form))
            self.assertTrue(form.isVisible())
            self.assertIn("Line speed", str(error.call_args.args[1]))
            form.buttons.button(gui.QDialogButtonBox.StandardButton.Cancel).click()
            return False
        with patch.object(gui.Form, "run", enter), patch.object(gui, "error") as error:
            dialog.configure_mfiop()
        self.assertEqual(self.edit.text, original)
