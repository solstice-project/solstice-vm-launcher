"""Optional Qt tests; the text-only test suite needs no GUI dependencies."""
import os
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
import tempfile
import json
import sqlite3
import unittest
from pathlib import Path
from unittest.mock import patch
import sys

try:
    from PySide6.QtWidgets import QApplication
    import solstice_gui as gui
except ImportError as exc:
    if exc.name != "PySide6" and not str(exc.name).startswith("PySide6."):
        raise
    gui = None

import solstice_launcher as core
import solstice_hardware as hw


@unittest.skipIf(gui is None, "optional PySide6 is not installed")
class DesktopTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.vm = self.root / "v2r1-d02"
        self.vm.mkdir()
        (self.vm / "storage").mkdir()
        self.chassis = self.vm / "chassis.toml"
        self.chassis.write_text(hw.chassis("D02", 8, ["6103-030"], "6341-001", "3179-2", 2323))
        self.settings_path = self.root / "settings.json"
        self.settings = core.load_settings(self.settings_path)
        self.settings.update(vm_root=str(self.root), media_root=str(self.root), solstice=sys.executable)
        core.save_settings(self.settings_path, self.settings)

    def test_console_clients_share_saved_text_configuration(self):
        with patch.object(core, "ask", side_effect=["2", sys.executable, sys.executable, "y"]):
            core.tn5250_settings_menu(self.settings, self.settings_path)
        settings = core.load_settings(self.settings_path)
        widget = gui.ConsoleSettings(settings)
        self.addCleanup(self.dispose_widget, widget)
        self.assertEqual(widget.mode, "tn5250")
        self.assertTrue(widget.auto_terminal.isChecked())
        self.assertEqual(widget.tn5250_wrapper.text(), sys.executable)
        widget.terminal_mode.setCurrentIndex(widget.MODES.index("5250ng"))
        widget.tn5250_executables["5250ng"].setText(sys.executable)
        terminal, tterm, profiles = widget.configuration()
        settings.update(terminal=terminal, tterm=tterm, terminal_profiles=profiles)
        core.save_settings(self.settings_path, settings)
        reopened = gui.ConsoleSettings(core.load_settings(self.settings_path))
        self.addCleanup(self.dispose_widget, reopened)
        self.assertEqual(reopened.mode, "5250ng")
        self.assertFalse(reopened.auto_terminal.isChecked())
        reopened.terminal_mode.setCurrentIndex(reopened.MODES.index("tn5250"))
        self.assertTrue(reopened.auto_terminal.isChecked())
        self.assertEqual(reopened.configuration()[0]["wrapper"], sys.executable)

    def dispose_widget(self, widget):
        from PySide6.QtCore import QCoreApplication, QEvent
        widget.close()
        widget.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.app.processEvents()

    def finish_preview_worker(self, window):
        from PySide6.QtCore import QElapsedTimer
        timer = QElapsedTimer()
        timer.start()
        while window.preview_worker is not None and timer.elapsed() < 5000:
            self.app.processEvents()
        if window.preview_worker is not None:
            window.preview_worker.wait()
            self.app.processEvents()
        self.assertIsNone(window.preview_worker)

    def creation_without_emulator(self):
        self.settings.update(solstice="", follow_upstream=False, auto_update=False)
        core.save_settings(self.settings_path, self.settings)
        window = gui.Manager(self.settings_path)
        self.addCleanup(self.dispose_widget, window)
        return window

    def test_create_missing_emulator_cancel_leaves_settings_and_vms_unchanged(self):
        window = self.creation_without_emulator()
        before = self.settings_path.read_bytes()
        with patch.object(window, "request_creation_build", return_value="cancel") as prompt, \
                patch.object(window, "update_upstream") as update, \
                patch.object(gui, "NativeDialog") as dialog, patch.object(window, "job") as job:
            window.create()
        prompt.assert_called_once_with(("Default", ""))
        update.assert_not_called()
        dialog.assert_not_called()
        job.assert_not_called()
        self.assertEqual(self.settings_path.read_bytes(), before)
        self.assertEqual(core.list_vms(self.root), [self.vm])

    def test_create_existing_emulator_opens_wizard_without_build(self):
        window = gui.Manager(self.settings_path)
        self.addCleanup(self.dispose_widget, window)
        with patch.object(window, "request_creation_build") as prompt, \
                patch.object(window, "update_upstream") as update, \
                patch.object(gui, "NativeDialog") as dialog:
            dialog.return_value.run.return_value = False
            window.create()
        prompt.assert_not_called()
        update.assert_not_called()
        dialog.assert_called_once()
        self.assertEqual(dialog.call_args.args[2], ("Default", sys.executable))

    def test_create_can_configure_existing_emulator(self):
        window = self.creation_without_emulator()

        def choose_existing():
            settings = core.load_settings(self.settings_path)
            settings["solstice"] = sys.executable
            core.save_settings(self.settings_path, settings)

        with patch.object(window, "request_creation_build", return_value="existing"), \
                patch.object(window, "manage_builds", side_effect=choose_existing), \
                patch.object(window, "update_upstream") as update, \
                patch.object(gui, "NativeDialog") as dialog:
            dialog.return_value.run.return_value = False
            window.create()
        update.assert_not_called()
        dialog.assert_called_once()
        self.assertEqual(dialog.call_args.args[2], ("Default", sys.executable))

    @unittest.skipUnless(sys.platform.startswith("linux"), "managed updates are Linux-only")
    def test_create_builds_missing_emulator_and_resumes_wizard(self):
        window = self.creation_without_emulator()
        ready = []

        def fake_update(path, progress, *, force=False, log_opened=None):
            ready.append(True)
            return "Updated — test"

        with patch.object(gui.updater, "active_executable", side_effect=lambda path: Path(sys.executable) if ready else None), \
                patch.object(gui.updater, "update", side_effect=fake_update) as update, \
                patch.object(window, "request_creation_build", return_value="managed"), \
                patch.object(window, "check_build_prerequisites", return_value=True), \
                patch.object(window, "open_update_logs") as logs, \
                patch.object(gui, "NativeDialog") as dialog:
            dialog.return_value.run.return_value = False
            window.create()
            dialog.assert_not_called()
            logs.assert_called_once()
            self.assertTrue(window._create_after_build)
            worker = window.update_worker
            self.assertTrue(worker.wait(5000))
            self.app.processEvents()
            self.assertIsNone(window.update_worker)
            update.assert_called_once()
            self.assertTrue(update.call_args.kwargs["force"])
            dialog.assert_called_once()
            self.assertEqual(dialog.call_args.args[2], ("Default", sys.executable))
            self.assertFalse(window._create_after_build)
            self.assertTrue(core.load_settings(self.settings_path)["follow_upstream"])
            self.assertFalse(core.load_settings(self.settings_path)["auto_update"])

    @unittest.skipUnless(sys.platform.startswith("linux"), "managed updates are Linux-only")
    def test_create_failed_emulator_build_does_not_create_vm(self):
        window = self.creation_without_emulator()
        with patch.object(gui.updater, "active_executable", return_value=None), \
                patch.object(gui.updater, "update", side_effect=RuntimeError("Missing Cargo")), \
                patch.object(window, "request_creation_build", return_value="managed"), \
                patch.object(window, "check_build_prerequisites", return_value=True), \
                patch.object(window, "open_update_logs"), \
                patch.object(gui, "NativeDialog") as dialog, patch.object(window, "job") as job:
            window.create()
            worker = window.update_worker
            self.assertTrue(worker.wait(5000))
            self.app.processEvents()
        dialog.assert_not_called()
        job.assert_not_called()
        self.assertFalse(window._create_after_build)
        self.assertIn("Missing Cargo", window.update_failure)
        self.assertEqual(core.list_vms(self.root), [self.vm])

    @unittest.skipUnless(sys.platform.startswith("linux"), "managed updates are Linux-only")
    def test_create_waits_for_existing_emulator_build_without_restarting_it(self):
        window = self.creation_without_emulator()
        window.update_worker = object()
        try:
            with patch.object(gui.updater, "active_executable", return_value=None), \
                    patch.object(window, "request_creation_build", return_value="managed"), \
                    patch.object(window, "open_update_logs") as logs, \
                    patch.object(window, "update_upstream") as update, \
                    patch.object(gui, "NativeDialog") as dialog:
                window.create()
            logs.assert_called_once()
            update.assert_not_called()
            dialog.assert_not_called()
            self.assertTrue(window._create_after_build)
        finally:
            window.update_worker = None

    @unittest.skipUnless(sys.platform.startswith("linux"), "managed updates are Linux-only")
    def test_upstream_live_log_and_completion(self):
        window = gui.Manager(self.settings_path)
        self.addCleanup(self.dispose_widget, window)
        log = self.root / "current-update.log"

        def fake_update(path, progress, *, force=False, log_opened=None):
            log.write_text("Compiling solstice\n")
            log_opened(log)
            progress("Building Solstice and QA runner…")
            return "Updated — abcdef123456"

        with patch.object(gui.updater, "update", side_effect=fake_update):
            window.update_upstream(force=True)
            self.assertFalse(window.update_progress.isHidden())
            self.assertEqual(window.update_progress.maximum(), 0)
            self.assertFalse(window.update_button.isEnabled())
            window.open_update_logs()
            worker = window.update_worker
            self.assertTrue(worker.wait(5000))
            self.app.processEvents()
            self.assertIsNone(window.update_worker)
        self.assertTrue(window.update_progress.isHidden())
        self.assertTrue(window.update_elapsed.isHidden())
        self.assertTrue(window.update_button.isEnabled())
        self.assertIn("abcdef123456", window.update_status.text())
        self.assertIn("Elapsed", window.update_elapsed.text())
        self.assertEqual(window.update_log_dialog.path, log)
        self.assertIn("Compiling solstice", window.update_log_dialog.output.toPlainText())
        with log.open("a") as stream:
            stream.write("Finished release\n")
        window.update_log_dialog.refresh_log()
        self.assertIn("Finished release", window.update_log_dialog.output.toPlainText())

    @unittest.skipUnless(sys.platform.startswith("linux"), "managed updates are Linux-only")
    def test_upstream_failure_without_log_does_not_show_old_attempt(self):
        window = gui.Manager(self.settings_path)
        self.addCleanup(self.dispose_widget, window)
        logs = gui.updater.root_for(self.settings_path) / "logs"
        logs.mkdir(parents=True)
        old = logs / "update-old.log"
        old.write_text("Old successful build")
        window.open_update_logs()
        self.assertEqual(window.update_log_dialog.path, old)
        with patch.object(gui.updater, "update", side_effect=RuntimeError("Another update is running")):
            window.update_upstream(force=True)
            worker = window.update_worker
            self.assertTrue(worker.wait(5000))
            self.app.processEvents()
        self.assertIsNone(window.update_worker)
        self.assertIsNone(window.update_log_dialog.path)
        self.assertIn("Update failed", window.update_status.text())
        self.assertIn("Another update is running", window.update_log_dialog.output.toPlainText())
        self.assertNotIn("Old successful build", window.update_log_dialog.output.toPlainText())

    def test_printer_output_refresh_and_historical_selection(self):
        panel = gui.PrinterOutput()
        panel.timer.stop()
        self.addCleanup(self.dispose_widget, panel)
        panel.set_target(self.vm)
        folder = self.vm / "printers/3.0"
        folder.mkdir(parents=True)
        self.chassis.write_text(self.chassis.read_text() + '\n[printer."3.0"]\ndevice = "3812-1"\noutput = "printers/3.0"\n')
        first = folder / "000001.txt"
        first.write_text("  OLD PAGE\n\f")
        panel.display(gui.printer_output.snapshot(self.vm))
        self.assertIn("PAGE BREAK", panel.view.toPlainText())
        first.write_text("  FINAL PAGE\n")
        first.with_suffix(".scs").write_bytes(b"\x01")
        panel.display(gui.printer_output.snapshot(self.vm))
        self.assertEqual(panel.view.toPlainText(), "  FINAL PAGE\n")
        self.assertIn("Raw SCS saved", panel.status.text())
        (folder / "000002.txt").write_text("SECOND")
        panel.display(gui.printer_output.snapshot(self.vm))
        self.assertEqual(panel.jobs.currentData(), "000002")
        panel.jobs.setCurrentIndex(panel.jobs.findData("000001"))
        panel.job_changed()
        self.assertFalse(panel.latest.isChecked())
        panel.display(gui.printer_output.snapshot(self.vm, "3.0", "000001", False))
        self.assertEqual(panel.view.toPlainText(), "  FINAL PAGE\n")

    def test_printer_clear_persists_without_deleting_output(self):
        prefs = gui.QSettings(str(self.root / "printer.ini"), gui.QSettings.Format.IniFormat)
        panel = gui.PrinterOutput(history_prefs=prefs)
        panel.timer.stop()
        self.addCleanup(self.dispose_widget, panel)
        panel.set_target(self.vm)
        folder = self.vm / "printers/3.0"
        folder.mkdir(parents=True)
        self.chassis.write_text(self.chassis.read_text() + '\n[printer."3.0"]\ndevice = "3812-1"\noutput = "printers/3.0"\n')
        job = folder / "000001.txt"
        job.write_text("OLD")
        job.with_suffix(".scs").write_bytes(b"raw")
        panel.display(gui.printer_output.snapshot(self.vm))
        self.assertTrue(panel.clear_jobs.isEnabled())
        with patch.object(gui, "yes", return_value=False):
            panel.confirm_clear_jobs()
        self.assertEqual(panel.clear_state, {})
        with patch.object(gui, "yes", return_value=True):
            panel.confirm_clear_jobs()
        self.assertTrue(job.exists())
        panel.display(gui.printer_output.snapshot(self.vm, cleared=panel.clear_state))
        self.assertEqual(panel.jobs.count(), 0)
        self.assertIn("jobs cleared", panel.status.text())
        second = gui.PrinterOutput(history_prefs=prefs)
        second.timer.stop()
        self.addCleanup(self.dispose_widget, second)
        second.set_target(self.vm)
        self.assertEqual(second.clear_state, panel.clear_state)
        second.display(gui.printer_output.snapshot(self.vm, cleared=second.clear_state, show_cleared=True))
        self.assertIn("cleared", second.jobs.currentText())

    def test_grouped_toolbar_keeps_all_existing_actions(self):
        window = gui.Manager(self.settings_path)
        self.addCleanup(self.dispose_widget, window)
        self.assertEqual(len([a for a in window.toolbar.actions() if not a.isSeparator()]), 10)
        self.assertEqual(set(window.toolbar_groups), {"Create", "IPL", "Power", "VM", "Diagnostics", "Remote", "Tools"})
        entries = [a for a in window.toolbar.actions() if a in window.actions.values()]
        for action, glyph, menu, primary in window.toolbar_groups.values():
            entries.extend(a for a in menu.actions() if not a.isSeparator())
        self.assertCountEqual(entries, list(window.actions.values()))
        remote = window.toolbar_groups["Remote"]
        self.assertIn(window.actions["Remote VMs"], remote[2].actions())
        self.assertEqual(remote[3], "Remote VMs")
        power = window.toolbar_groups["Power"][2].actions()
        self.assertIs(power[1], window.actions["B10 Panel"])
        self.assertTrue(power[2].isSeparator())
        self.assertIs(power[3], window.actions["Force Stop"])
        self.assertIn("Delete VM", window.vm_context_actions())
        self.assertFalse(window.actions["Repeat last IPL"].isEnabled())
        # The visible controls have equal total widths/heights, and every
        # main glyph has the same requested size irrespective of dropdown.
        sizes = []
        for label, (button, arrow, container) in window.toolbar_buttons.items():
            self.assertEqual(button.iconSize(), gui.QSize(18, 18))
            self.assertFalse(button.icon().isNull())
            sizes.append((container or button).size())
            if arrow:
                self.assertEqual(arrow.width(), 18)
                self.assertEqual(arrow.iconSize(), gui.QSize(16, 16))
                self.assertEqual(button.property("solsticeToolbarPart"), "joinedFace")
                self.assertEqual(container.layout().spacing(), 0)
                self.assertEqual(container.width(), button.width() + arrow.width())
                font = self.app.font()
                menu_font = arrow.menu().font()
                if font.pointSizeF() > 0:
                    self.assertAlmostEqual(menu_font.pointSizeF(), font.pointSizeF() + 5)
                else:
                    self.assertEqual(menu_font.pixelSize(), font.pixelSize() + round(5 * arrow.menu().logicalDpiY() / 72))
                from PySide6.QtWidgets import QStyle
                menu = arrow.menu()
                menu.ensurePolished()
                self.assertEqual(menu.style().pixelMetric(QStyle.PixelMetric.PM_SmallIconSize, None, menu), 32)
                for item in menu.actions():
                    if not item.isSeparator():
                        self.assertGreaterEqual(menu.actionGeometry(item).height(), 32)
                self.assertFalse(arrow.icon().isNull())
                self.assertIs(arrow.menu(), window.toolbar_groups[label][2])
                self.assertEqual(arrow.popupMode(), gui.QToolButton.ToolButtonPopupMode.InstantPopup)
                if window.toolbar_groups[label][3]:
                    self.assertIsNone(button.menu())
                else:
                    self.assertIs(button.menu(), arrow.menu())
        self.assertTrue(all(size == sizes[0] for size in sizes))
        self.assertEqual(len(window.toolbar_buttons), 10)
        for name in ("Solstice Dark", "Solstice Light", "IBM 5250 Color"):
            stylesheet = gui.appearance.Theme(name).stylesheet()
            self.assertIn('[solsticeToolbarPart="arrow"]', stylesheet)
            self.assertIn('[solsticeToolbarPart="joinedFace"]', stylesheet)
            self.assertIn('QMenu[solsticeActionMenu="true"]::item', stylesheet)
            self.assertIn('icon-size: 32px;', stylesheet)

    def test_repeat_ipl_reviews_recorded_command_and_rejects_custom_flags(self):
        command = core.boot_command(sys.executable, self.vm, "B", "M", no_panel=True)
        session = {"vm": str(self.vm), "executable": sys.executable,
                   "build": "Test", "command": command}
        self.assertEqual(gui.Manager.repeat_boot_options(self.vm, session),
                         (sys.executable, "Test", "B", "M", "", ""))
        for extra in (["--unknown", "1"], ["--no-panel"]):
            with self.assertRaises(ValueError):
                gui.Manager.repeat_boot_options(self.vm, {**session, "command": command + extra})
        window = gui.Manager(self.settings_path)
        self.addCleanup(self.dispose_widget, window)
        self.settings["sessions"] = [session]
        core.save_settings(self.settings_path, self.settings)
        with patch.object(window, "need_vm", return_value=self.vm), \
             patch.object(window, "launch_reviewed_ipl") as launch:
            window.repeat_ipl()
            launch.assert_called_once_with(self.vm, "Test", sys.executable, "B", "M", "", "", force_review=True)

    def test_snapshot_resume_action_uses_shared_launch_and_keeps_last_ipl(self):
        storage = self.vm / "storage"
        storage.mkdir(exist_ok=True)
        for name in ("resume.json", "resume.state"):
            (storage / name).touch()
        normal = {"vm": str(self.vm), "command": core.boot_command(sys.executable, self.vm, "A", "N")}
        resumed = {"vm": str(self.vm), "command": core.boot_command(sys.executable, self.vm, resume=True)}
        self.settings["sessions"] = [normal, resumed]
        core.save_settings(self.settings_path, self.settings)
        window = gui.Manager(self.settings_path)
        self.addCleanup(self.dispose_widget, window)
        self.assertTrue(window.actions["Resume snapshot"].isEnabled())
        self.assertEqual(window.last_boot_session(self.vm), normal)
        with patch.object(window, "launch_reviewed_ipl") as launch:
            window.resume_snapshot()
        launch.assert_called_once_with(self.vm, "Default", sys.executable, None, None, "", "",
                                       force_review=True, resume=True)

    def test_remote_vm_toolbar_and_inventory_invalidation(self):
        window = gui.Manager(self.settings_path)
        self.addCleanup(self.dispose_widget, window)
        self.assertIn("Remote VMs", window.actions)
        profile = gui.remote_hosts.HostProfile("Lab", "user@host")
        with patch.object(gui.RemoteVMDialog, "refresh"):
            dialog = gui.RemoteVMDialog(None, profile, self.settings)
        dialog.timer.stop()
        self.addCleanup(self.dispose_widget, dialog)
        row = {"name": "v3r2-a02", "state": "stopped", "protected": False,
               "port": 2325, "addresses": ["0.0.0.0"], "service": {
                   "unit": "solstice-v3r2.service", "ActiveState": "inactive",
                   "UnitFileState": "enabled"}}
        dialog.display([row])
        dialog.update_actions()
        self.assertTrue(dialog.buttons["Start"].isEnabled())
        self.assertTrue(dialog.buttons["IPL once…"].isEnabled())
        self.assertTrue(dialog.buttons["Listener settings…"].isEnabled())
        with patch.object(dialog, "job"):
            dialog.refresh()
        dialog.update_actions()
        for action in ("Start", "IPL once…", "Console", "Enable at boot", "Listener settings…"):
            self.assertFalse(dialog.buttons[action].isEnabled(), action)
        self.assertTrue(dialog.buttons["Refresh"].isEnabled())
        dialog.display([row])
        dialog.update_actions()
        self.assertTrue(dialog.buttons["Start"].isEnabled())

    def test_remote_stop_restart_use_one_yes_no_confirmation(self):
        profile = gui.remote_hosts.HostProfile("Lab", "user@host")
        with patch.object(gui.RemoteVMDialog, "refresh"):
            dialog = gui.RemoteVMDialog(None, profile, self.settings)
        self.addCleanup(self.dispose_widget, dialog)
        row = {"name": "v3r2-a02", "state": "running", "protected": False,
               "port": 2325, "addresses": ["0.0.0.0"], "service": {
                   "unit": "solstice-v3r2.service", "ActiveState": "active",
                   "UnitFileState": "enabled"}}
        for action, op in (("Stop…", "stop"), ("Restart…", "restart")):
            with self.subTest(action=action):
                dialog.display([row])
                with patch.object(gui, "yes", return_value=False) as confirm, \
                     patch.object(gui.remote_manager, "control_command") as command, \
                     patch.object(dialog, "terminal") as terminal:
                    dialog.action(action)
                    confirm.assert_called_once()
                    self.assertIn("PWRDWNSYS", confirm.call_args.args[1])
                    command.assert_not_called()
                    terminal.assert_not_called()
                with patch.object(gui, "yes", return_value=True) as confirm, \
                     patch.object(gui.QInputDialog, "getText") as typed, \
                     patch.object(gui.remote_manager, "control_command", return_value="reviewed-command") as command, \
                     patch.object(dialog, "terminal", return_value=False) as terminal:
                    dialog.action(action)
                    confirm.assert_called_once()
                    typed.assert_not_called()
                    command.assert_called_once_with(profile, row, op, shutdown_confirmed=True)
                    terminal.assert_called_once_with("reviewed-command")

    def test_yes_no_defaults_to_no(self):
        with patch.object(gui.QMessageBox, "question", return_value=gui.QMessageBox.StandardButton.No) as prompt:
            self.assertFalse(gui.yes(None, "Proceed?"))
            self.assertEqual(prompt.call_args.args[-1], gui.QMessageBox.StandardButton.No)
        with patch.object(gui.QMessageBox, "question", return_value=gui.QMessageBox.StandardButton.Yes):
            self.assertTrue(gui.yes(None, "Proceed?"))

    def test_dialog_preferences_defaults_opt_out_and_fail_closed(self):
        self.assertTrue(gui.prompt_enabled({}, "clone_vm"))
        for malformed in (None, [], "false", 0, {"clone_vm": "false"}, {"clone_vm": 0}):
            self.assertTrue(gui.prompt_enabled({"dialog_prompts": malformed}, "clone_vm"))
        with self.assertRaises(ValueError):
            gui.prompt_enabled({}, "force_stop")
        dialog = gui.DialogPreferences(None, {"clone_vm": False})
        self.addCleanup(self.dispose_widget, dialog)
        self.assertFalse(dialog.options["clone_vm"].isChecked())
        self.assertTrue(dialog.options["blank_tape"].isChecked())
        self.assertTrue(dialog.options["rename_vm"].isChecked())
        self.assertTrue(dialog.options["guest_shutdown_complete"].isChecked())
        self.assertNotIn("force_stop", dialog.values())
        # The reset action is a custom button; locate it by its text.
        next(b for b in dialog.buttons.buttons() if b.text() == "Restore defaults").click()
        self.assertTrue(all(dialog.values().values()))

    def test_optional_prompt_persistence_nested_dialog_and_safe_default(self):
        self.settings["dialog_prompts"] = {"clone_vm": False, "remove_build": False}
        core.save_settings(self.settings_path, self.settings)
        window = gui.Manager(self.settings_path)
        self.addCleanup(self.dispose_widget, window)
        child = gui.Form(window, "Nested dialog")
        self.addCleanup(self.dispose_widget, child)
        with patch.object(gui, "yes", return_value=False) as confirm:
            self.assertTrue(gui.optional_confirm(window, "clone_vm", "Clone?"))
            self.assertTrue(gui.optional_confirm(child, "remove_build", "Remove?"))
            confirm.assert_not_called()
            self.assertFalse(gui.optional_confirm(window, "blank_tape", "Create?"))
            confirm.assert_called_once_with(window, "Create?")
        self.assertFalse(core.load_settings(self.settings_path)["dialog_prompts"]["clone_vm"])

    def test_dialog_preferences_are_staged_until_settings_saved(self):
        window = gui.Manager(self.settings_path)
        self.addCleanup(self.dispose_widget, window)
        def exercise(outer_result, inner_result):
            def execute(dialog):
                if isinstance(dialog, gui.DialogPreferences):
                    dialog.options["clone_vm"].setChecked(False)
                    dialog.options["rename_vm"].setChecked(False)
                    dialog.options["guest_shutdown_complete"].setChecked(False)
                    return inner_result
                self.assertEqual(dialog.windowTitle(), "Application settings")
                next(b for b in dialog.findChildren(gui.QPushButton)
                     if b.text() == "Dialog preferences…").click()
                return outer_result
            with patch.object(gui.Form, "exec", execute):
                window.configure()
        accepted = gui.QDialog.DialogCode.Accepted
        rejected = gui.QDialog.DialogCode.Rejected
        exercise(rejected, accepted)
        self.assertTrue(gui.prompt_enabled(core.load_settings(self.settings_path), "clone_vm"))
        exercise(accepted, rejected)
        self.assertTrue(gui.prompt_enabled(core.load_settings(self.settings_path), "clone_vm"))
        exercise(accepted, accepted)
        self.assertFalse(gui.prompt_enabled(core.load_settings(self.settings_path), "clone_vm"))
        self.assertFalse(gui.prompt_enabled(core.load_settings(self.settings_path), "guest_shutdown_complete"))
        self.assertFalse(gui.prompt_enabled(core.load_settings(self.settings_path), "rename_vm"))

    def test_template_unprotection_still_requires_confirmation(self):
        self.settings["dialog_prompts"] = {"protect_vm": False}
        core.save_settings(self.settings_path, self.settings)
        window = gui.Manager(self.settings_path)
        self.addCleanup(self.dispose_widget, window)
        with patch.object(window, "need_vm", return_value=self.vm), \
             patch.object(core, "is_template", return_value=False), \
             patch.object(core, "set_template") as protect, \
             patch.object(gui, "yes", return_value=False) as confirm, \
             patch.object(window, "refresh"):
            window.template()
            protect.assert_called_once_with(self.vm, True)
            confirm.assert_not_called()
        with patch.object(window, "need_vm", return_value=self.vm), \
             patch.object(core, "is_template", return_value=True), \
             patch.object(core, "set_template") as protect, \
             patch.object(gui, "yes", return_value=False) as confirm:
            window.template()
            confirm.assert_called_once()
            protect.assert_not_called()

    def test_routine_result_opt_out_does_not_hide_safety_results_or_errors(self):
        self.settings["dialog_prompts"] = {"routine_results": False}
        core.save_settings(self.settings_path, self.settings)
        window = gui.Manager(self.settings_path)
        self.addCleanup(self.dispose_widget, window)
        with patch.object(gui.QMessageBox, "information") as info, \
             patch.object(gui.QMessageBox, "critical") as critical:
            window.default_job_result("Console", "Terminal PID 123")
            self.assertIn("Terminal PID 123", window.statusBar().currentMessage())
            info.assert_not_called()
            window.default_job_result("Force stop VM", "Stopped")
            info.assert_called_once_with(window, "Force stop VM", "Stopped")
            gui.error(window, "Failure")
            critical.assert_called_once_with(window, "Operation failed", "Failure")

    def test_rename_confirmation_and_completion_can_be_disabled_independently(self):
        window = gui.Manager(self.settings_path)
        self.addCleanup(self.dispose_widget, window)
        new_name = "renamed-vm"
        target = self.vm.parent / new_name
        with patch.object(window, "need_vm", return_value=self.vm), \
             patch.object(gui.QInputDialog, "getText", return_value=(new_name, True)) as entry, \
             patch.object(gui, "yes", return_value=False) as confirm, \
             patch.object(window, "job") as job, \
             patch.object(gui.vm_rename, "rename_vm", return_value=target) as rename, \
             patch.object(gui, "error") as failure, \
             patch.object(gui.QMessageBox, "information") as info:
            # Default: name entry, explicit confirmation, completion popup.
            window.rename_vm()
            confirm.assert_called_once()
            job.assert_not_called()
            confirm.return_value = True
            window.rename_vm()
            job.assert_called_once()
            self.assertEqual(job.call_args.args[0], "Rename VM")
            self.assertEqual(job.call_args.args[1](), target)
            rename.assert_called_once_with(self.vm, new_name, self.settings_path)
            window.default_job_result("Rename VM", target)
            info.assert_called_once_with(window, "Rename VM", str(target))

            # Opt out of both extra dialogs, not name entry or backend validation.
            window.settings["dialog_prompts"] = {"rename_vm": False}
            for mock in (entry, confirm, job, rename, info):
                mock.reset_mock()
            window.rename_vm()
            entry.assert_called_once()
            confirm.assert_not_called()
            job.assert_called_once()
            self.assertEqual(job.call_args.args[1](), target)
            rename.assert_called_once_with(self.vm, new_name, self.settings_path)
            window.default_job_result("Rename VM", target)
            info.assert_not_called()
            self.assertIn(str(target), window.statusBar().currentMessage())
            window.default_job_result("Clone", target)
            info.assert_called_once_with(window, "Clone", str(target))

            # Cancel or unchanged name never starts an operation.
            job.reset_mock()
            entry.return_value = (new_name, False)
            window.rename_vm()
            entry.return_value = (self.vm.name, True)
            window.rename_vm()
            job.assert_not_called()
            # A recorded process still prevents rename even with dialogs off.
            window.boot_processes[123] = (self.vm, None, None, None)
            window.rename_vm()
            failure.assert_called_once()
            job.assert_not_called()
            window.boot_processes.clear()

    def test_rename_errors_remain_visible_with_dialogs_disabled(self):
        self.settings["dialog_prompts"] = {"rename_vm": False}
        core.save_settings(self.settings_path, self.settings)
        window = gui.Manager(self.settings_path)
        self.addCleanup(self.dispose_widget, window)
        from PySide6.QtCore import QElapsedTimer
        with patch.object(window, "need_vm", return_value=self.vm), \
             patch.object(gui.QInputDialog, "getText", return_value=("existing-vm", True)), \
             patch.object(gui.vm_rename, "rename_vm", side_effect=ValueError("Destination already exists")), \
             patch.object(gui.QMessageBox, "critical") as critical, \
             patch.object(gui.QMessageBox, "information") as info:
            window.rename_vm()
            timer = QElapsedTimer()
            timer.start()
            while window.worker is not None and timer.elapsed() < 5000:
                self.app.processEvents()
            self.assertIsNone(window.worker)
            critical.assert_called_once_with(window, "Operation failed", "Destination already exists")
            info.assert_not_called()

    def test_guest_shutdown_notification_is_independent_and_success_only(self):
        window = gui.Manager(self.settings_path)
        self.addCleanup(self.dispose_widget, window)
        success = "Guest powered off and released its VM lock."
        with patch.object(window, "show_shutdown_notice") as notice, \
             patch.object(gui.QMessageBox, "information") as info:
            gui.guest_shutdown_result(window, self.vm, success)
            notice.assert_called_once_with(self.vm, success, True, False)
            notice.reset_mock()
            window.settings["dialog_prompts"] = {"guest_shutdown_complete": False}
            gui.guest_shutdown_result(window, self.vm, success)
            notice.assert_not_called()
            self.assertIn(self.vm.name, window.statusBar().currentMessage())
            self.assertIn(success, window.statusBar().currentMessage())
            for result in ("VM session changed; shutdown result unverified.",
                           "VM stopped, but guest power-off was not confirmed in the operator log.",
                           "Shutdown submitted; VM has not released its lock within the wait limit."):
                gui.guest_shutdown_result(window, self.vm, result)
                notice.assert_called_once_with(self.vm, result, False, False)
                notice.reset_mock()
            gui.guest_shutdown_result(window, self.vm, "Submission uncertain", failed=True)
            notice.assert_called_once_with(self.vm, "Submission uncertain", False, True)
            window.default_job_result("Force stop VM", "Stopped")
            info.assert_called_once_with(window, "Force stop VM", "Stopped")

    def test_shutdown_notice_is_modeless_and_names_target(self):
        window = gui.Manager(self.settings_path)
        self.addCleanup(self.dispose_widget, window)
        window.show_shutdown_notice(self.vm, "Guest stopped", True, False)
        dialog = next(d for d in window.findChildren(gui.QMessageBox)
                      if d.windowTitle() == "Guest shutdown result — " + self.vm.name)
        self.assertFalse(dialog.isModal())
        self.assertEqual(dialog.text(), "Guest stopped")
        dialog.close()

    def test_template_name_styling_keeps_state_separate(self):
        window = gui.Manager(self.settings_path)
        self.addCleanup(self.dispose_widget, window)
        window.rows = [(self.vm, "stopped", True, False, "V2R1", "D02", 8, 2323, "")]
        window.render()
        name = window.inventory.item(0, 0)
        self.assertEqual(name.text(), self.vm.name)
        self.assertTrue(name.font().italic())
        self.assertFalse(name.icon().isNull())
        self.assertIn("Protected template", name.toolTip())
        self.assertEqual(window.inventory.item(0, 1).text(), "Stopped")
        window.apply_appearance()
        self.assertTrue(name.font().italic())
        self.assertFalse(name.icon().isNull())
        window.rows = [(self.vm, "stopped", False, False, "V2R1", "D02", 8, 2323, "")]
        window.render()
        name = window.inventory.item(0, 0)
        self.assertFalse(name.font().italic())
        self.assertTrue(name.icon().isNull())
        self.assertEqual(window.inventory.item(0, 1).text(), "Stopped")

    def test_first_run_setup_cancel_and_finish(self):
        config = self.root / "fresh" / "settings.json"
        vmroot = self.root / "new-vms"
        media = self.root / "new-media"
        self.assertTrue(gui.setup_needed(config))
        wizard = gui.SetupWizard(config)
        self.addCleanup(self.dispose_widget, wizard)
        wizard.vmroot.setText(str(vmroot))
        wizard.mediaroot.setText(str(media))
        wizard.exe.setText(sys.executable)
        wizard.create_dirs.setChecked(True)
        wizard.reject()
        self.assertFalse(config.exists())
        self.assertFalse(vmroot.exists())
        self.assertFalse(media.exists())

        wizard = gui.SetupWizard(config)
        self.addCleanup(self.dispose_widget, wizard)
        wizard.vmroot.setText(str(vmroot))
        wizard.mediaroot.setText(str(media))
        wizard.exe.setText(sys.executable)
        wizard.create_dirs.setChecked(True)
        wizard.show()
        self.app.processEvents()
        for _ in range(4):
            wizard.next()
        self.assertIs(wizard.currentPage(), wizard.review_page)
        self.assertIn("Directories to create:", wizard.review_sections["save"].text())
        self.assertFalse(config.exists())
        self.assertFalse(vmroot.exists())
        wizard.button(gui.QWizard.WizardButton.FinishButton).click()
        self.assertEqual(wizard.result(), gui.QDialog.DialogCode.Accepted)
        saved = core.load_settings(config)
        self.assertEqual(saved["vm_root"], str(vmroot))
        self.assertEqual(saved["media_root"], str(media))
        self.assertTrue(vmroot.is_dir())
        self.assertTrue(media.is_dir())
        self.assertFalse(saved["terminal"]["auto_launch"])
        self.assertTrue(saved["confirm_ipl"])
        self.assertFalse(gui.setup_needed(config))

    @unittest.skipUnless(sys.platform.startswith("linux"), "managed updates are Linux-only")
    def test_setup_missing_executable_offers_build_and_review(self):
        config = self.root / "fresh-build" / "settings.json"
        with patch.object(core, "find_solstice", return_value=""), \
                patch.object(gui.updater, "active_executable", return_value=None):
            wizard = gui.SetupWizard(config)
            self.addCleanup(self.dispose_widget, wizard)
            wizard.vmroot.setText(str(self.root))
            wizard.mediaroot.setText(str(self.root))
            wizard.show()
            self.app.processEvents()
            wizard.next()
            wizard.next()
            self.assertTrue(wizard.build_now.isVisible())
            self.assertTrue(wizard.build_requested())
            self.assertIn("live build log", wizard.build_choice_hint.text())
            wizard.next()
            wizard.next()
            self.assertIn("Download and build after setup", wizard.review_sections["emulator"].text())
            self.assertFalse(config.exists())
            wizard.button(gui.QWizard.WizardButton.FinishButton).click()
            self.assertEqual(wizard.result(), gui.QDialog.DialogCode.Accepted)
            self.assertTrue(wizard.build_requested())
            settings = core.load_settings(config)
            self.assertTrue(settings["follow_upstream"])
            self.assertEqual(settings["solstice"], "")

    @unittest.skipUnless(sys.platform.startswith("linux"), "managed updates are Linux-only")
    def test_setup_can_defer_build_without_automatic_download(self):
        config = self.root / "deferred-build" / "settings.json"
        with patch.object(core, "find_solstice", return_value=""), \
                patch.object(gui.updater, "active_executable", return_value=None):
            wizard = gui.SetupWizard(config)
            self.addCleanup(self.dispose_widget, wizard)
            wizard.vmroot.setText(str(self.root))
            wizard.mediaroot.setText(str(self.root))
            wizard.defer_choice.setChecked(True)
            self.assertFalse(wizard.build_requested())
            settings = wizard.proposed_settings()
            self.assertFalse(settings["follow_upstream"])
            self.assertFalse(settings["auto_update"])
            wizard.accept()
            self.assertEqual(wizard.result(), gui.QDialog.DialogCode.Accepted)
            window = gui.Manager(config)
            self.addCleanup(self.dispose_widget, window)
            with patch.object(gui.updater, "update") as update:
                window.update_upstream()
                update.assert_not_called()
                self.assertIsNone(window.update_worker)

    @unittest.skipUnless(sys.platform.startswith("linux"), "managed updates are Linux-only")
    def test_setup_build_selection_switches_to_existing_executable(self):
        config = self.root / "fresh-existing" / "settings.json"
        with patch.object(core, "find_solstice", return_value=""), \
                patch.object(gui.updater, "active_executable", return_value=None):
            wizard = gui.SetupWizard(config)
            self.addCleanup(self.dispose_widget, wizard)
            self.assertTrue(wizard.build_requested())
            wizard.exe.setText(sys.executable)
            self.assertFalse(wizard.build_requested())
            self.assertTrue(wizard.existing_choice.isChecked())
            self.assertEqual(wizard.executable(), str(Path(sys.executable).resolve()))
            wizard.build_now.setChecked(True)
            self.assertTrue(wizard.build_requested())
            self.assertEqual(wizard.executable(), "")

    @unittest.skipUnless(sys.platform.startswith("linux"), "managed updates are Linux-only")
    def test_setup_build_explicitly_starts_updater_and_opens_log(self):
        window = self.creation_without_emulator()
        with patch.object(window, "check_build_prerequisites", return_value=True) as check, \
                patch.object(window, "update_upstream") as update, \
                patch.object(window, "open_update_logs") as logs:
            window.start_setup_build()
        check.assert_called_once()
        update.assert_called_once_with(force=True)
        logs.assert_called_once()

    @unittest.skipUnless(sys.platform.startswith("linux"), "managed builds are Linux-only")
    def test_setup_declined_prerequisites_never_starts_build(self):
        window = self.creation_without_emulator()
        window._create_after_build = True
        with patch.object(window, "check_build_prerequisites", return_value=False), \
                patch.object(window, "update_upstream") as update, \
                patch.object(window, "open_update_logs") as logs:
            window.start_setup_build()
        update.assert_not_called()
        logs.assert_not_called()
        self.assertFalse(window._create_after_build)
        self.assertIn("Build deferred", window.update_status.text())

    def test_prerequisites_dialog_requires_package_install_approval(self):
        report = gui.prerequisites.Report(("git", "rustc", "cargo"), ("Git missing",), True, True)
        ready = gui.prerequisites.Report((), ("Ready",), True, True)
        with patch.object(gui.QTimer, "singleShot"):
            dialog = gui.BuildPrerequisiteDialog(None, self.settings_path)
        self.addCleanup(self.dispose_widget, dialog)
        with patch.object(gui.prerequisites, "check", return_value=report):
            dialog.check()
            self.assertTrue(dialog.worker.wait(5000))
            self.app.processEvents()
        self.assertTrue(dialog.install_button.isEnabled())
        self.assertIn("sudo apt-get", dialog.output.toPlainText())
        with patch.object(gui, "yes", return_value=False), \
                patch.object(gui.prerequisites, "install") as install:
            dialog.install()
        install.assert_not_called()
        with patch.object(gui, "yes", return_value=True), \
                patch.object(gui.prerequisites, "install", return_value=ready) as install:
            dialog.install()
            self.assertTrue(dialog.worker.wait(5000))
            self.app.processEvents()
        install.assert_called_once()
        self.assertEqual(install.call_args.args[0], report.missing)
        self.assertEqual(dialog.result(), gui.QDialog.DialogCode.Accepted)

    def test_setup_appearance_cards_progress_and_optional_terminal_sections(self):
        prefs = gui.appearance.preferences(self.settings_path)
        prefs.setValue("appearance/theme", "IBM 5250 Amber")
        prefs.sync()
        wizard = gui.SetupWizard(self.settings_path)
        self.addCleanup(self.dispose_widget, wizard)
        self.assertEqual(wizard.setup_theme.name, "IBM 5250 Amber")
        self.assertEqual(len(wizard.pageIds()), 5)
        for index, page_id in enumerate(wizard.pageIds(), 1):
            page = wizard.page(page_id)
            self.assertEqual(page.findChild(gui.QLabel, "setupStep").text(),
                             f"STEP {index} OF 5")
            segments = page.findChildren(gui.QFrame, "setupSegment")
            self.assertEqual(len(segments), 5)
            self.assertEqual(sum(bool(s.property("active")) for s in segments), index)
            self.assertTrue(page.findChild(gui.QScrollArea).widgetResizable())
            self.assertTrue(page.findChildren(gui.QFrame, "setupCard"))
        self.assertEqual(len(wizard.paths_page.findChildren(gui.QFrame, "setupCard")), 2)
        self.assertTrue(wizard.terminal_fields.isHidden())
        self.assertTrue(wizard.tterm_fields.isHidden())
        wizard.terminal_mode.setCurrentIndex(1)
        self.assertFalse(wizard.terminal_fields.isHidden())
        self.assertTrue(wizard.tterm_fields.isHidden())
        wizard.terminal_mode.setCurrentIndex(2)
        self.assertFalse(wizard.tterm_fields.isHidden())
        self.assertTrue(wizard.terminal_fields.isHidden())
        wizard.terminal_mode.setCurrentIndex(3)
        self.assertFalse(wizard.em34xx_fields.isHidden())
        self.assertTrue(wizard.tterm_fields.isHidden())
        self.assertTrue(wizard.terminal_fields.isHidden())
        self.assertFalse(wizard.auto_terminal.isHidden())
        wizard.terminal_mode.setCurrentIndex(0)
        self.assertTrue(wizard.terminal_fields.isHidden())
        self.assertTrue(wizard.tterm_fields.isHidden())
        self.assertEqual(set(wizard.review_sections), {"storage", "emulator", "terminal", "save"})

    def test_console_settings_share_modes_and_preserve_inactive_clients(self):
        settings = dict(self.settings, terminal={"name": "Custom", "command": sys.executable + " {port}",
                                                 "auto_launch": True})
        panel = gui.ConsoleSettings(settings)
        self.addCleanup(self.dispose_widget, panel)
        self.assertEqual(panel.mode, "custom")
        self.assertFalse(panel.terminal_fields.isHidden())
        panel.terminal_mode.setCurrentIndex(3)
        panel.em34xx_exe.setText(sys.executable)
        panel.auto_terminal.setChecked(False)
        self.assertTrue(panel.terminal_fields.isHidden())
        self.assertTrue(panel.tterm_fields.isHidden())
        terminal, tterm, profiles = panel.configuration()
        self.assertEqual(terminal["mode"], "em34xx")
        self.assertFalse(tterm["enabled"])
        self.assertTrue(profiles["custom"]["auto_launch"])
        saved = dict(settings, terminal=terminal, tterm=tterm, terminal_profiles=profiles)
        other = gui.ConsoleSettings(saved)
        self.addCleanup(self.dispose_widget, other)
        other.terminal_mode.setCurrentIndex(1)
        self.assertEqual(other.terminal_name.text(), "Custom")
        self.assertTrue(other.auto_terminal.isChecked())
        other.terminal_mode.setCurrentIndex(0)
        terminal, tterm, profiles = other.configuration()
        self.assertFalse(terminal["auto_launch"])
        self.assertEqual(profiles["em34xx"]["command"], sys.executable)
        self.assertTrue(other.auto_terminal.isHidden())

    def test_application_settings_tabs_use_shared_console_editor(self):
        window = gui.Manager(self.settings_path)
        self.addCleanup(self.dispose_widget, window)
        original = self.settings_path.read_bytes()
        def execute(dialog):
            tabs = dialog.findChild(gui.QTabWidget)
            self.assertEqual([tabs.tabText(i) for i in range(tabs.count())],
                             ["General", "Emulator", "Console / Terminal", "Monitoring", "Preferences"])
            panel = dialog.findChild(gui.ConsoleSettings)
            self.assertIsNotNone(panel)
            panel.terminal_mode.setCurrentIndex(3)
            panel.em34xx_exe.setText(sys.executable)
            panel.auto_terminal.setChecked(True)
            return gui.QDialog.DialogCode.Rejected
        with patch.object(gui.Form, "exec", execute):
            window.configure()
        self.assertEqual(self.settings_path.read_bytes(), original)

    def test_control_panel_preferences_save_and_reopen(self):
        window = gui.Manager(self.settings_path)
        self.addCleanup(self.dispose_widget, window)
        labels = {
            "Launch external graphical control panel at IPL": False,
            "Automatically attach embedded control panel": True,
            "Switch to Control Panel tab after IPL": True,
        }
        def read_and_set(dialog, expected, accept):
            fields = {field.text(): field for field in dialog.findChildren(gui.QCheckBox)
                      if field.text() in expected}
            self.assertEqual({name: field.isChecked() for name, field in fields.items()}, expected)
            for name, field in fields.items():
                field.setChecked(not expected[name])
            return gui.QDialog.DialogCode.Accepted if accept else gui.QDialog.DialogCode.Rejected
        with patch.object(gui.Form, "exec", lambda dialog: read_and_set(dialog, labels, True)):
            window.configure()
        changed = {key: not val for key, val in core.CONTROL_PANEL_DEFAULTS.items()}
        self.assertEqual(core.load_settings(self.settings_path)["control_panel"], changed)
        with patch.object(gui.Form, "exec", lambda dialog: read_and_set(
                dialog, {label: not val for label, val in labels.items()}, False)):
            window.configure()
        self.assertEqual(core.load_settings(self.settings_path)["control_panel"], changed)

    def test_setup_rejects_invalid_paths_commands_and_concurrent_settings(self):
        wizard = gui.SetupWizard(self.settings_path)
        self.addCleanup(self.dispose_widget, wizard)
        original = self.settings_path.read_bytes()
        self.assertFalse(gui.setup_needed(self.settings_path))
        wizard.vmroot.setText(str(self.root / "missing"))
        with self.assertRaises(ValueError):
            wizard.directories()
        wizard.vmroot.setText(str(self.root))
        wizard.exe.setText(str(self.root / "missing-executable"))
        with self.assertRaises(ValueError):
            wizard.executable()
        wizard.exe.setText(sys.executable)
        wizard.terminal_mode.setCurrentIndex(1)
        wizard.terminal_cmd.setText("client --bad {invalid}")
        with self.assertRaises(ValueError):
            wizard.terminal_settings()
        wizard.terminal_mode.setCurrentIndex(0)
        self.assertEqual(self.settings_path.read_bytes(), original)
        self.settings_path.write_bytes(original + b" ")
        with patch.object(gui, "error") as error:
            wizard.accept()
            error.assert_called_once()
        self.assertEqual(self.settings_path.read_bytes(), original + b" ")
        self.assertNotEqual(wizard.result(), gui.QDialog.DialogCode.Accepted)

    def test_setup_rerun_preserves_shared_settings_and_configures_managed_tterm_read_only(self):
        self.settings["sessions"] = [{"vm": str(self.vm), "started": "2026-11-26T12:00:00"}]
        self.settings["builds"] = {"other": "/example/build"}
        core.save_settings(self.settings_path, self.settings)
        db_path = self.root / "tterm.db"
        with sqlite3.connect(db_path) as db:
            db.executescript("""
                CREATE TABLE keymap (id INTEGER PRIMARY KEY, name TEXT, emulation TEXT, prop TEXT);
                CREATE TABLE profile (name TEXT, emul TEXT, comms TEXT, emul_prop TEXT, keymap_id INTEGER);
            """)
            db.execute("INSERT INTO keymap VALUES (?, ?, ?, ?)",
                       (1, "Keyboard", "ibm5250", json.dumps({"ibm5250": {"Keys": [1]}})))
            db.execute("INSERT INTO profile VALUES (?, ?, ?, ?, ?)",
                       ("Source", "ibm5250", "telnet",
                        json.dumps({"ibm5250": {"IBM 5250 Mode": "54"}}), 1))
            db.execute("INSERT INTO profile VALUES (?, ?, ?, ?, ?)",
                       ("Wrong model", "ibm5250", "telnet",
                        json.dumps({"ibm5250": {"IBM 5250 Mode": "1"}}), 1))
        before = db_path.read_bytes()
        wizard = gui.SetupWizard(self.settings_path)
        self.addCleanup(self.dispose_widget, wizard)
        wizard.terminal_mode.setCurrentIndex(2)
        wizard.tterm_db.setText(str(db_path))
        wizard.load_profiles()
        self.assertEqual(wizard.tterm_template.count(), 1)
        self.assertEqual(wizard.tterm_template.currentText(), "Source")
        wizard.auto_terminal.setChecked(True)
        with patch.object(core, "is_executable", return_value=True):
            wizard.accept()
        self.assertEqual(wizard.result(), gui.QDialog.DialogCode.Accepted)
        saved = core.load_settings(self.settings_path)
        self.assertTrue(saved["tterm"]["enabled"])
        self.assertEqual(saved["tterm"]["template"], "Source")
        self.assertTrue(saved["terminal"]["auto_launch"])
        self.assertIn("{port}", saved["terminal"]["command"])
        self.assertEqual(saved["sessions"], self.settings["sessions"])
        self.assertEqual(saved["builds"], self.settings["builds"])
        self.assertEqual(db_path.read_bytes(), before)
        self.assertEqual(list(self.root.glob("tterm.db.backup-*")), [])

        panel = gui.ConsoleSettings(saved)
        self.addCleanup(self.dispose_widget, panel)
        self.assertEqual(panel.mode, "tterm")
        original_command = panel.tterm_command.text()
        panel.terminal_mode.setCurrentIndex(3)
        panel.em34xx_exe.setText(sys.executable)
        panel.auto_terminal.setChecked(False)
        terminal, tterm, profiles = panel.configuration()
        self.assertFalse(tterm["enabled"])
        reopened = gui.ConsoleSettings(dict(saved, terminal=terminal, tterm=tterm,
                                            terminal_profiles=profiles))
        self.addCleanup(self.dispose_widget, reopened)
        reopened.terminal_mode.setCurrentIndex(2)
        self.assertEqual(reopened.tterm_command.text(), original_command)
        self.assertEqual(reopened.tterm_db.text(), str(db_path))
        self.assertEqual(reopened.tterm_template.currentText(), "Source")
        self.assertTrue(reopened.auto_terminal.isChecked())
        with patch.object(core, "is_executable", return_value=True):
            terminal, tterm, profiles = reopened.configuration()
        self.assertTrue(tterm["enabled"])
        self.assertTrue(terminal["auto_launch"])
        self.assertEqual(profiles["em34xx"]["command"], sys.executable)
        self.assertEqual(db_path.read_bytes(), before)

    def test_focus_preview_uses_selected_vm_and_no_duplicate_on_success(self):
        window = gui.Manager(self.settings_path)
        self.addCleanup(self.dispose_widget, window)
        window.preview_vm = self.vm
        with patch.object(gui.media, "machine_state", return_value="running"), \
             patch.object(window, "job") as job, patch.object(gui, "yes") as confirm, \
             patch.object(gui.console_focus, "focus", return_value=(True, "Activation requested")) as focus:
            window.focus_console()
            label, action, callback = job.call_args.args
            self.assertEqual(label, "Focus console")
            callback(action())
            self.assertEqual(focus.call_args.args[0], self.vm)
            confirm.assert_not_called()
            self.assertEqual(job.call_count, 1)

    def test_live_preview_is_read_only_and_clears_on_stop_or_disable(self):
        window = gui.Manager(self.settings_path)
        self.addCleanup(self.dispose_widget, window)
        session = self.vm / "sessions/run"
        session.mkdir(parents=True)
        (session.parent / "current").symlink_to(session)
        capture = (session, 24, 80, ("AS/400 Main Menu",) + ("",) * 23)
        self.assertTrue(window.preview_panel.isHidden())
        self.assertEqual(window.preview_timer.interval(), 10000)
        with patch.object(gui.media, "machine_state", return_value="running"), \
             patch.object(gui.guest, "capture_preview", return_value=capture) as read:
            window.poll_preview()
            self.finish_preview_worker(window)
            self.assertFalse(window.preview_panel.isHidden())
            self.assertEqual(window.thumbnail.capture, capture)
            self.assertTrue(window.preview_enlarge.isEnabled())
            read.assert_called_once_with(self.vm)
            window.appearance_prefs.setValue("preview/enabled", False)
            window.poll_preview()
            self.assertTrue(window.preview_panel.isHidden())
            self.assertIsNone(window.thumbnail.capture)
            window.appearance_prefs.setValue("preview/enabled", True)
            window.poll_preview()
            self.finish_preview_worker(window)
        window.poll_preview()
        self.assertTrue(window.preview_panel.isHidden())
        self.assertIsNone(window.thumbnail.capture)

    def test_preview_stale_result_does_not_leak_between_selections(self):
        from threading import Event
        window = gui.Manager(self.settings_path)
        self.addCleanup(self.dispose_widget, window)
        session = self.vm / "sessions/run"
        session.mkdir(parents=True)
        (session.parent / "current").symlink_to(session)
        capture = (session, 24, 80, ("private VM A",) + ("",) * 23)
        release = Event()
        def slow_read(vm):
            release.wait(3)
            return capture
        with patch.object(gui.media, "machine_state", return_value="running"), \
             patch.object(gui.guest, "capture_preview", side_effect=slow_read):
            try:
                window.poll_preview()
                self.assertIsNotNone(window.preview_worker)
                window.inventory.clearSelection()
                self.assertIsNone(window.preview_vm)
            finally:
                release.set()
            self.finish_preview_worker(window)
            self.assertTrue(window.preview_panel.isHidden())
            self.assertIsNone(window.thumbnail.capture)

    def test_busy_banner_tracks_progress_and_clears_after_success_or_error(self):
        from PySide6.QtCore import QElapsedTimer
        from threading import Event
        window = gui.Manager(self.settings_path)
        self.addCleanup(self.dispose_widget, window)
        for fail in (False, True):
            release = Event()
            def work(progress):
                progress("Copying 42%")
                release.wait(3)
                if fail:
                    raise ValueError("transfer failed")
                return "done"
            with patch.object(gui, "error") as error, patch.object(gui.QMessageBox, "information"):
                try:
                    window.job("SSH import", work, report_progress=True)
                    self.assertFalse(window.busy_banner.isHidden())
                    self.assertIn("SSH import", window.busy_title.text())
                    self.assertTrue(window.busy_banner.isEnabled())
                    self.assertFalse(window.controls.isEnabled())
                    self.assertFalse(window.toolbar.isEnabled())
                    timer = QElapsedTimer()
                    timer.start()
                    while "42%" not in window.busy_detail.text() and timer.elapsed() < 2000:
                        self.app.processEvents()
                    self.assertIn("42%", window.busy_detail.text())
                    self.assertIn("42%", window.statusBar().currentMessage())
                    window.poll_preview()
                    self.assertIsNone(window.preview_worker)
                finally:
                    release.set()
                timer = QElapsedTimer()
                timer.start()
                while window.worker is not None and timer.elapsed() < 5000:
                    self.app.processEvents()
                if window.worker is not None:
                    window.worker.wait()
                    self.app.processEvents()
                self.assertIsNone(window.worker)
                self.assertTrue(window.busy_banner.isHidden())
                self.assertTrue(window.controls.isEnabled())
                self.assertTrue(window.toolbar.isEnabled())
                self.assertEqual(error.call_count, int(fail))

    def test_shutdown_preview_and_confirm_uses_progress_worker(self):
        from test_solstice_guest import menu
        from PySide6.QtCore import QElapsedTimer
        window = gui.Manager(self.settings_path)
        self.addCleanup(self.dispose_widget, window)
        target = gui.guest.Target(self.vm, self.vm / "sessions/run", "127.0.0.1", 12345, 2323, "IBM-3179-2")
        preview = gui.guest.Preview(target, gui.guest.decode_repaint(menu()), 1)
        called = []
        def shutdown(proposed, progress):
            called.append(proposed)
            progress(gui.guest.SHUTDOWN_SUBMITTED)
            return "Guest powered off and released its VM lock."
        with patch.object(gui.guest, "inspect", return_value=preview), \
             patch.object(gui.guest, "shutdown", side_effect=shutdown), \
             patch.object(gui.Form, "run", return_value=True), \
             patch.object(gui, "yes", return_value=True), \
             patch.object(window, "show_shutdown_notice") as completed, \
             patch.object(gui, "error", side_effect=lambda parent, exc: self.fail(str(exc))) as failure:
            window.shutdown_guest()
            timer = QElapsedTimer()
            timer.start()
            while (window.worker is not None or window.shutdown_workers) and timer.elapsed() < 5000:
                self.app.processEvents()
            self.assertIsNone(window.worker)
            self.assertFalse(window.shutdown_workers)
            failure.assert_not_called()
            completed.assert_called_once_with(self.vm, "Guest powered off and released its VM lock.", True, False)
            self.assertEqual(called, [preview])

    def test_shutdown_workers_isolate_vms_and_general_jobs(self):
        from threading import Event
        from PySide6.QtCore import QElapsedTimer
        from PySide6.QtGui import QCloseEvent
        from test_solstice_guest import menu
        other = self.root / "other-vm"
        other.mkdir()
        (other / "storage").mkdir()
        (other / "chassis.toml").write_text(hw.chassis("D02", 8, ["6103-030"], "6341-001", "3179-2", 2324))
        states = {self.vm: "running", other: "running"}
        submit = {vm: Event() for vm in states}
        release = {vm: Event() for vm in states}
        general_release = Event()
        success = "Guest powered off and released its VM lock."

        def preview(vm):
            target = gui.guest.Target(vm, vm / "sessions/run", "127.0.0.1", 12345,
                                      2323 if vm == self.vm else 2324, "IBM-3179-2")
            return gui.guest.Preview(target, gui.guest.decode_repaint(menu()), 1)

        def shutdown(proposed, progress):
            vm = proposed.target.vm
            if not submit[vm].wait(5):
                raise RuntimeError("Test did not release submission")
            progress(gui.guest.SHUTDOWN_SUBMITTED)
            if not release[vm].wait(5):
                raise RuntimeError("Test did not release shutdown")
            states[vm] = "stopped"
            return success

        def until(predicate):
            timer = QElapsedTimer()
            timer.start()
            while not predicate() and timer.elapsed() < 5000:
                self.app.processEvents()
                gui.time.sleep(0.001)
            self.assertTrue(predicate())

        with patch.object(gui.media, "machine_state", side_effect=lambda vm: states.get(vm, "stopped")), \
             patch.object(gui.guest, "shutdown", side_effect=shutdown):
            window = gui.Manager(self.settings_path)
            self.addCleanup(self.dispose_widget, window)
            def select(vm):
                for row in range(window.inventory.rowCount()):
                    if window.inventory.item(row, 0).data(gui.Qt.ItemDataRole.UserRole) == str(vm):
                        window.inventory.selectRow(row)
                        self.assertEqual(window.selected(), vm)
                        return
                self.fail("VM not visible")

            with patch.object(window, "show_shutdown_notice") as notice:
                try:
                    select(self.vm)
                    window.start_shutdown(preview(self.vm))
                    self.assertIsNone(window.worker)
                    self.assertTrue(window.controls.isEnabled())
                    self.assertTrue(window.toolbar.isEnabled())
                    self.assertTrue(window.busy_banner.isHidden())
                    self.assertEqual(window.inventory.item(window.inventory.currentRow(), 1).text(), "Shutting down")
                    self.assertFalse(window.actions["Shutdown"].isEnabled())
                    self.assertFalse(window.actions["Console"].isEnabled())
                    self.assertFalse(window.actions["Force Stop"].isEnabled())
                    self.assertFalse(window.actions["Hardware"].isEnabled())
                    self.assertFalse(window.media_panel.isEnabled())
                    self.assertTrue(window.actions["Notes"].isEnabled())
                    self.assertTrue(window.actions["Log"].isEnabled())
                    self.assertEqual(window.need_vm(allow_shutdown=True), self.vm)
                    with self.assertRaises(ValueError):
                        window.need_vm()
                    with self.assertRaises(ValueError):
                        window.start_shutdown(preview(self.vm))
                    event = QCloseEvent()
                    window.closeEvent(event)
                    self.assertFalse(event.isAccepted())
                    submit[self.vm].set()
                    until(lambda: window.shutdown_submitted(self.vm))
                    self.assertTrue(window.actions["Console"].isEnabled())
                    self.assertEqual(window.need_vm(after_submission=True), self.vm)

                    select(other)
                    self.assertTrue(window.actions["Shutdown"].isEnabled())
                    self.assertTrue(window.actions["Hardware"].isEnabled())
                    self.assertTrue(window.media_panel.isEnabled())
                    self.assertEqual(window.need_vm(), other)
                    window.start_shutdown(preview(other))
                    submit[other].set()
                    until(lambda: window.shutdown_submitted(other))
                    self.assertEqual(len(window.shutdown_workers), 2)

                    completed = []
                    def general():
                        if not general_release.wait(5):
                            raise RuntimeError("General job was not released")
                        return "other management operation"
                    window.job("Test general job", general, completed.append)
                    release[self.vm].set()
                    until(lambda: window.shutdown_workers[self.vm].isFinished())
                    self.assertIsNotNone(window.worker)
                    self.assertTrue(window.shutdown_pending(self.vm))
                    notice.assert_not_called()
                    general_release.set()
                    until(lambda: window.worker is None and not window.shutdown_pending(self.vm))
                    self.assertEqual(completed, ["other management operation"])
                    self.assertTrue(window.shutdown_pending(other))
                    self.assertEqual(window.selected(), other)
                    notice.assert_called_once_with(self.vm, success, True, False)
                    select(self.vm)
                    self.assertTrue(window.actions["IPL"].isEnabled())
                    self.assertTrue(window.actions["Hardware"].isEnabled())
                    self.assertTrue(window.media_panel.isEnabled())
                    self.assertFalse(window.shutdown_pending(self.vm))
                    release[other].set()
                    until(lambda: not window.shutdown_workers)
                    self.assertEqual(window.selected(), self.vm)
                    self.assertEqual(notice.call_count, 2)
                    notice.assert_called_with(other, success, True, False)
                finally:
                    for event in [*submit.values(), *release.values(), general_release]:
                        event.set()
                    if window.worker is not None:
                        window.worker.wait(5000)
                    for worker in list(window.shutdown_workers.values()):
                        worker.wait(5000)
                    self.app.processEvents()
                    window.drain_shutdowns()

    def test_shutdown_refuses_signon_with_or_without_attached_console(self):
        from test_solstice_guest import menu
        window = gui.Manager(self.settings_path)
        self.addCleanup(self.dispose_widget, window)
        target = gui.guest.Target(self.vm, self.vm / "sessions/run", "127.0.0.1", 12345, 2323, "IBM-3179-2")
        for screen, clients in [(menu(title="Sign On"), 0), (menu(title="Sign On"), 1)]:
            preview = gui.guest.Preview(target, gui.guest.decode_repaint(screen), clients)
            with patch.object(gui.Form, "run", return_value=True), patch.object(window, "start_shutdown") as start:
                window.review_shutdown(preview)
                start.assert_not_called()

    def test_import_dialog_prefills_metadata_and_plans_ports(self):
        import solstice_lineage as lineage
        source = self.root / "source"
        source.mkdir()
        (source / "storage").mkdir()
        (source / "chassis.toml").write_text(self.chassis.read_text())
        config = core.read_chassis(source)
        for unit in config["disk_unit"].values():
            (source / unit["image"]).write_bytes(b"disk")
        lineage.set_target_release(source, "V2R1M0")
        with patch.object(core, "port_is_available", return_value=True):
            d = gui.ImportDialog(None, self.root, source)
            self.addCleanup(self.dispose_widget, d)
            self.assertEqual(d.name.text(), "source-2")
            self.assertNotEqual(d.port.value(), 2323)
            d.name.setText("imported")
            plan = d.plan()
            self.assertEqual(plan.target, self.root / "imported")
            self.assertEqual(plan.release, "V2R1M0")
            self.assertEqual(plan.model, "D02")
        self.assertFalse((self.root / "imported").exists())

    def test_remote_browser_requires_stopped_vm_and_invalidates_selection(self):
        prefs = gui.appearance.preferences(self.settings_path)
        prefs.setValue("import/ssh_host", "user@archive-server.example")
        d = gui.RemoteBrowseDialog(None, prefs)
        self.addCleanup(self.dispose_widget, d)
        self.assertEqual(d.connection().host, "user@archive-server.example")
        self.assertEqual(d.directory.text(), "~/solstice-vms")
        ok = d.buttons.button(gui.QDialogButtonBox.StandardButton.Ok)
        self.assertFalse(ok.isEnabled())
        d.vms.addItem("running VM", ["running", "/vms/running", "running or unavailable"])
        self.assertFalse(ok.isEnabled())
        d.vms.addItem("stopped VM", ["stopped", "/vms/stopped", "stopped"])
        d.vms.setCurrentIndex(1)
        self.assertTrue(ok.isEnabled())
        d.host.setText("other")
        self.assertEqual(d.vms.count(), 0)
        self.assertFalse(ok.isEnabled())

    def test_remote_browser_defaults_to_active_and_can_show_archive(self):
        prefs = gui.appearance.preferences(self.settings_path)
        d = gui.RemoteBrowseDialog(None, prefs)
        self.addCleanup(self.dispose_widget, d)
        d.remote_rows = [
            ["active", "/vms/active", "stopped", False],
            ["archived", "/vms/archived", "stopped", True],
            ["running", "/vms/running", "running or unavailable", False],
        ]
        d.render_vms()
        self.assertFalse(d.include_archived.isChecked())
        self.assertEqual(d.vms.count(), 2)
        self.assertIn("1 archived hidden", d.status.text())
        d.include_archived.setChecked(True)
        self.assertEqual(d.vms.count(), 3)
        self.assertIn("Archived", d.vms.itemText(1))
        d.vms.setCurrentIndex(1)
        self.assertTrue(d.buttons.button(gui.QDialogButtonBox.StandardButton.Ok).isEnabled())
        d.include_archived.setChecked(False)
        self.assertEqual(d.vms.count(), 2)
        self.assertNotEqual(d.vms.currentData()[0], "archived")
        d.remote_rows = [["unknown", "/vms/unknown", "stopped", None]]
        d.archive_warning = "Remote archive status unavailable"
        d.render_vms()
        self.assertIn("Archive unknown", d.vms.itemText(0))
        self.assertIn("Remote archive status unavailable", d.status.text())

    def test_remote_import_review_passes_progress_to_real_manager_worker(self):
        from PySide6.QtCore import QElapsedTimer
        from unittest.mock import Mock
        window = gui.Manager(self.settings_path)
        self.addCleanup(self.dispose_widget, window)
        connection = gui.remote_import.Connection("user@archive-server.example")
        source = Path("/remote/v2r1")
        target = self.root / "imported"
        snapshot = {"path": str(source)}
        plan = gui.vm_import.Plan(source, target, (1, 2), b"", (), "D02", "V2R1", False, "")
        dialog = Mock()
        dialog.run.return_value = True
        dialog.plan.return_value = plan
        received = []
        def transfer(conn, snap, proposed, progress):
            received.append((conn, snap, proposed))
            progress("Test transfer progress")
            return target
        with patch.object(gui, "ImportDialog", return_value=dialog), \
             patch.object(gui, "yes", return_value=True), \
             patch.object(gui.remote_import, "import_remote", side_effect=transfer), \
             patch.object(window, "import_finished") as completed, \
             patch.object(gui, "error") as failure:
            window.review_import(source, snapshot, connection)
            timer = QElapsedTimer()
            timer.start()
            while window.worker is not None and timer.elapsed() < 5000:
                self.app.processEvents()
            if window.worker is not None:
                window.worker.wait()
                self.app.processEvents()
            self.assertIsNone(window.worker)
            failure.assert_not_called()
            completed.assert_called_once_with(target)
            self.assertEqual(received, [(connection, snapshot, plan)])

    def test_hardware_work_uses_plain_worker(self):
        from PySide6.QtCore import QElapsedTimer
        from unittest.mock import Mock
        dialog = gui.HardwareDialog(None, self.vm, sys.executable, self.root)
        self.addCleanup(self.dispose_widget, dialog)
        completed = Mock()
        with patch.object(gui, "error") as failure:
            dialog.work(lambda: "validated", completed)
            timer = QElapsedTimer()
            timer.start()
            while dialog.worker is not None and timer.elapsed() < 5000:
                self.app.processEvents()
            if dialog.worker is not None:
                dialog.worker.wait()
                self.app.processEvents()
            self.assertIsNone(dialog.worker)
            failure.assert_not_called()
            completed.assert_called_once_with("validated")

    def test_import_browse_cancel_does_not_create_vm(self):
        window = gui.Manager(self.settings_path)
        self.addCleanup(self.dispose_widget, window)
        with patch.object(gui.QInputDialog, "getItem", return_value=("Local directory", True)), \
             patch.object(gui.QFileDialog, "getExistingDirectory", return_value=""), patch.object(window, "job") as job:
            window.import_vm()
            job.assert_not_called()
        self.assertIn("Import VM", window.actions)

    def test_inventory_and_filter(self):
        window = gui.Manager(self.settings_path)
        self.addCleanup(self.dispose_widget, window)
        self.assertEqual(window.inventory.rowCount(), 1)
        self.assertEqual(window.selected(), self.vm)
        window.search.setText("does-not-exist")
        self.assertEqual(window.inventory.rowCount(), 0)
        window.search.clear()
        self.assertEqual(window.inventory.rowCount(), 1)
        window.filter.setCurrentText("Templates")
        self.assertEqual(window.inventory.rowCount(), 0)

    def test_last_ipl_column_sorts_by_recorded_start(self):
        second = self.root / "older"
        second.mkdir()
        (second / "chassis.toml").write_text(self.chassis.read_text())
        third = self.root / "unrecorded"
        third.mkdir()
        (third / "chassis.toml").write_text(self.chassis.read_text())
        self.settings["sessions"] = [
            {"vm": str(self.vm.resolve()), "started": "2026-11-26T13:10:00"},
            {"vm": str(second.resolve()), "started": "2026-11-20T09:00:00"},
            {"vm": str(self.vm.resolve()), "started": "2026-11-01T13:10:00"},
            {"vm": str(third.resolve()), "started": "bad timestamp"},
        ]
        core.save_settings(self.settings_path, self.settings)
        gui.appearance.preferences(self.settings_path).setValue("appearance/theme", "IBM 5250 Color")
        window = gui.Manager(self.settings_path)
        self.addCleanup(self.dispose_widget, window)
        self.assertEqual(window.theme.name, "IBM 5250 Color")
        self.assertEqual(window.inventory.rowCount(), 3)
        for row in range(3):
            for column in range(window.inventory.columnCount()):
                self.assertIsNotNone(window.inventory.item(row, column))
        col = gui.LAST_IPL_COLUMN
        self.assertEqual(window.inventory.item(0, col).foreground().color().name(), window.theme.muted)
        self.assertEqual(window.theme.inventory_color(100, "stopped"), window.theme.text)
        self.assertEqual(window.inventory.horizontalHeaderItem(col).text(), "Last IPL")
        window.inventory.sortItems(col, gui.Qt.SortOrder.DescendingOrder)
        self.assertEqual([window.inventory.item(i, 0).text() for i in range(3)],
                         [self.vm.name, second.name, third.name])
        self.assertEqual(window.inventory.item(0, col).text(), "2026-11-26 13:10:00")
        self.assertEqual(window.inventory.item(2, col).text(), "—")
        window.inventory.selectRow(0)
        self.assertIn("Last IPL start: 2026-11-26 13:10:00",
                      window.pages["Overview"].toPlainText())
        window.refresh()
        self.assertEqual(window.inventory.rowCount(), 3)
        self.assertEqual(window.inventory.item(0, 0).text(), self.vm.name)
        self.assertEqual(window.selected(), self.vm)

    def test_host_cpu_column_sort_and_monitor_opt_in(self):
        window = gui.Manager(self.settings_path)
        self.addCleanup(self.dispose_widget, window)
        self.assertFalse(window.activity_timer.isActive())
        self.assertTrue(window.inventory.isColumnHidden(gui.HOST_CPU_COLUMN))
        self.assertEqual(window.inventory.item(0, gui.HOST_CPU_COLUMN).text(), "—")
        self.assertTrue(gui.CpuItem(9) < gui.CpuItem(100))
        self.assertTrue(gui.CpuItem() < gui.CpuItem(0))
        if sys.platform.startswith("linux"):
            window.appearance_prefs.setValue("activity/enabled", True)
            window.configure_activity_timer()
            self.assertTrue(window.activity_timer.isActive())
            window.appearance_prefs.setValue("activity/enabled", False)
            window.configure_activity_timer()
            self.assertFalse(window.activity_timer.isActive())
        self.assertEqual(window.selected(), self.vm)

    def test_manager_fits_short_screen_with_preview_and_large_detail_tabs(self):
        from PySide6.QtCore import QRect
        window = gui.Manager(self.settings_path)
        self.addCleanup(self.dispose_widget, window)
        window.theme_actions["IBM 5250 Color"].trigger()
        window.show()
        self.app.processEvents()
        window.preview_vm = self.vm
        window.preview_panel.show()
        window.preview_status.setText("Captured 24 × 80")
        area = QRect(0, 0, 1280, 720)
        for page, content in ((window.activity_page, window.activity_panel),
                              (window.media_page, window.media_holder),
                              (window.logs_page, window.live_logs),
                              (window.printer_page, window.printer_output)):
            window.tabs.setCurrentWidget(page)
            window.resize(1280, 900)
            self.app.processEvents()
            window.fit_to_screen(area)
            self.app.processEvents()
            self.assertLessEqual(window.frameGeometry().height(), area.height())
            self.assertIs(page.widget(), content)
            self.assertTrue(page.widgetResizable())
            self.assertGreater(page.viewport().height(), 0)
            self.assertTrue(window.preview_panel.isHidden())
        self.assertFalse(window.preview_panel.isVisible())

    def test_v2_compact_layout_preserves_legacy_preferences_and_actions(self):
        prefs = gui.appearance.preferences(self.settings_path)
        prefs.setValue("inventory/hidden_columns", "ram")
        original = self.settings_path.read_bytes()
        window = gui.Manager(self.settings_path)
        self.addCleanup(self.dispose_widget, window)
        self.assertEqual([key for key, action in window.column_actions.items()
                          if action.isChecked()], ["vm", "state", "target_os"])
        self.assertEqual(window.selected(), self.vm)
        self.assertIs(window.tabs.currentWidget(), window.overview_page)
        self.assertEqual(window.overview_page.indexOf(window.preview_panel), 1)
        self.assertIn("Target release", window.pages["Overview"].toPlainText())
        self.assertIn("1 active", window.compact_summary.text())
        window.reset_columns()
        self.assertFalse(window.inventory.isColumnHidden(4))
        window.compact_columns()
        self.assertTrue(window.inventory.isColumnHidden(4))
        self.assertEqual(prefs.value("inventory/hidden_columns"), "ram")
        self.assertTrue(all(key in window.actions for _, _, key in window.task_entries()))
        window.show()
        self.app.processEvents()
        self.assertFalse(window.build_panel.isVisible())
        size = window.size()
        window.build_panel_toggle.trigger()
        self.app.processEvents()
        self.assertTrue(window.build_panel.isVisible())
        self.assertEqual(window.size(), size)
        self.assertFalse(window.build_paths.isVisible())
        self.assertEqual(window.default_identity.text(), "Same as selected")
        window.build_paths_toggle.setChecked(True)
        self.app.processEvents()
        self.assertTrue(window.build_paths.isVisible())
        self.assertIn(sys.executable, window.build_path_report.toPlainText())
        window.copy_build_path()
        self.assertEqual(self.app.clipboard().text(), sys.executable)
        self.assertEqual(window.size(), size)
        self.assertLessEqual(window.build_panel.width(), 460)
        window.build_panel_toggle.trigger()
        self.assertFalse(window.build_panel.isVisible())
        window.close()
        self.assertEqual(original, self.settings_path.read_bytes())
        self.assertIsNotNone(prefs.value("window/v2/splitter"))

    def test_v2_build_identity_and_status_do_not_expose_long_paths(self):
        window = gui.Manager(self.settings_path)
        self.addCleanup(self.dispose_widget, window)
        root = gui.updater.root_for(self.settings_path)
        executable = root / "revisions" / ("a" * 40 + "-" + "b" * 12) / "crates/target/release/solstice"
        window.settings["solstice"] = str(executable)
        window.update_build_label()
        self.assertIn("Managed upstream · aaaaaaaa", window.build_identity.text())
        self.assertNotIn(str(root), window.build_identity.text())
        self.assertEqual(window.default_identity.text(), "Same as selected")
        self.assertEqual(window.build_path_report.toPlainText().count(str(executable)), 1)
        self.assertEqual(window.update_progress.maximum(), 0)
        self.assertLessEqual(window.update_progress.width(), 90)
        self.assertTrue(window.quick_build_log.isHidden())
        window.settings["builds"]["Custom"] = sys.executable
        window.builds.addItem("Custom")
        window.builds.setCurrentText("Custom")
        self.assertEqual(window.build_identity.text(), "Custom")
        self.assertIn("Managed upstream", window.default_identity.text())
        self.assertIn(str(executable), window.build_path_report.toPlainText())
        self.assertIn(sys.executable, window.build_path_report.toPlainText())

    def test_v2_structured_overview_and_grouped_navigation(self):
        window = gui.Manager(self.settings_path)
        self.addCleanup(self.dispose_widget, window)
        self.assertEqual(window.overview_summary.values["Machine model"].text(), "D02")
        self.assertEqual(window.overview_summary.values["Main memory"].text(), "8 MB")
        self.assertEqual(window.overview_summary.values["Target OS"].text(), "Unknown")
        self.assertIn(str(self.vm), window.pages["Overview"].toPlainText())
        self.assertTrue(window.pages["Overview"].isHidden())
        self.assertEqual([window.workspace_bar.tabText(i) for i in range(window.workspace_bar.count())],
                         ["Overview", "Control Panel", "Hardware", "Media", "Storage",
                          "Printer Output", "Diagnostics", "History"])
        self.assertTrue(window.tabs.tabBar().isHidden())
        for group_index, (name, pages) in enumerate(window.workspace_groups):
            window.workspace_bar.setCurrentIndex(group_index)
            self.assertEqual(window.workspace_bar.tabText(group_index), name)
            self.assertIs(window.tabs.currentWidget(), pages[0][1])
            if name == "Control Panel":
                self.assertIn("VM is stopped", window.native_panel.status.text())
                self.assertIsNone(window.native_panel.session)
            for index, (_, page) in enumerate(pages):
                window.workspace_view.setCurrentIndex(index)
                self.assertIs(window.tabs.currentWidget(), page)
        window.tabs.setCurrentWidget(window.printer_page)
        self.assertEqual(window.workspace_bar.tabText(window.workspace_bar.currentIndex()), "Printer Output")
        self.assertEqual(window.workspace_view.currentText(), "Printer Output")
        self.assertTrue(window.workspace_view.isHidden())
        self.assertEqual(window.printer_output.target, self.vm)
        window.workspace_bar.setCurrentIndex(6)
        self.assertIs(window.tabs.currentWidget(), window.logs_page)
        self.assertEqual([window.workspace_view.itemText(i) for i in range(window.workspace_view.count())],
                         ["Live Logs", "Performance"])
        self.assertFalse(window.workspace_view.isHidden())
        window.workspace_bar.setCurrentIndex(5)
        self.assertIs(window.tabs.currentWidget(), window.printer_page)
        self.assertTrue(window.workspace_view.isHidden())
        window.search.setText("no-matching-vm")
        self.assertIsNone(window.overview_summary.vm)
        self.assertIsNone(window.printer_output.target)
        self.assertEqual(window.overview_summary.values["Machine model"].text(), "—")
        self.assertFalse(window.overview_summary.folder.isEnabled())

    def test_v2_name_column_has_priority(self):
        window = gui.Manager(self.settings_path)
        self.addCleanup(self.dispose_widget, window)
        window.show()
        self.app.processEvents()
        for size in (320, 420):
            window.split.setSizes([size, 900])
            self.app.processEvents()
            self.assertGreaterEqual(window.inventory.columnWidth(0), 180)
            self.assertEqual(window.inventory.item(0, 0).toolTip(), self.vm.name)
        self.assertIn(window.build_panel_toggle, window.view_menu.actions())
        self.assertEqual(window.tasks_button.text(), "Common VM tasks…")

    def test_create_tap_discovery_and_custom_name(self):
        from types import SimpleNamespace
        inventory = {"as400tap0": SimpleNamespace(kind="tap"),
                     "br-as400": SimpleNamespace(kind="bridge")}
        with patch.object(gui.net, "links", return_value=inventory):
            dialog = gui.NativeDialog(None, self.settings, ("Default", sys.executable))
            self.addCleanup(self.dispose_widget, dialog)
            self.assertEqual([dialog.tap.itemText(i) for i in range(dialog.tap.count())],
                             ["", "as400tap0"])
            dialog.lan.setChecked(True)
            dialog.tap.setCurrentText("custom-tap")
            inventory["as400tap1"] = SimpleNamespace(kind="tap")
            dialog.reload_taps()
            self.assertEqual(dialog.tap.currentText(), "custom-tap")
            self.assertEqual(dialog.values()["lan"], "custom-tap")
            self.assertGreaterEqual(dialog.tap.findText("as400tap1"), 0)

    def test_raw_editor_comment_only_stage_and_validate_round_trip(self):
        from PySide6.QtCore import QTimer, QElapsedTimer
        from PySide6.QtWidgets import QDialog, QPlainTextEdit, QPushButton
        original = self.chassis.read_bytes() + b"\n# remove this comment\n"
        self.chassis.write_bytes(original)
        dialog = gui.HardwareDialog(None, self.vm, sys.executable, self.root)
        self.addCleanup(dialog.deleteLater)
        dialog.show()
        dialog.tabs.setCurrentWidget(dialog.raw_tab)
        self.app.processEvents()

        def click_stage_and_validate():
            child = self.app.activeModalWidget()
            if not isinstance(child, QDialog) or child is dialog:
                return
            editor = child.findChild(QPlainTextEdit)
            editor.setPlainText(editor.toPlainText().replace("# remove this comment\n", ""))
            next(b for b in child.findChildren(QPushButton)
                 if b.text() == "Stage & validate").click()

        with patch.object(dialog.edit, "validate", return_value="accepted") as validator, \
             patch.object(gui.QMessageBox, "information"), patch.object(gui, "error") as failure:
            QTimer.singleShot(0, click_stage_and_validate)
            dialog.edit_raw_toml()
            timer = QElapsedTimer()
            timer.start()
            while (not validator.called or dialog.worker is not None) and timer.elapsed() < 5000:
                self.app.processEvents()
            self.assertTrue(validator.called)
            self.assertIsNone(dialog.worker)
            failure.assert_not_called()
            self.assertIs(dialog.tabs.currentWidget(), dialog.diff)
            self.assertIn("Validation passed", dialog.hardware_status.text())
            self.assertTrue(dialog.hardware_buttons["Validate"].isEnabled())
            self.assertTrue(dialog.save_close_button.isEnabled())
            self.assertEqual(dialog.save_close_button.text(), "Save && Close")
            self.assertIn("-# remove this comment", dialog.diff.toPlainText())
            self.assertEqual(self.chassis.read_bytes(), original)
        dialog.edit.text = original.decode("utf-8")
        dialog.reject()

    def test_hardware_expert_skip_is_session_only_and_used_on_apply(self):
        dialog = gui.HardwareDialog(None, self.vm, sys.executable, self.root)
        self.addCleanup(dialog.deleteLater)
        self.assertFalse(dialog.skip_native_requested())
        dialog.stage_raw_text(dialog.edit.text + "\n# experiment\n")
        dialog.skip_native_validation.setChecked(True)
        with patch.object(dialog, "work") as work, patch.object(dialog.edit, "validate") as validate:
            dialog.validate()
            work.call_args.args[0]()
            validate.assert_called_once_with(skip_native=True)
        with patch.object(dialog, "work") as work, patch.object(gui, "yes", return_value=True), \
             patch.object(dialog.edit, "commit") as commit:
            dialog.apply()
            work.call_args.args[0]()
            commit.assert_called_once_with(skip_native=True)
        other = gui.HardwareDialog(None, self.vm, sys.executable, self.root)
        self.addCleanup(other.deleteLater)
        self.assertFalse(other.skip_native_requested())

    def test_expert_ipl_preflight_skips_only_native_check(self):
        with patch.object(gui.net, "native_chassis_check") as native, \
             patch.object(gui.media, "machine_state", return_value="running"):
            checks = gui.net.preflight(self.vm, sys.executable, skip_native=True)
        native.assert_not_called()
        self.assertTrue(any(c.name == "Native chassis" and c.status == "WARN" for c in checks))
        self.assertTrue(any(c.name == "VM state" and c.status == "ERROR" for c in checks))

    def test_local_raw_toml_staging_preserves_unknown_fields(self):
        original = self.chassis.read_bytes()
        dialog = gui.HardwareDialog(None, self.vm, sys.executable, self.root)
        self.addCleanup(self.dispose_widget, dialog)
        self.assertEqual(dialog.tabs.tabText(dialog.tabs.indexOf(dialog.raw_tab)), "Raw TOML")
        draft = dialog.edit.text + '\n[experimental]\nvalue = "new" # preserve\n'
        self.assertTrue(dialog.stage_raw_text(draft))
        self.assertEqual(dialog.raw_editor.toPlainText(), draft)
        self.assertIn("[experimental]", dialog.diff.toPlainText())
        self.assertEqual(self.chassis.read_bytes(), original)
        with self.assertRaises(ValueError):
            dialog.stage_raw_text("[invalid")
        self.assertEqual(dialog.edit.text, draft)
        # Avoid an interactive discard confirmation during test cleanup.
        dialog.edit.text = original.decode("utf-8")

    def test_v2_console_viewport_is_aspect_correct(self):
        widget = gui.ConsoleThumbnail()
        self.addCleanup(self.dispose_widget, widget)
        for width, height in ((800, 300), (300, 800), (480, 360)):
            widget.resize(width, height)
            rect = widget.screen_rect()
            self.assertAlmostEqual(rect.width() / rect.height(), 4 / 3)
            self.assertLessEqual(rect.width(), width)
            self.assertLessEqual(rect.height(), height)
            self.assertAlmostEqual(rect.center().x(), width / 2)
            self.assertAlmostEqual(rect.center().y(), height / 2)

    def test_v2_preview_only_polls_on_overview(self):
        window = gui.Manager(self.settings_path)
        self.addCleanup(self.dispose_widget, window)
        with patch.object(gui.media, "machine_state", return_value="running"), \
             patch.object(window, "poll_preview") as poll:
            window.sync_preview(self.vm)
            self.assertEqual(window.preview_vm, self.vm)
            self.assertFalse(window.preview_panel.isHidden())
            poll.assert_called_once()
            window.tabs.setCurrentWidget(window.logs_page)
            self.assertIsNone(window.preview_vm)
            self.assertTrue(window.preview_panel.isHidden())
            self.assertFalse(window.preview_eligible(self.vm))
            window.tabs.setCurrentWidget(window.overview_page)
            self.assertEqual(window.preview_vm, self.vm)
            self.assertEqual(poll.call_count, 2)

    def test_v2_short_display_and_workspace_navigation(self):
        from PySide6.QtCore import QRect
        window = gui.Manager(self.settings_path)
        self.addCleanup(self.dispose_widget, window)
        window.show()
        self.app.processEvents()
        for width, height in ((1024, 768), (1280, 720)):
            for page in (window.overview_page, window.logs_page, window.media_page,
                         window.printer_page, window.activity_page):
                window.tabs.setCurrentWidget(page)
                window.resize(width, 900)
                self.app.processEvents()
                window.fit_to_screen(QRect(0, 0, width, height))
                self.app.processEvents()
                self.assertLessEqual(window.frameGeometry().height(), height)
                self.assertGreater(page.height(), 0)
                self.assertEqual(window.selected(), self.vm)

    def test_performance_tab_and_activity_statuses(self):
        window = gui.Manager(self.settings_path)
        self.addCleanup(self.dispose_widget, window)
        index = window.tabs.indexOf(window.activity_page)
        self.assertGreaterEqual(index, 0)
        self.assertEqual(window.tabs.tabText(index), "Performance")
        self.assertEqual(window.tabs.tabText(window.tabs.indexOf(window.overview_page)), "Overview")
        self.assertEqual(window.activity_cell_value(self.vm, False), (None, "—"))
        if sys.platform.startswith("linux"):
            self.assertIn("disabled", window.activity_text.text())
            self.assertEqual(window.activity_cell_value(self.vm, True), (None, "Disabled"))
            window.appearance_prefs.setValue("activity/enabled", True)
            window.configure_activity_timer()
            self.assertEqual(window.activity_cell_value(self.vm, True), (None, "Sampling…"))
            window.activity_attempted.add(self.vm)
            self.assertEqual(window.activity_cell_value(self.vm, True), (None, "Unavailable"))
            window.appearance_prefs.setValue("activity/enabled", False)
            window.configure_activity_timer()
            self.assertFalse(window.activity_attempted)

    def test_monitoring_settings_controls_follow_master_checkbox(self):
        window = gui.Manager(self.settings_path)
        self.addCleanup(self.dispose_widget, window)
        def execute(dialog):
            master = next(w for w in dialog.findChildren(gui.QCheckBox)
                          if w.text() == "Enable live VM process monitoring")
            metrics = [w for w in dialog.findChildren(gui.QCheckBox)
                       if w.text() in ("CPU", "Memory", "Disk I/O")]
            self.assertEqual(len(metrics), 3)
            self.assertTrue(all(not w.isEnabled() for w in metrics))
            if sys.platform.startswith("linux"):
                master.setChecked(True)
                self.assertTrue(all(w.isEnabled() for w in metrics))
                master.setChecked(False)
                self.assertTrue(all(not w.isEnabled() for w in metrics))
            return gui.QDialog.DialogCode.Rejected
        with patch.object(gui.Form, "exec", execute):
            window.configure()
        self.assertFalse(window.activity_timer.isActive())

    def test_column_preferences_are_persistent_and_separate(self):
        original = self.settings_path.read_bytes()
        window = gui.Manager(self.settings_path)
        self.addCleanup(self.dispose_widget, window)
        self.assertFalse(window.column_actions["vm"].isEnabled())
        window.reset_columns()
        for key in ("ram", "date_source", "last_ipl"):
            window.column_actions[key].setChecked(False)
        self.assertTrue(window.inventory.isColumnHidden(gui.LAST_IPL_COLUMN))
        window.refresh()
        window.theme_actions["Solstice Dark"].trigger()
        self.assertTrue(window.inventory.isColumnHidden(gui.LAST_IPL_COLUMN))
        self.assertEqual(window.selected(), self.vm)
        window.close()
        other = gui.Manager(self.settings_path)
        self.addCleanup(self.dispose_widget, other)
        self.assertFalse(other.inventory.isColumnHidden(0))
        self.assertTrue(other.inventory.isColumnHidden(gui.LAST_IPL_COLUMN))
        self.assertTrue(other.inventory.isColumnHidden(4))
        other.reset_columns()
        self.assertTrue(all(not other.inventory.isColumnHidden(i)
                            for i in range(other.inventory.columnCount())))
        self.assertEqual(self.settings_path.read_bytes(), original)

    def test_appearance_switch_preserves_inventory_and_vm_settings(self):
        original = self.settings_path.read_bytes()
        window = gui.Manager(self.settings_path)
        self.addCleanup(self.dispose_widget, window)
        self.assertIn("1 active", window.compact_summary.text())
        self.assertIn("0 archived", window.compact_summary.text())
        self.assertEqual(window.detail_heading.text(), self.vm.name)
        window.tabs.setCurrentWidget(window.pages["Hardware"])
        self.assertIn(window.appearance_menu.menuAction(), window.view_menu.actions())
        self.assertEqual([a.text() for a in window.appearance_menu.actions()], list(gui.appearance.THEMES))
        self.assertEqual(window.theme_group.checkedAction().text(), gui.appearance.selected_theme(window.appearance_prefs))
        for name in gui.appearance.THEMES:
            window.theme_actions[name].trigger()
            self.assertEqual(window.theme_group.checkedAction().text(), name)
            self.assertEqual(sum(a.isChecked() for a in window.theme_actions.values()), 1)
            self.assertEqual(window.selected(), self.vm)
            self.assertEqual(window.tabs.currentWidget(), window.pages["Hardware"])
            self.assertFalse(window.actions["IPL"].icon().isNull())
            self.assertFalse(window.inventory.item(0, 1).icon().isNull())
        window.theme_actions["IBM 5250 Color"].trigger()
        window.resize(1100, 710)
        window.split.setSizes([640, 460])
        window.close()
        self.assertEqual(self.settings_path.read_bytes(), original)
        other = gui.Manager(self.settings_path)
        self.addCleanup(self.dispose_widget, other)
        self.assertEqual(other.theme_group.checkedAction().text(), "IBM 5250 Color")
        self.assertEqual(other.theme.name, "IBM 5250 Color")
        other.theme_actions["System"].trigger()
        self.assertIsNotNone(other.appearance_prefs.value("window/v2/geometry"))
        self.assertIsNotNone(other.appearance_prefs.value("window/v2/splitter"))
        self.assertEqual(other.inventory.rowCount(), 1)

    def test_5250_palette_fields_and_font_restore(self):
        from PySide6.QtGui import QColor, QPalette
        from PySide6.QtWidgets import QDialog, QLineEdit, QVBoxLayout
        window = gui.Manager(self.settings_path)
        self.addCleanup(self.dispose_widget, window)
        window.theme_actions["Solstice Light"].trigger()
        before = self.app.font()
        self.addCleanup(lambda: window.theme_actions["Solstice Light"].trigger())
        dialog = QDialog(window)
        layout = QVBoxLayout(dialog)
        field = QLineEdit("sample")
        layout.addWidget(field)
        dialog.show()
        self.addCleanup(self.dispose_widget, dialog)
        for name in gui.appearance.TERMINAL_THEMES:
            with self.subTest(theme=name):
                window.theme_actions[name].trigger()
                self.app.processEvents()
                theme = window.theme
                palette = self.app.palette()
                self.assertEqual(palette.color(QPalette.ColorRole.Window), QColor("#000000"))
                self.assertEqual(palette.color(QPalette.ColorRole.Highlight), QColor(theme.text))
                self.assertEqual(palette.color(QPalette.ColorRole.HighlightedText), QColor("#000000"))
                self.assertEqual(self.app.font().family(), gui.appearance.fixed_font().family())
                self.assertIn("border-bottom: 1px solid " + theme.text, self.app.styleSheet())
                self.assertEqual(field.text(), "sample")
                self.assertTrue(field.isEnabled())
                self.assertEqual(gui.appearance.selected_theme(window.appearance_prefs), name)
        window.theme_actions["Solstice Light"].trigger()
        self.app.processEvents()
        self.assertEqual(self.app.font(), before)
        self.assertNotIn("border-bottom: 1px solid #ffb52e", self.app.styleSheet())

    def test_5250_log_attributes(self):
        window = gui.Manager(self.settings_path)
        self.addCleanup(self.dispose_widget, window)
        self.addCleanup(lambda: window.theme_actions["System"].trigger())
        log = window.live_logs.view
        content = "WARNING: timeout\nERROR: failed"
        log.setPlainText(content)
        for name in gui.appearance.TERMINAL_THEMES:
            window.theme_actions[name].trigger()
            self.assertEqual(log.toPlainText(), content)
            # Keep the FormatRange owners alive while reading their format.
            warning_ranges = log.document().findBlockByNumber(0).layout().formats()
            error_ranges = log.document().findBlockByNumber(1).layout().formats()
            warning = warning_ranges[0].format
            error = error_ranges[0].format
            self.assertEqual(warning.foreground().color().name(), window.theme.warning)
            self.assertEqual(error.foreground().color().name(), window.theme.danger)
            self.assertEqual(error.fontUnderline(), window.theme.monochrome)

    def test_5250_color_roles_and_reset(self):
        window = gui.Manager(self.settings_path)
        self.addCleanup(self.dispose_widget, window)
        self.addCleanup(lambda: window.theme_actions["System"].trigger())
        page = window.pages["Overview"]
        content = 'State: stopped\nTarget release: V2R3\n  "main_store": 16,'
        page.setPlainText(content)
        window.theme_actions["IBM 5250 Color"].trigger()
        theme = window.theme
        self.assertEqual(len({theme.text, theme.title, theme.accent, theme.blue,
                              theme.pink, theme.warning, theme.danger}), 7)
        self.assertEqual(window.inventory.item(0, 2).foreground().color().name(), theme.yellow)
        for action in ("Clone", "Tape", "Archive / Restore"):
            self.assertEqual(theme.action_color(action), theme.yellow)
            self.assertEqual(window.actions[action].property("solsticeActionGroup"), "media")
        self.assertEqual(theme.action_color("Template"), theme.pink)
        self.assertEqual(window.actions["Template"].property("solsticeActionGroup"), "template")
        self.assertEqual(window.inventory.item(0, 3).foreground().color().name(), theme.accent)
        self.assertEqual(window.inventory.item(0, 5).foreground().color().name(), theme.blue)
        self.assertEqual(page.toPlainText(), content)
        ranges = page.document().findBlockByNumber(1).layout().formats()
        self.assertIn(theme.yellow, [f.format.foreground().color().name() for f in ranges])
        self.assertNotIn(theme.pink, [f.format.foreground().color().name() for f in ranges])
        self.assertIn(theme.accent, [f.format.foreground().color().name() for f in ranges])
        for name in ("IBM 5250 Green", "IBM 5250 Amber", "Solstice Light"):
            window.theme_actions[name].trigger()
            self.assertEqual(window.inventory.item(0, 2).foreground().style(),
                             gui.Qt.BrushStyle.NoBrush)
            self.assertFalse(page.document().findBlockByNumber(1).layout().formats())
            self.assertEqual(page.toPlainText(), content)

    def test_summary_ignores_inventory_filter(self):
        window = gui.Manager(self.settings_path)
        self.addCleanup(self.dispose_widget, window)
        window.search.setText("no match")
        self.assertEqual(window.inventory.rowCount(), 0)
        self.assertIn("1 active", window.compact_summary.text())
        self.assertEqual(window.detail_heading.text(), "Select a virtual machine")

    def test_src_log_cursor_and_lookup_preserve_text(self):
        window = gui.Manager(self.settings_path)
        self.addCleanup(self.dispose_widget, window)
        live = window.live_logs
        line = "😀 SRC LIC  A600 5001 [front panel]"
        live.view.setPlainText(line)
        cursor = live.view.textCursor()
        cursor.setPosition(len(line[:line.index("A600")].encode("utf-16-le")) // 2 + 2)
        self.assertEqual(live.view.code_at(cursor), "A6005001")
        live.view.setTextCursor(cursor)
        with patch.object(gui.QDialog, "exec", return_value=gui.QDialog.DialogCode.Rejected):
            live.lookup_selected()
        dialog = gui.SrcLookupDialog(live, "A600 5001")
        self.addCleanup(dialog.deleteLater)
        self.assertIn("workstation controller", dialog.report.toPlainText())
        dialog.code.setText("A6126051")
        dialog.lookup()
        self.assertIn("model-specific", dialog.report.toPlainText())
        dialog.code.setText("BEEF1234")
        dialog.lookup()
        self.assertIn("No exact or family description", dialog.report.toPlainText())
        self.assertEqual(live.view.toPlainText(), line)

    def test_log_highlighting_preserves_text(self):
        window = gui.Manager(self.settings_path)
        self.addCleanup(self.dispose_widget, window)
        log = window.live_logs.view
        content = "normal output" + chr(10) + "WARNING: timeout" + chr(10) + "ERROR: configuration rejected"
        log.setPlainText(content)
        window.theme_actions["Solstice Dark"].trigger()
        self.assertEqual(log.toPlainText(), content)
        self.assertTrue(log.document().findBlockByNumber(1).layout().formats())
        self.assertTrue(log.document().findBlockByNumber(2).layout().formats())

    def test_real_tape_contents_dialog_completes_and_closes(self):
        from PySide6.QtCore import QElapsedTimer
        from PySide6.QtTest import QTest
        tape = self.root / "empty.tap"
        tape.write_bytes(b"")
        for path, expected in ((tape, "Scan complete"),
                               (self.root / "missing.tap", "Scan failed")):
            with self.subTest(path=path):
                dialog = gui.TapeContentsDialog(None, str(path))
                timer = QElapsedTimer()
                timer.start()
                while dialog.worker is not None and timer.elapsed() < 5000:
                    QTest.qWait(10)
                if dialog.worker is not None:
                    dialog.worker.wait()
                    self.app.processEvents()
                    self.fail("Scan completion was not delivered")
                self.assertTrue(dialog.close_button.isEnabled())
                self.assertIn(expected, dialog.status.text())
                self.assertTrue(dialog.report.toPlainText())
                dialog.close_button.click()
                self.dispose_widget(dialog)

    def test_tape_contents_available_even_when_vm_is_stopped(self):
        import solstice_media_manager as media
        tape = media.Tape(self.root / "install.tap", 1024, "INST01")
        target = media.VM(self.vm, 2323, "stopped", True, None, "", "")
        dialog = gui.TapeDialog(None, target, "", self.root, [tape])
        self.addCleanup(self.dispose_widget, dialog)
        self.assertFalse(dialog.contents.isEnabled())
        dialog.cartridges.setCurrentRow(0)
        self.assertTrue(dialog.contents.isEnabled())
        self.assertFalse(dialog.mount.isEnabled())
        with patch.object(gui, "TapeContentsDialog") as contents:
            dialog.view_contents()
            contents.assert_called_once_with(dialog, str(tape.path))
            contents.return_value.exec.assert_called_once()
        dialog.search.setText("no match")
        self.assertFalse(dialog.contents.isEnabled())

    def test_tape_dialog_controls_follow_drive_state(self):
        import solstice_media_manager as media
        tape = media.Tape(self.root / "install.tap", 1024, "INST01")
        for state, mounted, exe, issue, mount, eject in (
            ("stopped", None, "", "", False, False),
            ("running", None, sys.executable, "", True, False),
            ("running", tape.path, sys.executable, "", False, True),
            ("running", None, "", "", False, False),
            ("running", None, sys.executable, "timeout", False, False),
        ):
            with self.subTest(state=state, mounted=mounted, issue=issue, exe=exe):
                target = media.VM(self.vm, 2323, state, True, mounted, "INST01", issue)
                d = gui.TapeDialog(None, target, exe, self.root, [tape])
                self.addCleanup(d.deleteLater)
                self.assertFalse(d.mount.isEnabled())
                self.assertEqual(d.eject.isEnabled(), eject)
                d.cartridges.setCurrentRow(0)
                self.assertEqual(d.selected_path(), str(tape.path))
                self.assertEqual(d.mount.isEnabled(), mount)
                d.search.setText("missing")
                self.assertFalse(d.mount.isEnabled())
                self.assertEqual(d.selected_path(), "")
                create = next(b for b in d.findChildren(gui.QPushButton) if b.text().startswith("Create blank"))
                self.assertTrue(create.isEnabled())

    @unittest.skipUnless(core.deletion_supported(), "safe deletion requires Linux")
    def test_delete_vm_requires_yes_and_preserves_templates(self):
        window = gui.Manager(self.settings_path)
        self.addCleanup(self.dispose_widget, window)
        self.assertTrue(window.actions["Delete VM"].isEnabled())
        with patch.object(gui, "yes", return_value=False) as confirm, patch.object(window, "job") as job:
            window.delete_vm()
            job.assert_not_called()
            confirm.assert_called_once()
            self.assertIn(str(self.vm.resolve()), confirm.call_args.args[1])
            self.assertIn("cannot be undone", confirm.call_args.args[1])
        with patch.object(gui, "yes", return_value=True) as confirm, patch.object(window, "job") as job:
            window.delete_vm()
            confirm.assert_called_once()
            job.assert_called_once()
            self.assertEqual(job.call_args.args[0], "Delete VM")
        self.assertTrue(self.vm.exists())
        (self.vm / core.TEMPLATE_MARKER).touch()
        window.refresh()
        self.assertFalse(window.actions["Delete VM"].isEnabled())
        with patch("solstice_gui.error") as failure, patch.object(window, "job") as job:
            window.delete_vm()
            failure.assert_called_once()
            job.assert_not_called()

    def test_force_stop_requires_confirmation_and_running_state(self):
        import solstice_media_manager as media
        window = gui.Manager(self.settings_path)
        self.addCleanup(self.dispose_widget, window)
        self.assertFalse(window.actions["Force Stop"].isEnabled())
        target = media.StopTarget(1234, sys.executable, "123")
        with patch.object(media, "machine_state", return_value="running"), \
             patch.object(media, "emergency_stop_supported", return_value=True):
            window.refresh()
            self.assertTrue(window.actions["Force Stop"].isEnabled())
            with patch.object(media, "emergency_stop_target", return_value=target), \
                 patch("solstice_gui.yes", return_value=False), patch.object(window, "job") as job:
                window.force_stop()
                job.assert_not_called()
            with patch.object(media, "emergency_stop_target", return_value=target), \
                 patch("solstice_gui.yes", return_value=True), patch.object(window, "job") as job, \
                 patch.object(media, "emergency_stop") as stop:
                window.force_stop()
                job.assert_called_once()
                job.call_args.args[1]()
                self.assertEqual(stop.call_args.args[1:], (self.vm, target))

    def test_release_wizard_defaults_and_override(self):
        with patch("solstice_launcher.suggest_port", return_value=2325):
            d = gui.NativeDialog(None, self.settings, ("Default", sys.executable))
        self.addCleanup(d.deleteLater)
        d.release.setCurrentText("V2R1")
        v = d.values()
        self.assertEqual(v["model"], "D02")
        self.assertEqual(v["memory"], 16)
        self.assertEqual(v["disks"], ["6103-030", "6103-030"])
        d.model.setCurrentText("150")
        v = d.values()
        self.assertEqual(v["model"], "150")
        self.assertEqual(v["tape_type"], "6380-001")
        d.release.setCurrentText("V1R1")
        v = d.values()
        self.assertEqual((v["model"], v["memory"], v["disks"], v["tape_type"]),
                         ("B10", 16, ["6100-015", "6100-015"], "6341-001"))
        d.release.setCurrentText("V1R2")
        self.assertEqual(d.values()["model"], "B10")
        self.assertIn("not verified", d.note.text())

    def test_native_wizard_name_follows_release_and_model_unless_custom(self):
        with patch("solstice_launcher.suggest_port", return_value=2325):
            d = gui.NativeDialog(None, self.settings, ("Default", sys.executable))
        self.addCleanup(d.deleteLater)
        self.assertEqual(d.name.text(), "v2r3-f04")
        d.release.setCurrentText("V3R2")
        self.assertEqual(d.name.text(), "v3r2-a02")
        d.model.setCurrentText("200")
        self.assertEqual(d.values()["name"], "v3r2-200")
        d.release.setCurrentText("Manual")
        self.assertEqual(d.name.text(), "new-200")
        d.model.setCurrentText("B10")
        self.assertEqual(d.name.text(), "new-b10")
        d.name.setText("petes-test-machine")
        d.release.setCurrentText("V3R2")
        d.model.setCurrentText("200")
        self.assertEqual(d.values()["name"], "petes-test-machine")
        d.name.clear()
        d.model.setCurrentText("A02")
        self.assertEqual(d.name.text(), "v3r2-a02")
        d.name.setText("v3r2-200")
        d.model.setCurrentText("200")
        d.model.setCurrentText("F02")
        self.assertEqual(d.name.text(), "v3r2-200")

    def test_model_200_wizard_profile(self):
        with patch("solstice_launcher.suggest_port", return_value=2325):
            d = gui.NativeDialog(None, self.settings, ("Default", sys.executable))
        self.addCleanup(d.deleteLater)
        d.release.setCurrentText("V3R2 (Model 200)")
        values = d.values()
        self.assertEqual((values["model"], values["memory"], values["disks"], values["tape_type"]),
                         ("200", 16, ["6606-030"], "6378-001"))
        self.assertIn("position 7", d.note.text())
        self.assertFalse(values["own_code"])

    def test_b10_native_profile_exposes_plain_console_and_disk_positions(self):
        with patch("solstice_launcher.suggest_port", return_value=2325):
            d = gui.NativeDialog(None, self.settings, ("Default", sys.executable))
        self.addCleanup(d.deleteLater)
        d.release.setCurrentText("V2R3 (B10 own-code)")
        d.positions.setText("1,5")
        d.memory.setCurrentText("37")
        v = d.values()
        self.assertTrue(v["own_code"])
        self.assertEqual((v["name"], v["memory"]), ("v2r3-b10", 37))
        self.assertEqual(v["disks"], {1: "6100-015", 5: "6100-015"})
        self.assertIn("Plain Telnet", d.console.toolTip())
        self.assertIn("second disk", d.note.text())

    def test_b10_wizard_separates_mfiop_and_hybrid_controller_and_picks_display(self):
        with patch("solstice_launcher.suggest_port", side_effect=lambda root, start: start):
            d = gui.NativeDialog(None, self.settings, ("Default", sys.executable))
        self.addCleanup(d.deleteLater)
        d.release.setCurrentText("V2R3 (B10 own-code)")
        self.assertEqual(d.values()["controller_position"], 2)
        d.workstation.setCurrentIndex(2)
        self.assertTrue(d.values()["own_code"])
        self.assertEqual(d.values()["controller_position"], 4)
        self.assertIn("TN5250", d.console.toolTip())
        self.assertIn("Fresh hybrid V2 installations are unverified", d.note.text())
        d.card_position.setCurrentText("3")
        d.lan.setChecked(True)
        self.assertEqual(d.values()["controller_position"], 4)
        d.io_mode.setCurrentIndex(0)
        self.assertFalse(d.values()["own_code"])
        self.assertEqual(d.values()["controller_position"], 4)
        import solstice_hardware as hw
        displays = hw.console_displays({"station": {"0.0": {"device": "3179-2", "port": 2325}},
                                        "twinax_station": {"4.0.0": {"device": "3196-A1", "port": 2326}}})
        with patch.object(gui.QInputDialog, "getItem", return_value=(displays[1].label, True)) as choose:
            self.assertEqual(gui.select_console_display(d, displays), displays[1])
        self.assertEqual(choose.call_args.args[3], [item.label for item in displays])

    def test_risc_release_profiles_and_optical_fields(self):
        import tomllib
        with patch("solstice_launcher.suggest_port", return_value=2325):
            d = gui.NativeDialog(None, self.settings, ("Default", sys.executable))
        self.addCleanup(d.deleteLater)
        d.release.setCurrentText("V3R6")
        v = d.values()
        self.assertEqual((v["model"], v["memory"], v["environment"]), ("400", 128, "hardware"))
        self.assertTrue(d.cdrom_row.isVisibleTo(d))
        self.assertFalse(d.tape_image_row.isVisibleTo(d))
        config = tomllib.loads(hw.chassis(v["model"], v["memory"], v["disks"],
                               v["tape_type"], v["console"], v["port"],
                               v["printer"], v["lan"], v["environment"]))
        self.assertEqual(config["machine"]["feature"], "2130")
        self.assertEqual(config["machine"]["hardware_model"], "150")
        self.assertEqual(config["iop"]["type"], "9162-001")
        self.assertEqual(config["workstation_controller"]["type"], "2661-001")
        d.release.setCurrentText("V5R2")
        self.assertEqual(d.values()["memory"], 512)
        self.assertEqual(d.values()["environment"], "simulator")
        d.cdrom.setText("/media/LIC.iso")
        self.assertEqual(d.values()["cdrom"], "/media/LIC.iso")
        d.release.setCurrentText("V2R3")
        self.assertEqual(d.values()["environment"], "hardware")
        self.assertEqual(d.values()["cdrom"], "")
        self.assertTrue(d.tape_image_row.isVisibleTo(d))

    def test_native_tape_browser_starts_in_media_root(self):
        media_root = self.root / "tape library"
        media_root.mkdir()
        self.settings["media_root"] = str(media_root)
        with patch("solstice_launcher.suggest_port", return_value=2325):
            d = gui.NativeDialog(None, self.settings, ("Default", sys.executable))
        self.addCleanup(d.deleteLater)
        row = d.image.parentWidget()
        button = row.findChild(gui.QPushButton)
        self.assertEqual(d.image.text(), "")
        with patch.object(gui.QFileDialog, "getOpenFileName", return_value=("", "")) as dialog:
            button.click()
        self.assertEqual(dialog.call_args.args[2], str(media_root))
        self.assertIn("*.tap", dialog.call_args.args[3])
        self.assertEqual(d.image.text(), "")

    def test_tape_browser_prefers_existing_selection(self):
        selected = self.root / "other" / "selected.tap"
        row, field = gui.tape_field(None, self.settings, str(selected))
        self.addCleanup(row.deleteLater)
        replacement = self.root / "new.tap"
        with patch.object(gui.QFileDialog, "getOpenFileName",
                          return_value=(str(replacement), "")) as dialog:
            row.findChild(gui.QPushButton).click()
        self.assertEqual(dialog.call_args.args[2], str(selected))
        self.assertEqual(field.text(), str(replacement))


    def test_guided_diagnostics_stage_supported_fields_and_keep_input_policy(self):
        original = self.chassis.read_text() + "\n[log]\nshow_hidden_input = false\n"
        self.chassis.write_text(original)
        with patch("solstice_media_manager.machine_state", return_value="stopped"):
            dialog = gui.HardwareDialog(None, self.vm, sys.executable, self.root)
        self.addCleanup(dialog.deleteLater)

        def choose(form):
            fields = [form.form.itemAt(i, gui.QFormLayout.ItemRole.FieldRole).widget()
                      for i in range(form.form.rowCount())]
            for field, value in zip(fields, ("Enabled", "Verbose", "Build default", "Enabled", "Silent",
                                            "Quiet", "Enabled", 64, "Enabled")):
                if isinstance(field, gui.QComboBox):
                    field.setCurrentText(value)
                else:
                    field.setValue(value)
            return True

        with patch.object(gui.Form, "run", choose):
            dialog.configure_tracing()
        self.assertEqual(dialog.edit.config["log"], {
            "show_hidden_input": False, "trace": True, "level": "verbose", "bus_trace": True,
            "lan_trace": "silent", "twinax_trace": "quiet", "sp_trace": True, "ring": 64,
            "keep_state_at_stop": True,
        })
        self.assertEqual(self.chassis.read_text(), original)

    def test_guided_macos_lan_stages_wire_and_mac(self):
        original = self.chassis.read_text()
        with patch("solstice_media_manager.machine_state", return_value="stopped"):
            dialog = gui.HardwareDialog(None, self.vm, sys.executable, self.root)
        self.addCleanup(dialog.deleteLater)

        def choose(form):
            by_label = {}
            for i in range(form.form.rowCount()):
                label = form.form.itemAt(i, gui.QFormLayout.ItemRole.LabelRole)
                if label:
                    by_label[label.widget().text()] = form.form.itemAt(i, gui.QFormLayout.ItemRole.FieldRole).widget()
            by_label["Host wire mode"].setCurrentText("bridged")
            by_label["Adapter MAC address"].setText("02:00:35:27:23:01")
            by_label["Physical interface"].setText("en0")
            by_label["Guest static IPv4 address"].setText("192.168.1.50/24")
            form.buttons.button(gui.QDialogButtonBox.StandardButton.Ok).click()
            return form.result() == gui.QDialog.DialogCode.Accepted

        with patch.object(gui.sys, "platform", "darwin"), patch.object(gui.Form, "run", choose):
            dialog.configure_lan()
        self.assertEqual(dialog.edit.config["lan"], {
            "type": "2625-001", "mode": "bridged", "interface": "en0",
            "guest_address": "192.168.1.50/24", "mac": "02:00:35:27:23:01",
        })
        self.assertEqual(self.chassis.read_text(), original)

    def test_guided_lan_add_modify_remove_preserves_staging(self):
        from solstice_network import Link
        original = self.chassis.read_bytes()
        with patch("solstice_media_manager.machine_state", return_value="stopped"):
            d = gui.HardwareDialog(None, self.vm, sys.executable, self.root)
        self.addCleanup(d.deleteLater)
        self.assertEqual([d.categories.item(i).text() for i in range(d.categories.count())],
                         ["System", "Disk units", "Tape drive", "Workstations", "Printers", "LAN adapter", "Meridian / SNA"])
        self.assertEqual(d.tabs.tabText(1), "Advanced")
        self.assertEqual(d.category_tables["LAN adapter"].item(0, 1).text(), "Not configured")
        self.assertFalse(d.category_actions["LAN adapter"]["Remove LAN adapter"].isEnabled())
        taps = {"as400tap0": Link("as400tap0", "tap", True, "br-as400"),
                "eno1": Link("eno1", "other", True)}
        def choose(form):
            combos = form.findChildren(gui.QComboBox)
            self.assertEqual(combos[0].currentText(), "2625-001")
            self.assertGreaterEqual(combos[0].findText("2625-001"), 0)
            self.assertGreaterEqual(next(c for c in combos if c.isEditable() and c is not combos[0]).findText("as400tap0"), 0)
            self.assertEqual(next(c for c in combos if c.isEditable() and c is not combos[0]).findText("eno1"), -1)
            combos[0].setCurrentText("2625-001")
            next(c for c in combos if c.isEditable() and c is not combos[0]).setCurrentText("as400tap0")
            preview = form.findChild(gui.QPlainTextEdit).toPlainText()
            self.assertIn('[lan]\ntype = "2625-001"\ntap = "as400tap0"', preview)
            form.buttons.button(gui.QDialogButtonBox.StandardButton.Ok).click()
            return form.result() == gui.QDialog.DialogCode.Accepted
        with patch("solstice_gui.net.links", return_value=taps), patch.object(gui.Form, "run", choose):
            d.configure_lan()
        self.assertEqual(d.edit.config["lan"], {"type": "2625-001", "tap": "as400tap0"})
        self.assertTrue(d.category_actions["LAN adapter"]["Remove LAN adapter"].isEnabled())
        self.assertIn('[lan]', d.diff.toPlainText())
        d.edit.set("lan", "create", True)
        d.refresh()
        def edit(form):
            combos = form.findChildren(gui.QComboBox)
            self.assertEqual(combos[0].currentText(), "2625-001")
            self.assertEqual(next(c for c in combos if c.isEditable() and c is not combos[0]).currentText(), "as400tap0")
            next(c for c in combos if c.isEditable() and c is not combos[0]).setCurrentText("")
            form.buttons.button(gui.QDialogButtonBox.StandardButton.Ok).click()
            return form.result() == gui.QDialog.DialogCode.Accepted
        with patch("solstice_gui.net.links", return_value=taps), patch.object(gui.Form, "run", edit):
            d.configure_lan()
        self.assertEqual(d.edit.config["lan"], {"type": "2625-001", "tap": "", "create": True})
        before = d.edit.text
        with patch.object(gui.Form, "run", return_value=False):
            d.configure_lan()
        self.assertEqual(d.edit.text, before)
        with patch("solstice_gui.yes", return_value=True):
            d.remove_lan()
        self.assertNotIn("lan", d.edit.config)
        self.assertEqual(self.chassis.read_bytes(), original)

    def test_lan_refresh_lists_all_taps_and_keeps_current_selection(self):
        original = self.chassis.read_bytes()
        with patch("solstice_media_manager.machine_state", return_value="stopped"):
            d = gui.HardwareDialog(None, self.vm, sys.executable, self.root)
        self.addCleanup(d.deleteLater)
        initial = {"tap0": gui.net.Link("tap0", "tap", True)}
        refreshed = {**initial, "as400tap7": gui.net.Link("as400tap7", "tap", True, "br-as400"),
                     "lab": gui.net.Link("lab", "tap", False),
                     "tun0": gui.net.Link("tun0", "tun", True),
                     "eth0": gui.net.Link("eth0", "other", True)}
        def inspect(form):
            button = next(b for b in form.findChildren(gui.QPushButton) if b.text() == "Refresh TAPs")
            tap = next(c for c in form.findChildren(gui.QComboBox)
                       if c.isEditable() and c.findText("tap0") >= 0)
            tap.setCurrentText("tap0")
            button.click()
            self.assertEqual(tap.currentText(), "tap0")
            self.assertEqual([tap.itemText(i) for i in range(tap.count())],
                             ["", "as400tap7", "lab", "tap0"])
            return False
        with patch("solstice_gui.net.links", side_effect=[initial, refreshed]), \
                patch.object(gui.Form, "run", inspect):
            d.configure_lan()
        self.assertEqual(self.chassis.read_bytes(), original)
        self.assertFalse(d.edit.diff())

    def test_lan_inactive_profiles_refresh_and_activate_with_approval(self):
        original = self.chassis.read_bytes()
        with patch("solstice_media_manager.machine_state", return_value="stopped"):
            d = gui.HardwareDialog(None, self.vm, sys.executable, self.root)
        self.addCleanup(d.deleteLater)
        live = {"as400tap0": gui.net.Link("as400tap0", "tap", True),
                "as400tap5": gui.net.Link("as400tap5", "tap", True)}
        profiles = {f"as400tap{n}": [str(n)] for n in range(1, 5)}
        activated = {**live, "as400tap1": gui.net.Link("as400tap1", "tap", True)}
        plan = gui.net.TapActivation("as400tap1", "1", [])
        def inspect(form):
            tap = next(c for c in form.findChildren(gui.QComboBox)
                       if c.isEditable() and c.findText("as400tap0") >= 0)
            self.assertEqual([tap.itemText(i) for i in range(tap.count())],
                             ["", "as400tap0", "as400tap1", "as400tap2", "as400tap3", "as400tap4", "as400tap5"])
            button = next(b for b in form.findChildren(gui.QPushButton) if b.text() == "Activate TAP…")
            tap.setCurrentText("as400tap1")
            self.assertTrue(button.isEnabled())
            button.click()  # Decline authorization; no execution.
            self.assertTrue(button.isEnabled())
            progress.assert_not_called()
            button.click()
            self.assertFalse(button.isEnabled())
            self.assertEqual(tap.currentText(), "as400tap1")
            form.buttons.button(gui.QDialogButtonBox.StandardButton.Ok).click()
            return form.result() == gui.QDialog.DialogCode.Accepted
        with patch.object(gui.net, "links", side_effect=[live, activated]), \
             patch.object(gui.net, "inactive_tap_profiles", side_effect=[profiles, {k: v for k, v in profiles.items() if k != "as400tap1"}]), \
             patch.object(gui, "approve_tap_activation", side_effect=[None, plan]), \
             patch.object(gui.TapProgress, "run", return_value="Activated") as progress, \
             patch.object(gui.QMessageBox, "information"), \
             patch.object(gui.Form, "run", inspect):
            d.configure_lan()
        progress.assert_called_once()
        self.assertEqual(d.edit.config["lan"]["tap"], "as400tap1")
        self.assertEqual(self.chassis.read_bytes(), original)

    def test_inline_tap_creation_selects_interface_but_stages_vm(self):
        original = self.chassis.read_bytes()
        with patch("solstice_media_manager.machine_state", return_value="stopped"):
            d = gui.HardwareDialog(None, self.vm, sys.executable, self.root)
        self.addCleanup(d.deleteLater)
        plan = ("as400tap7", "", [], True)
        taps = {"as400tap7": gui.net.Link("as400tap7", "tap", True)}
        def choose(form):
            button = next(b for b in form.findChildren(gui.QPushButton) if b.text() == "Create TAP…")
            button.click()
            combos = form.findChildren(gui.QComboBox)
            self.assertEqual(next(c for c in combos if c.isEditable() and c is not combos[0]).currentText(), "as400tap7")
            form.buttons.button(gui.QDialogButtonBox.StandardButton.Ok).click()
            return form.result() == gui.QDialog.DialogCode.Accepted
        with patch("solstice_gui.net.links", side_effect=[{}, taps]), \
             patch("solstice_gui.tap_creation_plan", return_value=plan), \
             patch.object(gui.TapProgress, "run", return_value="Created as400tap7"), \
             patch.object(gui.QMessageBox, "information"), \
             patch.object(gui.Form, "run", choose):
            d.configure_lan()
        self.assertEqual(d.edit.config["lan"]["tap"], "as400tap7")
        self.assertEqual(self.chassis.read_bytes(), original)

    def test_disk_operations_capacity_updates_with_selection(self):
        original = self.chassis.read_bytes()
        with patch("solstice_media_manager.machine_state", return_value="stopped"):
            d = gui.HardwareDialog(None, self.vm, sys.executable, self.root)
        self.addCleanup(d.deleteLater)
        table = d.category_tables["Disk units"]
        self.assertEqual(table.horizontalHeaderItem(2).text(), "Capacity")
        self.assertEqual(table.item(0, 2).text(), hw.capacity_label(hw.CISC_DISKS["6103-030"]))
        def inspect(form):
            operation, disk_type = form.findChildren(gui.QComboBox)
            capacity = form.findChild(gui.QLabel, "diskCapacity")
            self.assertIsNotNone(capacity)
            for kind in ("6602-030", "6103-030", "6607-030"):
                disk_type.setCurrentText(kind)
                self.assertEqual(capacity.text(), hw.capacity_label(hw.CISC_DISKS[kind])
                                 + f"; {hw.CISC_DISKS[kind]:,} sectors")
            operation.setCurrentText("Attach private image")
            self.assertIn(hw.capacity_label(hw.CISC_DISKS["6607-030"]), capacity.text())
            operation.setCurrentText("Select load source")
            self.assertFalse(disk_type.isEnabled())
            self.assertIn(hw.capacity_label(hw.CISC_DISKS["6103-030"]), capacity.text())
            return False
        with patch.object(gui.Form, "run", inspect):
            d.disks()
        self.assertEqual(self.chassis.read_bytes(), original)
        self.assertFalse(d.edit.diff())
        d.edit.add_disk(2, "6607-030", blank=True)
        d.refresh()
        self.assertEqual(table.rowCount(), 2)
        self.assertEqual(table.item(1, 2).text(), hw.capacity_label(hw.CISC_DISKS["6607-030"]))
        self.assertEqual(self.chassis.read_bytes(), original)

    def test_native_810_disk_dropdown_without_legacy_image(self):
        self.chassis.write_text(hw.chassis("810", 512, ["6607-050"],
                                           "6380-001", "3179-2", 2323)
                                .replace('image = "risc-i-base"\n', ""))
        with patch("solstice_media_manager.machine_state", return_value="stopped"):
            d = gui.HardwareDialog(None, self.vm, sys.executable, self.root)
        self.addCleanup(d.deleteLater)
        def inspect(form):
            operation, disk_type = form.findChildren(gui.QComboBox)
            self.assertEqual(disk_type.count(), len(hw.RISC_DISKS))
            disk_type.setCurrentText("6718-050")
            self.assertIn(hw.capacity_label(hw.RISC_DISKS["6718-050"]),
                          form.findChild(gui.QLabel, "diskCapacity").text())
            self.assertTrue(form.buttons.button(gui.QDialogButtonBox.StandardButton.Ok).isEnabled())
            return False
        with patch.object(gui.Form, "run", inspect):
            d.disks()
        self.assertFalse(d.edit.diff())

    def test_unknown_model_disk_dropdown_explains_and_disables_add(self):
        self.chassis.write_text(self.chassis.read_text().replace('model = "D02"', 'model = "UNKNOWN"')
                                .replace('image = "cisc-v3r2-tape"\n', ""))
        with patch("solstice_media_manager.machine_state", return_value="stopped"):
            d = gui.HardwareDialog(None, self.vm, sys.executable, self.root)
        self.addCleanup(d.deleteLater)
        def inspect(form):
            operation, disk_type = form.findChildren(gui.QComboBox)
            self.assertEqual(disk_type.count(), 0)
            self.assertIn("Unknown disk catalog", form.findChild(gui.QLabel, "diskCapacity").text())
            self.assertFalse(form.buttons.button(gui.QDialogButtonBox.StandardButton.Ok).isEnabled())
            operation.setCurrentText("Attach private image")
            self.assertFalse(form.buttons.button(gui.QDialogButtonBox.StandardButton.Ok).isEnabled())
            operation.setCurrentText("Detach (keep file)")
            self.assertTrue(form.buttons.button(gui.QDialogButtonBox.StandardButton.Ok).isEnabled())
            return False
        with patch.object(gui.Form, "run", inspect):
            d.disks()

    def test_guided_workstation_and_printer_add_and_remove(self):
        original = self.chassis.read_bytes()
        with patch("solstice_media_manager.machine_state", return_value="stopped"):
            d = gui.HardwareDialog(None, self.vm, sys.executable, self.root)
        self.addCleanup(d.deleteLater)
        with patch.object(gui.Form, "run", return_value=True):
            d.add_station()
            d.add_printer()
        self.assertEqual(d.edit.config["station"]["1.0"]["device"], "3179-2")
        self.assertEqual(d.edit.config["printer"]["3.0"]["output"], "printers/3.0")
        with patch.object(gui.Form, "run", return_value=True), patch("solstice_gui.error") as err:
            d.add_station()
            err.assert_called_once()
        self.assertEqual(len(d.edit.config["station"]), 2)
        with patch("solstice_gui.yes", return_value=True):
            d.remove_printer()
        self.assertNotIn("printer", d.edit.config)
        self.assertEqual(self.chassis.read_bytes(), original)

    def test_edit_printer_address_is_enabled_and_staged(self):
        self.chassis.write_text(self.chassis.read_text()
                                + '\n[printer."3.0"]\ndevice = "3812-1"\noutput = "printers/3.0"\n')
        original = self.chassis.read_bytes()
        with patch("solstice_media_manager.machine_state", return_value="stopped"):
            d = gui.HardwareDialog(None, self.vm, sys.executable, self.root)
        self.addCleanup(d.deleteLater)

        def change_address(form):
            # An editable device combo also has a line edit; identify fields by labels.
            fields = {}
            for i in range(form.form.rowCount()):
                label = form.form.itemAt(i, gui.QFormLayout.ItemRole.LabelRole)
                field = form.form.itemAt(i, gui.QFormLayout.ItemRole.FieldRole)
                if label and field:
                    fields[label.widget().text()] = field.widget()
            address, output = fields["Twinax address"], fields["Output path"]
            self.assertFalse(address.isReadOnly())
            address.setText("4.0")
            self.assertEqual(output.text(), "printers/3.0")
            return True

        with patch.object(gui.Form, "run", change_address):
            d.configure_station("3.0", printer=True)
        self.assertNotIn("3.0", d.edit.config["printer"])
        self.assertEqual(d.edit.config["printer"]["4.0"]["output"], "printers/3.0")
        self.assertEqual(self.chassis.read_bytes(), original)

    def test_hardware_preview_does_not_save(self):
        original = self.chassis.read_bytes()
        with patch("solstice_media_manager.machine_state", return_value="stopped"):
            d = gui.HardwareDialog(None, self.vm, sys.executable, self.root)
        self.addCleanup(d.deleteLater)
        d.change("machine", "main_store", 16)
        self.assertIn("+main_store = 16", d.diff.toPlainText())
        self.assertEqual(self.chassis.read_bytes(), original)


    def test_hardware_close_action_tracks_changes(self):
        dialog = gui.HardwareDialog(None, self.vm, sys.executable, self.root)
        self.addCleanup(dialog.deleteLater)
        original = dialog.edit.text
        self.assertEqual(dialog.save_close_button.text(), "Close")
        dialog.stage_raw_text(original + "\n# staged comment\n")
        self.assertEqual(dialog.save_close_button.text(), "Save && Close")
        self.assertEqual(dialog.save_close_button.accessibleName(), "Save & Close")
        dialog.stage_raw_text(original)
        self.assertEqual(dialog.save_close_button.text(), "Close")
        with patch.object(dialog.edit, "commit") as commit, patch.object(gui, "yes") as confirm:
            dialog.save_close_button.click()
            commit.assert_not_called()
            confirm.assert_not_called()
        self.assertEqual(dialog.result(), gui.QDialog.DialogCode.Accepted)

    def test_hardware_save_close_routes_to_commit_not_cancel(self):
        dialog = gui.HardwareDialog(None, self.vm, sys.executable, self.root)
        self.addCleanup(dialog.deleteLater)
        original = dialog.edit.text
        dialog.stage_raw_text(original + "\n# staged comment\n")
        with patch.object(gui, "yes", return_value=True), patch.object(dialog, "work") as work:
            dialog.save_close_button.click()
            work.assert_called_once_with(dialog.edit.commit, dialog.saved)
        self.assertEqual(dialog.edit.text, original + "\n# staged comment\n")
        self.assertEqual(self.chassis.read_text(), original)

    def test_hardware_cancel_closes_dialog(self):
        original = self.chassis.read_bytes()
        with patch("solstice_media_manager.machine_state", return_value="stopped"):
            d = gui.HardwareDialog(None, self.vm, sys.executable, self.root)
        self.addCleanup(d.deleteLater)
        d.show()
        d.reject()
        self.assertFalse(d.isVisible())
        self.assertEqual(d.result(), gui.QDialog.DialogCode.Rejected)
        self.assertEqual(self.chassis.read_bytes(), original)

    def test_hardware_cancel_discards_only_after_confirmation(self):
        original = self.chassis.read_bytes()
        with patch("solstice_media_manager.machine_state", return_value="stopped"):
            d = gui.HardwareDialog(None, self.vm, sys.executable, self.root)
        self.addCleanup(d.deleteLater)
        d.change("machine", "main_store", 16)
        d.show()
        with patch("solstice_gui.yes", return_value=False):
            d.reject()
        self.assertTrue(d.isVisible())
        with patch("solstice_gui.yes", return_value=True):
            d.reject()
        self.assertFalse(d.isVisible())
        self.assertEqual(d.result(), gui.QDialog.DialogCode.Rejected)
        self.assertEqual(self.chassis.read_bytes(), original)

    def test_hardware_saved_callback_accepts_dialog(self):
        with patch("solstice_media_manager.machine_state", return_value="stopped"):
            d = gui.HardwareDialog(None, self.vm, sys.executable, self.root)
        self.addCleanup(d.deleteLater)
        d.show()
        with patch("solstice_gui.QMessageBox.information"):
            d.saved(self.vm / "chassis.toml.bak-test")
        self.assertFalse(d.isVisible())
        self.assertEqual(d.result(), gui.QDialog.DialogCode.Accepted)


    def test_notes_editor_fixed_font_and_preserves_columns(self):
        import solstice_lineage as lineage
        initial = "ID       Product                    Release\n5738SS1  OS/400                     V2R3M0"
        updated = initial + "\n5738RG1  RPG/400                    V2R3M0\n\tIndented"
        data = lineage.ensure(self.vm)
        data["notes"] = initial
        lineage.write(self.vm, data)
        window = gui.Manager(self.settings_path)
        self.addCleanup(self.dispose_widget, window)

        def exercise(result):
            opened = []
            def execute(dialog):
                opened.append(dialog.windowTitle())
                self.assertEqual(dialog.windowTitle(), "VM notes")
                editor = dialog.findChild(gui.QPlainTextEdit)
                self.assertIsNotNone(editor)
                self.assertEqual(editor.font().family(), gui.appearance.fixed_font().family())
                self.assertEqual(editor.lineWrapMode(), gui.QPlainTextEdit.LineWrapMode.NoWrap)
                self.assertFalse(editor.isReadOnly())
                self.assertEqual(editor.toPlainText(), initial)
                editor.setPlainText(updated)
                return result
            # Manager.notes catches exceptions and normally opens a modal error
            # dialog. Re-raise in tests so a construction error fails immediately
            # instead of hanging the offscreen test runner.
            with patch.object(gui.Form, "exec", execute), \
                 patch.object(gui, "error", side_effect=lambda parent, exc: self.fail(str(exc))):
                window.notes()
                self.assertEqual(opened, ["VM notes"])

        exercise(gui.QDialog.DialogCode.Rejected)
        self.assertEqual(lineage.read(self.vm)["notes"], initial)
        exercise(gui.QDialog.DialogCode.Accepted)
        self.assertEqual(lineage.read(self.vm)["notes"], updated)
        self.assertEqual(window.pages["Notes"].toPlainText(), updated)
        self.assertEqual(lineage.read(self.vm)["id"], data["id"])

    def test_target_os_edit_updates_inventory_and_preserves_lineage(self):
        import solstice_lineage as lineage
        original = self.chassis.read_bytes()
        initial = lineage.ensure(self.vm)
        window = gui.Manager(self.settings_path)
        self.addCleanup(self.dispose_widget, window)
        with patch("solstice_gui.QInputDialog.getItem", return_value=("V3R1", True)):
            window.target_os()
        data = lineage.read(self.vm)
        self.assertEqual(data["id"], initial["id"])
        self.assertEqual(data["target_os400_release"], "V3R1")
        self.assertEqual(window.inventory.item(0, 2).text(), "V3R1")
        with patch("solstice_gui.QInputDialog.getItem", return_value=("Unknown", True)):
            window.target_os()
        self.assertIsNone(lineage.read(self.vm)["target_os400_release"])
        self.assertEqual(self.chassis.read_bytes(), original)


    def test_remote_hosts_stage_and_preserve_settings(self):
        profile = gui.remote_hosts.HostProfile("Lab", "user@solstice-server.example")
        d = gui.RemoteHostsDialog(None, self.settings)
        self.addCleanup(d.deleteLater)
        self.assertEqual(d.table.rowCount(), 0)
        self.assertFalse(d.inspect.isEnabled())
        d.profiles["Lab"] = profile.record()
        d.refresh("Lab")
        self.assertEqual(d.table.rowCount(), 1)
        self.assertTrue(d.inspect.isEnabled())
        self.assertNotIn("Lab", core.load_settings(self.settings_path).get("remote_hosts", {}))
        fresh = core.load_settings(self.settings_path)
        fresh["terminal"]["name"] = "Preserved"
        d.apply_to(fresh)
        self.assertEqual(fresh["remote_hosts"]["Lab"], profile.record())
        self.assertEqual(fresh["terminal"]["name"], "Preserved")
        core.save_settings(self.settings_path, fresh)
        self.assertEqual(core.load_settings(self.settings_path)["remote_hosts"]["Lab"], profile.record())

    def test_build_manager_stages_changes_and_preserves_vm_paths(self):
        import shutil
        binary = self.root / "alternate-solstice"
        shutil.copy2(sys.executable, binary)
        self.settings["builds"] = {"Working": sys.executable, "Experimental": str(binary),
                                   "Missing": str(self.root / "missing")}
        key = str(self.vm.resolve())
        remembered = {"build": "Working", "executable": sys.executable}
        self.settings["vm_builds"] = {key: remembered.copy()}
        core.save_settings(self.settings_path, self.settings)
        original = self.settings_path.read_bytes()
        d = gui.BuildsDialog(None, self.settings)
        self.addCleanup(d.deleteLater)
        self.assertEqual(d.table.rowCount(), 3)
        def select(name):
            for i in range(d.table.rowCount()):
                if d.table.item(i, 0).text() == name:
                    d.table.selectRow(i)
                    return
            self.fail("Missing build row: " + name)
        select("Missing")
        self.assertFalse(d.default_button.isEnabled())
        self.assertIn("Missing", d.table.item(d.table.currentRow(), 1).text())
        select("Working")
        self.assertEqual(d.table.item(d.table.currentRow(), 2).text(), "Yes")
        self.assertEqual(d.table.item(d.table.currentRow(), 3).text(), "1")
        select("Experimental")
        d.set_default()
        self.assertEqual(d.default, str(binary))
        with patch("solstice_gui.yes", return_value=True):
            select("Working")
            d.remove_build()
        self.assertNotIn("Working", d.registered)
        def rename(form):
            name, path = form.findChildren(gui.QLineEdit)
            self.assertEqual(name.text(), "Experimental")
            name.setText("New name")
            return True
        select("Experimental")
        with patch.object(gui.Form, "run", rename):
            d.edit_build()
        self.assertIn("New name", d.registered)
        self.assertNotIn("Experimental", d.registered)
        self.assertEqual(self.settings_path.read_bytes(), original)
        fresh = core.load_settings(self.settings_path)
        fresh["terminal"]["name"] = "Other change"
        d.apply_to(fresh)
        self.assertEqual(fresh["solstice"], str(binary))
        self.assertEqual(fresh["vm_builds"][key], remembered)
        self.assertEqual(fresh["terminal"]["name"], "Other change")
        self.assertEqual(fresh["builds"]["New name"], str(binary))
        self.assertTrue(binary.is_file())
        conflict = core.load_settings(self.settings_path)
        conflict["builds"]["Concurrent"] = sys.executable
        with self.assertRaisesRegex(ValueError, "changed externally"):
            d.apply_to(conflict)

    def test_build_discovery_deduplicates_and_registers_multiple(self):
        import shutil
        one, two = self.root / "build-one", self.root / "build-two"
        for binary in (one, two):
            shutil.copy2(sys.executable, binary)
        self.settings["builds"] = {"Checkout": sys.executable}
        d = gui.BuildsDialog(None, self.settings)
        self.addCleanup(d.deleteLater)
        def select_all(dialog):
            table = dialog.findChild(gui.QTableWidget)
            self.assertEqual(table.rowCount(), 2)
            table.selectAll()
            return gui.QDialog.DialogCode.Accepted
        candidates = [("Already registered", sys.executable), ("Checkout", str(one)),
                      ("Duplicate", str(one)), ("Other", str(two))]
        with patch("solstice_launcher.discover_builds", return_value=candidates), \
             patch.object(gui.QDialog, "exec", select_all):
            d.discover()
        self.assertEqual(d.registered, {"Checkout": sys.executable,
                                       "Checkout 2": str(one), "Other": str(two)})
        self.assertEqual(d.default, self.settings["solstice"])

    def test_d_ipl_can_select_optical_on_configured_vm(self):
        self.chassis.write_text(self.chassis.read_text() + '\n[optical]\ntype = "6320-002"\n')
        disc = self.root / "install.iso"
        disc.touch()
        tape = self.root / "old.tap"
        tape.touch()
        self.settings["boot"] = {str(self.vm.resolve()): {"ipl": "D", "tape": str(tape)}}
        core.save_settings(self.settings_path, self.settings)
        window = gui.Manager(self.settings_path)
        self.addCleanup(self.dispose_widget, window)
        def choose(dialog):
            fields = {dialog.form.itemAt(i, gui.QFormLayout.ItemRole.LabelRole).widget().text():
                      dialog.form.itemAt(i, gui.QFormLayout.ItemRole.FieldRole).widget()
                      for i in range(dialog.form.rowCount())
                      if dialog.form.itemAt(i, gui.QFormLayout.ItemRole.LabelRole)}
            fields["D IPL source"].setCurrentText("Optical")
            self.assertFalse(fields["Tape image"].isEnabled())
            fields["Optical disc image"].findChild(gui.QLineEdit).setText(str(disc))
            return True
        with patch.object(gui.Form, "run", choose), \
             patch.object(window, "show_preflight", return_value=False) as preflight, \
             patch.object(gui, "error") as failure:
            window.boot()
        failure.assert_not_called()
        preflight.assert_called_once_with(self.vm, sys.executable, "", "D", cdrom=str(disc))

    def test_media_action_opens_inline_panel_and_set_is_ordered(self):
        self.chassis.write_text(self.chassis.read_text() + '\n[optical]\ntype = "6320-002"\n')
        first = self.root / "z-first.iso"
        second = self.root / "a-second.iso"
        first.touch()
        second.touch()
        window = gui.Manager(self.settings_path)
        self.addCleanup(self.dispose_widget, window)
        self.assertEqual(window.actions["Tape"].text(), "Media")
        with patch.object(window, "poll_media"):
            window.removable_media()
            self.assertEqual(window.tabs.currentWidget(), window.media_page)
            panel = window.media_panel
            self.assertTrue(panel.configured("Tape"))
            self.assertTrue(panel.configured("Optical"))
            panel.choose_drive("Optical")
            panel.browser.select_path(str(first))
            panel.add_volume()
            panel.browser.select_path(str(second))
            panel.add_volume()
            self.assertEqual(panel.queue_paths(), [str(first), str(second)])
            panel.queue.setCurrentRow(1)
            panel.move_volume(-1)
            self.assertEqual(panel.queue_paths(), [str(second), str(first)])
            panel.choose_drive("Tape")
            self.assertEqual(panel.queue_paths(), [])
            panel.choose_drive("Optical")
            self.assertEqual(panel.queue_paths(), [str(second), str(first)])
            self.assertFalse(panel.mount.isEnabled())
            window.popout_media()
            self.assertIsNotNone(window.media_window)
            window.restore_media()
            self.assertIsNone(window.media_window)

    def test_stopped_vm_mount_stages_optical_for_ipl(self):
        from solstice_media_manager import DriveStatus
        self.chassis.write_text(self.chassis.read_text() + '\n[optical]\ntype = "6320-002"\n')
        disc = self.root / "install.iso"
        disc.touch()
        tape = self.root / "old.tap"
        tape.touch()
        self.settings["boot"] = {str(self.vm.resolve()): {"ipl": "D", "keyswitch": "M", "tape": str(tape)}}
        core.save_settings(self.settings_path, self.settings)
        window = gui.Manager(self.settings_path)
        self.addCleanup(self.dispose_widget, window)
        with patch.object(window, "poll_media"), patch.object(gui.media, "run_optical") as live:
            window.removable_media()
            panel = window.media_panel
            panel.choose_drive("Optical")
            panel.status = DriveStatus("stopped", "", None, None)
            panel.show_status()
            panel.browser.select_path(str(disc))
            self.assertTrue(panel.mount.isEnabled())
            self.assertEqual(panel.mount.text(), "Mount for IPL")
            panel.operate("load")
            self.assertIn("At next IPL: install.iso", panel.drive_status["Optical"].text())
            self.assertTrue(panel.eject.isEnabled())
            defaults = core.load_settings(self.settings_path)["boot"][str(self.vm.resolve())]
            self.assertEqual(defaults["cdrom"], str(disc))
            self.assertEqual(defaults["d_source"], "Optical")
            self.assertEqual(defaults["tape"], str(tape))
            self.assertEqual(defaults["ipl"], "D")
            def inspect(dialog):
                fields = {dialog.form.itemAt(i, gui.QFormLayout.ItemRole.LabelRole).widget().text():
                          dialog.form.itemAt(i, gui.QFormLayout.ItemRole.FieldRole).widget()
                          for i in range(dialog.form.rowCount())
                          if dialog.form.itemAt(i, gui.QFormLayout.ItemRole.LabelRole)}
                self.assertEqual(fields["D IPL source"].currentText(), "Optical")
                self.assertEqual(fields["Optical disc image"].findChild(gui.QLineEdit).text(), str(disc))
                return False
            with patch.object(gui.Form, "run", inspect):
                window.boot()
            panel.operate("eject")
            self.assertFalse(core.load_settings(self.settings_path)["boot"][str(self.vm.resolve())]["cdrom"])
            live.assert_not_called()

    def test_media_panel_mount_and_volume_navigation_states(self):
        from solstice_media_manager import DriveStatus, OpticalStatus, VM
        self.chassis.write_text(self.chassis.read_text() + '\n[optical]\ntype = "6320-002"\n')
        old = self.root / "first.iso"
        new = self.root / "second.iso"
        old.touch()
        new.touch()
        window = gui.Manager(self.settings_path)
        self.addCleanup(self.dispose_widget, window)
        with patch.object(window, "poll_media"):
            window.removable_media()
            panel = window.media_panel
            panel.choose_drive("Optical")
            panel.update_set([str(old), str(new)])
            panel.status = DriveStatus("running", sys.executable,
                                       VM(self.vm, 2323, "running", True),
                                       OpticalStatus(str(old), "FIRST"), session="/session")
            panel.show_status()
            panel.browser.select_path(str(new))
            self.assertIn("first.iso", panel.drive_status["Optical"].text())
            self.assertTrue(panel.mount.isEnabled())
            self.assertTrue(panel.next.isEnabled())
            self.assertFalse(panel.prev.isEnabled())
            with patch.object(panel, "operate") as operate:
                panel.advance(1)
                operate.assert_called_once_with("load", str(new), exchange=True)
            panel.status = DriveStatus("running", sys.executable, None, OpticalStatus(str(old)))
            panel.show_status()
            self.assertFalse(panel.mount.isEnabled())

    def test_ipl_build_selection_promotes_default(self):
        self.settings["builds"] = {"Experimental": sys.executable}
        core.save_settings(self.settings_path, self.settings)
        window = gui.Manager(self.settings_path)
        self.addCleanup(self.dispose_widget, window)
        window.builds.setCurrentText("Default")

        def select_build(dialog):
            field = next(dialog.form.itemAt(i, gui.QFormLayout.ItemRole.FieldRole).widget()
                         for i in range(dialog.form.rowCount())
                         if dialog.form.itemAt(i, gui.QFormLayout.ItemRole.LabelRole)
                         and dialog.form.itemAt(i, gui.QFormLayout.ItemRole.LabelRole).widget().text() == "Build")
            self.assertEqual(field.currentText(), "Default")
            self.assertEqual(field.findText("Experimental"), 1)
            field.setCurrentText("Experimental")
            return True

        def run_job(label, fn, callback=None):
            self.assertEqual(label, "IPL")
            fn()

        from unittest.mock import Mock
        with patch("solstice_media_manager.machine_state", return_value="stopped"), \
             patch.object(gui.Form, "run", select_build), \
             patch("solstice_gui.yes", return_value=True), \
             patch("solstice_network.preflight", return_value=[]), \
             patch("solstice_gui.error") as failure, \
             patch.object(window, "job", side_effect=run_job), \
             patch("solstice_launcher.boot_background", return_value=(Mock(pid=1234), self.vm / "test.log")) as boot, \
             patch("solstice_launcher.maybe_launch_terminal"):
            window.boot()
        failure.assert_not_called()
        self.assertEqual(boot.call_args.args[3:5], ("Experimental", sys.executable))
        self.assertTrue(boot.call_args.kwargs["remember_default"])
        self.assertEqual(window.builds.currentText(), "Default")


    def test_ipl_skip_native_preference_remembered_per_vm(self):
        window = gui.Manager(self.settings_path)
        self.addCleanup(self.dispose_widget, window)
        key = str(self.vm.resolve())
        other = str((self.root / "other-vm").resolve())

        def dialog_choice(expected, selected, accepted=True):
            def run(dialog):
                bypass = next(w for w in dialog.findChildren(gui.QCheckBox)
                              if "skip native Solstice" in w.text())
                self.assertEqual(bypass.isChecked(), expected)
                bypass.setChecked(selected)
                return accepted
            return run

        with patch("solstice_media_manager.machine_state", return_value="stopped"), \
             patch.object(window, "launch_reviewed_ipl") as launch:
            with patch.object(gui.Form, "run", dialog_choice(False, True)):
                window.boot()
            self.assertTrue(launch.call_args.kwargs["skip_native"])
            saved = core.load_settings(self.settings_path)
            self.assertIs(saved["boot"][key]["skip_native_validation"], True)
            self.assertNotIn(other, saved["boot"])
            # Even a subsequent boot-default update must retain the preference.
            core.remember_boot_options(saved, self.vm, "B", "N", "")
            core.save_settings(self.settings_path, saved)
            self.assertIs(core.load_settings(self.settings_path)["boot"][key]["skip_native_validation"], True)

        reopened = gui.Manager(self.settings_path)
        self.addCleanup(self.dispose_widget, reopened)
        with patch("solstice_media_manager.machine_state", return_value="stopped"), \
             patch.object(reopened, "launch_reviewed_ipl") as launch:
            with patch.object(gui.Form, "run", dialog_choice(True, False, accepted=False)):
                reopened.boot()
            launch.assert_not_called()
            self.assertIs(core.load_settings(self.settings_path)["boot"][key]["skip_native_validation"], True)
            with patch.object(gui.Form, "run", dialog_choice(True, False)):
                reopened.boot()
            self.assertFalse(launch.call_args.kwargs.get("skip_native", False))
            self.assertIs(core.load_settings(self.settings_path)["boot"][key]["skip_native_validation"], False)

    def test_ipl_confirmation_can_be_disabled_without_skipping_preflight(self):
        self.settings["confirm_ipl"] = False
        core.save_settings(self.settings_path, self.settings)
        window = gui.Manager(self.settings_path)
        self.addCleanup(self.dispose_widget, window)
        self.assertFalse(window.settings["confirm_ipl"])
        with patch("solstice_media_manager.machine_state", return_value="stopped"), \
             patch.object(gui.Form, "run", return_value=True), \
             patch.object(window, "show_preflight", return_value=False) as preflight, \
             patch("solstice_gui.yes") as confirm, patch.object(window, "job") as job:
            window.boot()
            preflight.assert_called_once()
            confirm.assert_not_called()
            job.assert_not_called()
            preflight.return_value = True
            window.boot()
            confirm.assert_not_called()
            job.assert_called_once()

    def test_ipl_default_confirmation_is_retained(self):
        window = gui.Manager(self.settings_path)
        self.addCleanup(self.dispose_widget, window)
        self.assertTrue(window.settings["confirm_ipl"])
        with patch("solstice_media_manager.machine_state", return_value="stopped"), \
             patch.object(gui.Form, "run", return_value=True), \
             patch.object(window, "show_preflight", return_value=True), \
             patch("solstice_gui.yes", return_value=False) as confirm, patch.object(window, "job") as job:
            window.boot()
            confirm.assert_called_once()
            job.assert_not_called()

    def test_background_launch_persists_default_only_after_spawn(self):
        from unittest.mock import Mock
        self.settings["solstice"] = "/old-default"
        self.settings["builds"] = {"Experimental": sys.executable}
        core.save_settings(self.settings_path, self.settings)
        with patch("solstice_media_manager.machine_state", return_value="stopped"), \
             patch.object(core, "port_is_available", return_value=True), \
             patch("solstice_builds._run", return_value="solstice 0.5.0"), \
             patch("solstice_builds.boot_panel_flags", return_value={"ipl"}), \
             patch.object(core.subprocess, "Popen", side_effect=OSError("cannot spawn")):
            with self.assertRaises(RuntimeError):
                core.boot_background(self.vm, self.settings, self.settings_path,
                                     "Experimental", sys.executable, "A", "N", remember_default=True)
        self.assertEqual(core.load_settings(self.settings_path)["solstice"], "/old-default")
        self.assertIsNone(core.remembered_vm_build(core.load_settings(self.settings_path), self.vm))
        with patch("solstice_media_manager.machine_state", return_value="stopped"), \
             patch.object(core, "port_is_available", return_value=True), \
             patch("solstice_builds._run", return_value="solstice 0.5.0"), \
             patch("solstice_builds.boot_panel_flags", return_value={"ipl"}), \
             patch.object(core.subprocess, "Popen", return_value=Mock(pid=1234)):
            core.boot_background(self.vm, self.settings, self.settings_path,
                                 "Experimental", sys.executable, "A", "N", remember_default=True)
        saved = core.load_settings(self.settings_path)
        self.assertEqual(len(saved["sessions"][-1]["build_metadata"]["sha256"]), 64)
        self.assertIn("clock_at_launch", saved["sessions"][-1])
        expected = str(Path(sys.executable).resolve())
        self.assertEqual(saved["solstice"], "/old-default")
        self.assertEqual(core.remembered_vm_build(saved, self.vm), ("Experimental", expected))
        other = self.root / "other-vm"
        self.assertIsNone(core.remembered_vm_build(saved, other))
        saved["solstice"] = "/new-global"
        saved["builds"].clear()
        core.save_settings(self.settings_path, saved)
        self.assertEqual(core.remembered_vm_build(core.load_settings(self.settings_path), self.vm),
                         ("Experimental", expected))

    def test_ipl_prefers_vm_build_and_allows_explicit_replacement(self):
        self.settings["vm_builds"] = {str(self.vm.resolve()): {
            "build": "Removed alias", "executable": "/missing-build"}}
        core.save_settings(self.settings_path, self.settings)
        window = gui.Manager(self.settings_path)
        self.addCleanup(self.dispose_widget, window)
        self.assertIn("/missing-build", window.pages["Overview"].toPlainText())
        self.assertIn("unavailable", window.pages["Overview"].toPlainText())

        def inspect_dialog(dialog):
            field = next(dialog.form.itemAt(i, gui.QFormLayout.ItemRole.FieldRole).widget()
                         for i in range(dialog.form.rowCount())
                         if dialog.form.itemAt(i, gui.QFormLayout.ItemRole.LabelRole)
                         and dialog.form.itemAt(i, gui.QFormLayout.ItemRole.LabelRole).widget().text() == "Build")
            self.assertIn("unavailable", field.currentText())
            self.assertEqual(tuple(field.currentData()), ("Removed alias", "/missing-build"))
            field.setCurrentText("Default")
            self.assertEqual(tuple(field.currentData()), ("Default", sys.executable))
            return False

        with patch("solstice_media_manager.machine_state", return_value="stopped"), \
             patch.object(gui.Form, "run", inspect_dialog), patch.object(window, "job") as job:
            window.boot()
            job.assert_not_called()
        self.assertEqual(core.remembered_vm_build(core.load_settings(self.settings_path), self.vm),
                         ("Removed alias", "/missing-build"))

    def test_stopped_vm_logs_include_native_sessions(self):
        operator = self.vm / "launcher-logs" / "boot-test.log"
        operator.parent.mkdir()
        operator.write_text("startup failure\n")
        trace = self.vm / "sessions" / "previous-ipl" / "trace.log"
        trace.parent.mkdir(parents=True)
        trace.write_text("native trace\n")
        window = gui.Manager(self.settings_path)
        self.addCleanup(self.dispose_widget, window)
        window.log()
        self.assertEqual(window.live_logs.files.count(), 2)
        self.assertEqual(window.live_logs.path(), operator)
        self.assertIn("startup failure", window.live_logs.view.toPlainText())
        operator.write_text("startup failure\nadditional output\n")
        window.live_logs.tick()
        self.assertIn("additional output", window.live_logs.view.toPlainText())

    def test_build_label_updates_after_setting_registered_default(self):
        self.settings["builds"] = {"Upstream": sys.executable}
        self.settings["solstice"] = "/old/solstice"
        core.save_settings(self.settings_path, self.settings)
        window = gui.Manager(self.settings_path)
        self.addCleanup(self.dispose_widget, window)
        self.assertIn("/old/solstice", window.build_path_report.toPlainText())
        def select_default(dialog):
            dialog.table.selectRow(0)
            dialog.set_default()
            return gui.QDialog.DialogCode.Accepted
        with patch.object(gui.BuildsDialog, "exec", select_default):
            window.manage_builds()
        self.assertEqual(core.load_settings(self.settings_path)["solstice"], sys.executable)
        self.assertEqual(window.build()[1], sys.executable)
        self.assertIn(sys.executable, window.build_path_report.toPlainText())
        self.assertEqual(window.default_identity.text(), "Same as selected")

    def test_successful_ipl_tab_selection_uses_global_preference(self):
        from unittest.mock import Mock
        window = gui.Manager(self.settings_path)
        self.addCleanup(self.dispose_widget, window)
        log = self.vm / "launcher-logs" / "boot.log"
        log.parent.mkdir(exist_ok=True)
        log.touch()
        for switch, widget in ((True, window.native_panel), (False, window.logs_page)):
            window.settings["control_panel"]["switch_after_ipl"] = switch
            process = Mock(pid=1234, **{"poll.return_value": None})
            with patch.object(window, "poll_boots"):
                window.boot_started((self.vm, process, log, 0))
            self.assertIs(window.tabs.currentWidget(), widget)

    def test_immediate_exit_selects_log_and_records_result(self):
        from unittest.mock import Mock
        import time
        log = self.vm / "launcher-logs" / "boot-failed.log"
        log.parent.mkdir()
        log.write_text("configuration rejected\n")
        self.settings["sessions"] = [{"vm": str(self.vm), "pid": 12345, "log": str(log)}]
        core.save_settings(self.settings_path, self.settings)
        window = gui.Manager(self.settings_path)
        self.addCleanup(self.dispose_widget, window)
        process = Mock(pid=12345)
        process.poll.return_value = 1
        with patch.object(window, "show_exit_diagnostic") as diagnostic:
            window.boot_started((self.vm, process, log, time.monotonic()))
        diagnostic.assert_called_once()
        self.assertEqual(window.live_logs.path(), log)
        self.assertIn("configuration rejected", window.live_logs.view.toPlainText())
        self.assertIn("status 1", window.live_logs.exit_status.text())
        self.assertEqual(core.load_settings(self.settings_path)["sessions"][-1]["returncode"], 1)
        self.assertNotIn(12345, window.boot_processes)


if __name__ == "__main__":
    unittest.main()
