"""Guided Meridian configuration; no live SNA network or real credentials."""
import os
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
import tomllib
from types import SimpleNamespace
from unittest.mock import patch

import solstice_meridian as m
import solstice_hardware as hw
import test_b10_firmware_sdlc as b10
B10Fixture = b10.B10Fixture
gui = b10.gui


class MeridianTests(B10Fixture):
    def route(self, machine="mfiop", station="C1", dest=m.ROUTES[0], role="secondary"):
        return m.make_route(machine, station, role, dest, tap="mer0",
                            own="02:00:00:00:0b:10", other="02:00:00:00:0b:20",
                            target="SNUSNU.SVC", cp="NET.B10")

    def test_b10_add_edit_delete_preserves_unrelated_toml(self):
        initial = self.edit.text + '\n# untouched\n[debug]\nconsole_listen = "127.0.0.1:1234"\n'
        first = m.stage_route(initial, None, self.route())
        parsed = tomllib.loads(first)
        self.assertEqual(parsed["mfiop"]["line"], "meridian")
        self.assertEqual(parsed["meridian"]["line"], [self.route()])
        self.assertIn('# untouched\n[debug]\nconsole_listen = "127.0.0.1:1234"', first)
        second = m.stage_route(first, None, self.route(station="C2"))
        self.assertIn(first.rstrip(), second)
        changed = m.stage_route(second, 0, self.route(station="C3"))
        self.assertEqual(tomllib.loads(changed)["meridian"]["line"],
                         [self.route(station="C3"), self.route(station="C2")])
        self.assertEqual(m.stage_route(changed, 0, self.route(station="C3")), changed)
        removed = m.stage_route(changed, 0, None)
        self.assertEqual(tomllib.loads(removed)["mfiop"]["line"], "meridian")
        last = tomllib.loads(m.stage_route(removed, 0, None))
        self.assertNotIn("meridian", last)
        self.assertEqual(last["mfiop"]["line"], "")

    def test_s38_multiple_lines_and_multipoint(self):
        initial = '[machine]\nmodel = "S38"\n'
        result = m.stage_route(initial, None, self.route(machine="22"))
        self.assertEqual(tomllib.loads(result)["communications_line"]["22"],
                         {"protocol": "sdlc", "line": "meridian"})
        result = m.stage_route(result, None, self.route(machine="23"))
        with self.assertRaisesRegex(ValueError, "Duplicate station"):
            m.stage_route(result, None, self.route(machine="23"))
        with self.assertRaisesRegex(ValueError, "Multipoint"):
            m.stage_route(result, None, self.route(machine="23", station="C2", role="primary"))
        result = m.stage_route(result, 0, None)
        self.assertEqual(tomllib.loads(result)["communications_line"]["23"]["line"], "meridian")
        self.assertEqual(tomllib.loads(result)["communications_line"]["22"]["line"], "")
        with self.assertRaisesRegex(ValueError, "available native"):
            m.stage_route(initial, None, self.route(machine="28"))

    def test_switch_and_concentrator(self):
        initial = self.edit.text
        cfg = m.dlsw_config("127.0.0.1", ["192.0.2.7"], "20")
        result = m.stage_route(initial, None, self.route(dest=m.ROUTES[1]), ("dlsw", cfg))
        parsed = tomllib.loads(result)
        self.assertEqual(parsed["meridian"]["dlsw"], cfg)
        self.assertIn(2065, hw.listener_ports(parsed))
        self.assertIn(2325, hw.listener_ports(parsed))
        snusnu = m.snusnu_config("wss://example.net/router/v1/ws", "", "snusnu.token")
        result = m.stage_route(result, None, self.route(station="C2", dest=m.ROUTES[2]), ("snusnu", snusnu))
        self.assertEqual(tomllib.loads(result)["meridian"]["snusnu"], snusnu)
        self.assertNotIn("token =", result)
        with self.assertRaisesRegex(ValueError, "already exists"):
            m.stage_route(result, 0, self.route(dest=m.ROUTES[1]), ("dlsw", cfg))
        with self.assertRaisesRegex(ValueError, "shared Meridian"):
            m.stage_route(m.stage_route(result, 1, None), 0, None)

    def test_invalid_values_and_unsupported_layout(self):
        with self.assertRaisesRegex(ValueError, "hexadecimal"):
            self.route(station="zz")
        for value in ("ws://example.net", "wss://user:secret@example.net"):
            with self.assertRaises(ValueError):
                m.snusnu_config(value, "", "token")
        with self.assertRaises(ValueError):
            m.dlsw_config("127.0.0.1:1", [], "")
        source = self.edit.text + '\n[meridian]\nline = [{machine = "mfiop", station = "C1", tap = "x"}]\n'
        with self.assertRaisesRegex(ValueError, "Unsupported Meridian array"):
            m.stage_route(source, 0, self.route())

    def test_listener_collision(self):
        self.edit.stage_raw(m.stage_route(self.edit.text, None, self.route(dest=m.ROUTES[1]),
                                          ("dlsw", m.dlsw_config("127.0.0.1:2325", [], ""))))
        with self.assertRaisesRegex(ValueError, "Duplicate TCP"):
            self.edit.check_ports()


if gui is not None:
    class MeridianDialogTests(B10Fixture):
        @classmethod
        def setUpClass(cls):
            cls.app = gui.QApplication.instance() or gui.QApplication([])

        def test_actual_dialog_ok_invalid_then_valid_and_reopen(self):
            dialog = gui.HardwareDialog(None, self.vm, self.edit.executable, self.root, editor=self.edit)
            self.addCleanup(dialog.deleteLater)
            original = self.edit.text
            field = b10.DialogTests.field
            def add(form):
                form.show()
                ok = form.buttons.button(gui.QDialogButtonBox.StandardButton.Ok)
                ok.click()
                self.assertTrue(form.isVisible())
                self.assertEqual(self.edit.text, original)
                tap = field(form, "Existing host TAP")
                self.assertIsInstance(tap, gui.QComboBox)
                self.assertTrue(tap.isEditable())
                self.assertEqual([tap.itemText(i) for i in range(tap.count())],
                                 ["", "as400tap0", "mer0"])
                self.assertEqual(tap.currentText(), "")
                tap.setCurrentText("mer0")
                field(form, "Converter MAC").setText("02:00:00:00:0b:10")
                field(form, "Remote station MAC").setText("02:00:00:00:0b:20")
                ok.click()
                self.assertEqual(form.result(), gui.QDialog.DialogCode.Accepted)
                return True
            inventory = {name: SimpleNamespace(kind=kind) for name, kind in
                         [("mer0", "tap"), ("as400tap0", "tap"), ("eth0", "other"),
                          ("br-as400", "bridge"), ("tun0", "tun")]}
            with patch.object(gui.net, "links", return_value=inventory), \
                    patch.object(gui.Form, "run", add), patch.object(gui, "error") as error:
                dialog.add_meridian_route()
                error.assert_called_once()
            self.assertEqual(self.edit.config["mfiop"]["line"], "meridian")
            saved = self.edit.text
            def reopen(form):
                tap = field(form, "Existing host TAP")
                self.assertEqual(tap.currentText(), "mer0")
                self.assertEqual([tap.itemText(i) for i in range(tap.count())],
                                 ["", "newtap", "mer0"])
                dest = field(form, "Destination")
                dest.setCurrentText(m.ROUTES[1])
                self.assertFalse(form.form.isRowVisible(tap))
                dest.setCurrentText(m.ROUTES[0])
                self.assertTrue(form.form.isRowVisible(tap))
                return b10.DialogTests.press_ok(form)
            with patch.object(gui.net, "links", return_value={"newtap": SimpleNamespace(kind="tap")}), \
                    patch.object(gui.Form, "run", reopen), patch.object(gui, "error") as error:
                dialog.meridian_route_form(0)
                error.assert_not_called()
            self.assertEqual(self.edit.text, saved)

        def test_manual_tap_when_inventory_unavailable(self):
            dialog = gui.HardwareDialog(None, self.vm, self.edit.executable, self.root, editor=self.edit)
            self.addCleanup(dialog.deleteLater)
            field = b10.DialogTests.field
            def enter(form):
                tap = field(form, "Existing host TAP")
                self.assertEqual(tap.count(), 1)
                tap.setEditText("futuretap")
                field(form, "Converter MAC").setText("02:00:00:00:0b:10")
                field(form, "Remote station MAC").setText("02:00:00:00:0b:20")
                return b10.DialogTests.press_ok(form)
            with patch.object(gui.net, "links", side_effect=OSError("unavailable")), \
                    patch.object(gui.Form, "run", enter), patch.object(gui, "error") as error:
                dialog.add_meridian_route()
                error.assert_not_called()
            self.assertEqual(self.edit.config["meridian"]["line"][0]["tap"], "futuretap")
