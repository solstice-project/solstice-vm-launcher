"""Solstice VM Manager desktop review draft (optional PySide6 dependency)."""
import argparse
import hashlib
from contextlib import closing
import os
import shutil
import sqlite3
import ipaddress
import json
import re
from pathlib import Path
import sys
import time
import tomllib

import solstice_macos_identity as mac_identity

# Must precede Qt imports: Cocoa can cache the process name during startup.
if __name__ == "__main__":
    mac_identity.brand_process()

from PySide6.QtCore import QByteArray, QSize, Qt, QThread, QTimer, QUrl, Signal, QRectF, QSettings
from PySide6.QtGui import QAction, QActionGroup, QBrush, QColor, QDesktopServices, QTextCursor, QIcon, QPainter, QFontMetricsF
from PySide6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout, QFormLayout,
    QLabel, QLineEdit, QComboBox, QSpinBox, QCheckBox, QPushButton, QDialog,
    QDialogButtonBox, QMessageBox, QInputDialog, QFileDialog, QPlainTextEdit, QRadioButton, QButtonGroup,
    QTableWidget, QTableWidgetItem, QHeaderView, QSplitter, QListWidget, QListWidgetItem,
    QTabWidget, QAbstractItemView, QToolBar, QToolButton, QFrame, QMenu, QStackedWidget, QProgressBar, QSizePolicy, QWizard, QWizardPage, QScrollArea, QTabBar
)

import solstice_launcher as core
import solstice_builds as build_info
import solstice_updater as updater
import solstice_prerequisites as prerequisites
import solstice_rename as vm_rename
import solstice_media_manager as media
import solstice_lineage as lineage
from solstice_panel_terminal import NativePanel
import solstice_hardware as hw
import solstice_s38_storage as s38_storage
import solstice_lan_firmware as lan_firmware
import solstice_meridian as meridian
import solstice_logs as logs
import solstice_tape_scan as tape_scan
import solstice_src as src
import solstice_import as vm_import
import solstice_guest as guest
import solstice_console_focus as console_focus
import solstice_remote_import as remote_import
import solstice_remote_hosts as remote_hosts
import solstice_publish as publisher
import solstice_service_install as service_install
import solstice_remote_manager as remote_manager
import solstice_printer_output as printer_output
from solstice_remote_hardware import RemoteHardwareEdit
import solstice_network as net
import solstice_appearance as appearance
import solstice_process_monitor as activity
from solstice_qa_gui import Workspace as QAWorkspace
from solstice_editor import HardwareEdit, printer_rows, twinax_address


def combo(items, current=None):
    w = QComboBox()
    w.addItems([str(x) for x in items])
    if current is not None and w.findText(str(current)) >= 0:
        w.setCurrentText(str(current))
    return w


def spin(low, high, value):
    w = QSpinBox()
    w.setRange(low, high)
    w.setValue(value)
    return w


def checked(label, value=False):
    w = QCheckBox(label)
    w.setChecked(value)
    return w


def yes(parent, message):
    return QMessageBox.question(parent, "Confirm", message,
                                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                                QMessageBox.StandardButton.No) == QMessageBox.StandardButton.Yes


# Only these explicitly audited, non-destructive prompts can be suppressed.
# Missing or malformed settings default to asking. Never route safety prompts here.
DIALOG_PROMPTS = (
    ("create_vm", "Create a new VM", "Final confirmation after choosing the new VM configuration."),
    ("clone_vm", "Clone a VM", "Final confirmation after entering a clone name. Offline checks remain."),
    ("rename_vm", "Confirm and acknowledge VM renames", "Show final confirmation and successful completion after entering the new name. When unchecked, success appears in the status bar. Offline checks and errors remain."),
    ("archive_vm", "Archive or restore a VM", "Inventory visibility only; no files are moved or deleted."),
    ("protect_vm", "Protect a VM as a template", "Enable protection without another confirmation. Removing protection always requires confirmation."),
    ("remove_build", "Remove a build registration", "Stage removal of the registration, not the executable."),
    ("stage_remove_device", "Remove a staged hardware device", "Only removes it from the draft. Final hardware Apply still requires confirmation."),
    ("blank_tape", "Create a blank tape image", "Final confirmation after entering a filename. Existing files cannot be overwritten."),
    ("guest_shutdown_complete", "Show successful VM shutdown notification", "After verified guest power-off and VM lock release. When unchecked, the result appears in the status bar. Unverified shutdowns and errors are always shown."),
    ("routine_results", "Show routine completion dialogs", "Successful VM creation, cloning, console launch, import and blank tape creation. Results appear in the status bar when unchecked."),
)


def prompt_enabled(settings, key):
    if key not in {item[0] for item in DIALOG_PROMPTS}:
        raise ValueError("Not an optional dialog: " + key)
    values = settings.get("dialog_prompts", {})
    return not (isinstance(values, dict) and values.get(key) is False)


def prompt_manager(parent):
    while parent is not None:
        if isinstance(parent, Manager):
            return parent
        parent = parent.parentWidget()
    return None


def optional_confirm(parent, key, message):
    manager = prompt_manager(parent)
    if manager is not None and not prompt_enabled(manager.settings, key):
        return True
    return yes(parent, message)


def routine_result(parent, title, message, key="routine_results"):
    manager = prompt_manager(parent)
    if manager is not None and not prompt_enabled(manager.settings, key):
        text = title + ": " + str(message).replace("\\n", " · ")
        manager.statusBar().showMessage(text)
        manager.statusBar().setToolTip(text)
    else:
        QMessageBox.information(parent, title, str(message))


def guest_shutdown_result(parent, vm, result, failed=False):
    # Only suppress the explicitly verified successful outcome.
    success = not failed and result == "Guest powered off and released its VM lock."
    message = f"{vm.name}: {result}"
    parent.statusBar().showMessage(message)
    parent.statusBar().setToolTip(message)
    if not success or prompt_enabled(parent.settings, "guest_shutdown_complete"):
        parent.show_shutdown_notice(vm, result, success, failed)


def error(parent, exc):
    QMessageBox.critical(parent, "Operation failed", str(exc))


def pretty(data):
    return json.dumps(data, indent=2, default=str)


def viewer():
    w = QPlainTextEdit()
    w.setReadOnly(True)
    w.setFont(appearance.fixed_font())
    w.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
    return w


def file_field(parent, value="", directory=False, start_dir="", file_filter=""):
    field = QLineEdit(str(value))
    button = QPushButton("Browse…")
    def browse():
        initial = field.text().strip() or str(start_dir)
        if initial:
            initial = str(Path(initial).expanduser())
        if directory:
            selected = QFileDialog.getExistingDirectory(parent, "Select directory", initial)
        else:
            selected, _ = QFileDialog.getOpenFileName(parent, "Select file", initial, file_filter)
        if selected:
            field.setText(selected)
    button.clicked.connect(browse)
    row = QWidget()
    layout = QHBoxLayout(row)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.addWidget(field, 1)
    layout.addWidget(button)
    return row, field


class ImageLibrary(QWidget):
    """Shared searchable local image browser; names are relative to media root."""
    def __init__(self, root, kind):
        super().__init__()
        self.root = Path(root).expanduser().resolve()
        self.kind = kind
        self.entries = []
        self.recent = []
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        bar = QHBoxLayout()
        self.search = QLineEdit()
        self.search.setPlaceholderText("Search media names or volumes…")
        self.folder = QComboBox()
        self.folder.setMinimumContentsLength(12)
        bar.addWidget(self.search, 2)
        bar.addWidget(self.folder, 1)
        layout.addLayout(bar)
        self.images = QListWidget()
        layout.addWidget(self.images, 1)
        self.search.textChanged.connect(self.render)
        self.folder.currentTextChanged.connect(self.render)

    def reload(self, root, kind, recent=()):
        previous = self.selected_path()
        folder = self.folder.currentText()
        self.root = Path(root).expanduser().resolve()
        self.kind = kind
        self.recent = list(recent)
        if kind == "Tape":
            self.entries = [(str(t.path), f"VOL {t.volume} · {t.size / 1048576:.1f} MiB")
                            for t in media.list_tapes(self.root)]
        else:
            self.entries = []
            for path in core.discover_media(self.root, "optical"):
                try:
                    self.entries.append((str(path.resolve()), f"{path.stat().st_size / 1048576:.1f} MiB"))
                except OSError:
                    continue
        folders = sorted({self.directory(path) for path, _ in self.entries})
        self.folder.blockSignals(True)
        self.folder.clear()
        self.folder.addItems(["All folders", "Recent", *folders])
        if self.folder.findText(folder) >= 0:
            self.folder.setCurrentText(folder)
        self.folder.blockSignals(False)
        self.render()
        self.select_path(previous)

    def directory(self, path):
        try:
            return str(Path(path).parent.relative_to(self.root))
        except ValueError:
            return str(Path(path).parent)

    def render(self, *_):
        previous = self.selected_path()
        self.images.clear()
        folder = self.folder.currentText()
        query = self.search.text().casefold()
        entries = self.entries
        if folder == "Recent":
            known = dict(entries)
            entries = [(p, known.get(p, "Previously used")) for p in self.recent if Path(p).is_file()]
        for path, detail in entries:
            if folder not in ("All folders", "Recent", "") and self.directory(path) != folder:
                continue
            label = f"{Path(path).name}  |  {detail}  |  {self.directory(path)}"
            if query and query not in (label + " " + path).casefold():
                continue
            item = QListWidgetItem(label)
            item.setData(Qt.ItemDataRole.UserRole, path)
            item.setToolTip(path)
            self.images.addItem(item)
        self.select_path(previous)

    def select_path(self, path):
        if path:
            for i in range(self.images.count()):
                if self.images.item(i).data(Qt.ItemDataRole.UserRole) == path:
                    self.images.setCurrentRow(i)
                    break

    def selected_path(self):
        item = self.images.currentItem()
        return item.data(Qt.ItemDataRole.UserRole) if item else ""


def library_field(parent, settings, kind, value=""):
    filters = ("Tape images (*.tap *.TAP);;All files (*)" if kind == "Tape" else
               "Optical images (*.iso *.ISO *.iso.gz *.iso.bz2 *.udf *.UDF *.udf.gz *.udf.bz2);;All files (*)")
    root = settings.get("media_root") or core.default_media_root()
    row, field = file_field(parent, value, start_dir=root, file_filter=filters)
    button = QPushButton("Library…")
    def choose():
        dialog = Form(parent, "Select " + kind.lower() + " image")
        dialog.resize(760, 460)
        browser = ImageLibrary(root, kind)
        browser.reload(root, kind)
        browser.select_path(field.text())
        dialog.row("", browser)
        browser.images.itemDoubleClicked.connect(lambda _: dialog.accept())
        if dialog.run() and browser.selected_path():
            field.setText(browser.selected_path())
    button.clicked.connect(choose)
    row.layout().addWidget(button)
    return row, field


def tape_field(parent, settings, value=""):
    return file_field(parent, value,
                      start_dir=settings.get("media_root") or core.default_media_root(),
                      file_filter="Tape images (*.tap *.TAP);;All files (*)")


class Form(QDialog):
    def __init__(self, parent, title):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.resize(580, 300)
        self.layout = QVBoxLayout(self)
        self.layout.setContentsMargins(18, 18, 18, 18)
        self.layout.setSpacing(12)
        self.form = QFormLayout()
        self.form.setHorizontalSpacing(14)
        self.form.setVerticalSpacing(9)
        self.layout.addLayout(self.form)
        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        self.layout.addWidget(self.buttons)

    def row(self, name, widget):
        self.form.addRow(name, widget)
        return widget

    def run(self):
        return self.exec() == QDialog.DialogCode.Accepted


class DialogPreferences(Form):
    """Stage individual opt-outs; save only with the enclosing Settings dialog."""
    def __init__(self, parent, values):
        super().__init__(parent, "Dialog preferences")
        self.resize(740, 660)
        intro = QLabel("Checked items show their usual confirmation or result dialog. "
                       "Uncheck only the routine prompts you no longer need. "
                       "IPL confirmation is configured separately in Settings.")
        intro.setWordWrap(True)
        self.form.addRow(intro)
        scroll = QScrollArea(self)
        scroll.setWidgetResizable(True)
        scroll.setMinimumHeight(250)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        body = QWidget()
        options = QVBoxLayout(body)
        options.setContentsMargins(12, 8, 12, 8)
        options.setSpacing(8)
        self.options = {}
        for key, title, detail in DIALOG_PROMPTS:
            field = checked(title, prompt_enabled({"dialog_prompts": values}, key))
            self.options[key] = field
            options.addWidget(field)
            hint = QLabel(detail)
            hint.setWordWrap(True)
            hint.setObjectName("secondaryText")
            options.addWidget(hint)
        options.addStretch(1)
        scroll.setWidget(body)
        self.form.addRow(scroll)
        retained = QLabel("Always retained: errors, health warnings, guest shutdown, force stop, VM deletion, "
                          "unprotecting templates, live tape mount/eject, disk detach/load source, network "
                          "and machine identity warnings, hardware Apply, import plan review and unsaved-change protection.")
        retained.setWordWrap(True)
        self.form.addRow(retained)
        reset = self.buttons.addButton("Restore defaults", QDialogButtonBox.ButtonRole.ResetRole)
        reset.clicked.connect(lambda: [field.setChecked(True) for field in self.options.values()])

    def values(self):
        return {key: field.isChecked() for key, field in self.options.items()}


class ConsoleSettings(QWidget):
    """Shared, staged terminal editor for Settings and the setup wizard."""
    MODES = ("none", "custom", "tterm", "em34xx", *core.TN5250_CLIENTS)
    LABELS = ("No external terminal", "Custom terminal command",
              "TTerm for Linux — managed profiles", "em34xx — managed profiles",
              "5250ng — graphical client", "tn5250 — curses client")

    def __init__(self, settings, parent=None):
        super().__init__(parent)
        self.settings = settings
        self.profiles = core.terminal_profiles(settings)
        self.mode = core.terminal_mode(settings)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.terminal_mode = combo(self.LABELS, self.LABELS[self.MODES.index(self.mode)])
        layout.addWidget(QLabel("Terminal emulator"))
        layout.addWidget(self.terminal_mode)

        def section(title):
            frame = QFrame()
            frame.setObjectName("setupCard")
            box = QVBoxLayout(frame)
            label = QLabel(title)
            label.setObjectName("setupCardTitle")
            box.addWidget(label)
            form = QFormLayout()
            form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
            box.addLayout(form)
            layout.addWidget(frame)
            return frame, form, box

        def note(box, text):
            label = QLabel(text)
            label.setWordWrap(True)
            label.setTextFormat(Qt.TextFormat.PlainText)
            box.addWidget(label)

        custom = self.profiles["custom"]
        self.terminal_fields, form, box = section("Custom terminal")
        self.terminal_name = QLineEdit(custom.get("name", ""))
        self.terminal_cmd = QLineEdit(custom.get("command", ""))
        form.addRow("Terminal name", self.terminal_name)
        form.addRow("Command template", self.terminal_cmd)
        note(box, "Use the installed client's command syntax. Placeholders: {host}, {port}, "
                  "{address}, {terminal_type}, {vm_name}, {target_os}. Include {port} or {address}.")

        managed = self.profiles["tterm"]
        self.tterm_fields, form, box = section("TTerm for Linux")
        row, self.tterm_db = file_field(self, managed.get("db_path") or Path.home() / ".config/tterm/tterm.db")
        form.addRow("TTerm database", row)
        self.tterm_template = QComboBox()
        if managed.get("template"):
            self.tterm_template.addItem(managed["template"])
        form.addRow("Source profile", self.tterm_template)
        self.load_profiles_button = QPushButton("Read available profiles")
        self.load_profiles_button.clicked.connect(self.load_profiles)
        form.addRow(self.load_profiles_button)
        self.tterm_command = QLineEdit(managed["command"])
        form.addRow("TTerm launch command", self.tterm_command)
        note(box, 'Use ttermlinux -p "Solstice {target_os} - {port}". A working IBM 3179-2 '
                  "Telnet source profile and keyboard map are required. The database is read-only "
                  "during configuration; profiles are generated on console launch.")
        self.tterm_db.textChanged.connect(self.tterm_template.clear)

        self.em34xx_fields, form, box = section("em34xx")
        row, self.em34xx_exe = file_field(self, self.profiles["em34xx"]["command"])
        form.addRow("em34xx executable", row)
        note(box, "Install em34xx and the required terminal ROMs first. Profiles are selected "
                  "from the VM console model and endpoint; existing display preferences are preserved.")
        for device, model in core.EM34XX_MODELS.items():
            form.addRow(device, QLabel(model))

        self.tn5250_sections = {}
        self.tn5250_executables = {}
        for mode, install_url in core.TN5250_CLIENTS.items():
            fields, form, box = section(mode)
            self.tn5250_sections[mode] = fields
            row, executable = file_field(self, self.profiles[mode]["command"])
            self.tn5250_executables[mode] = executable
            executable.setPlaceholderText(f"Find {mode} on PATH")
            form.addRow("Client executable", row)
            if mode == "tn5250":
                row, self.tn5250_wrapper = file_field(self, self.profiles[mode].get("wrapper", ""))
                self.tn5250_wrapper.setPlaceholderText("Find xterm on PATH")
                form.addRow("Terminal wrapper", row)
                note(box, "Install xterm or select a wrapper that accepts -e PROGRAM ARG ... "
                          "and opens an interactive terminal window.")
            link = QLabel(f'<a href="{install_url}">Install {mode}</a>')
            link.setOpenExternalLinks(True)
            box.addWidget(link)

        self.none_note = QLabel("Connect manually without configuring an external terminal.")
        self.none_note.setWordWrap(True)
        layout.addWidget(self.none_note)
        self.auto_terminal = checked("Launch terminal after IPL",
                                     self.profiles.get(self.mode, {}).get("auto_launch", False))
        layout.addWidget(self.auto_terminal)
        prefs = core.plain_telnet_settings(settings)
        _, form, box = section("Plain Telnet — native twinax console")
        self.plain_app = combo(["auto", "gnome-terminal", "xterm"], prefs["application"])
        self.plain_font = QLineEdit(prefs["font"])
        self.plain_size = spin(8, 40, prefs["font_size"])
        self.plain_cols = spin(80, 240, prefs["columns"])
        self.plain_rows = spin(28, 100, prefs["rows"])
        self.plain_zoom = spin(75, 300, prefs["zoom"])
        self.plain_profile = QLineEdit(prefs["profile"])
        form.addRow("Terminal application", self.plain_app)
        form.addRow("GNOME zoom (%)", self.plain_zoom)
        form.addRow("GNOME profile (optional)", self.plain_profile)
        form.addRow("xterm font", self.plain_font)
        form.addRow("xterm font size (pt)", self.plain_size)
        form.addRow("Columns", self.plain_cols)
        form.addRow("Rows", self.plain_rows)
        note(box, "Automatic prefers GNOME Terminal when installed, otherwise xterm. GNOME fonts and colors follow its profile; zoom is relative to that profile. Independent of TN5250 client selection.")
        layout.addStretch(1)
        self.terminal_mode.currentIndexChanged.connect(self.update_terminal_mode)
        self.update_terminal_mode()

    def plain_configuration(self):
        return dict(application=self.plain_app.currentText(), font=self.plain_font.text().strip(),
                    font_size=self.plain_size.value(), columns=self.plain_cols.value(),
                    rows=self.plain_rows.value(), zoom=self.plain_zoom.value(),
                    profile=self.plain_profile.text().strip())

    def update_terminal_mode(self):
        new_mode = self.MODES[self.terminal_mode.currentIndex()]
        if self.mode != new_mode:
            if self.mode != "none":
                self.profiles[self.mode]["auto_launch"] = self.auto_terminal.isChecked()
            self.mode = new_mode
            self.auto_terminal.setChecked(self.profiles.get(new_mode, {}).get("auto_launch", False))
        self.terminal_fields.setVisible(new_mode == "custom")
        self.tterm_fields.setVisible(new_mode == "tterm")
        self.em34xx_fields.setVisible(new_mode == "em34xx")
        for mode, fields in self.tn5250_sections.items():
            fields.setVisible(new_mode == mode)
        self.none_note.setVisible(new_mode == "none")
        self.auto_terminal.setVisible(new_mode != "none")

    def load_profiles(self):
        try:
            previous = self.tterm_template.currentText()
            db = Path(self.tterm_db.text().strip()).expanduser().resolve()
            profiles = core.tterm_profiles(db)
            suitable = []
            with closing(core._sqlite_readonly(db)) as conn:
                conn.row_factory = sqlite3.Row
                for profile in profiles:
                    try:
                        core._tterm_template(conn, profile["name"])
                    except ValueError:
                        continue
                    suitable.append(profile["name"])
            self.tterm_template.clear()
            self.tterm_template.addItems(suitable)
            if previous in suitable:
                self.tterm_template.setCurrentText(previous)
            if not suitable:
                raise ValueError("No suitable IBM 3179-2 Telnet profiles with a valid keyboard map.")
        except (OSError, ValueError, sqlite3.Error) as exc:
            error(self, exc)

    def configuration(self):
        """Return active legacy fields plus independent drafts; validate only the active client."""
        mode = self.mode
        profiles = {key: dict(value) for key, value in self.profiles.items()}
        profiles["custom"].update(name=self.terminal_name.text().strip(),
                                  command=self.terminal_cmd.text().strip())
        profiles["tterm"].update(name="TTerm for Linux", command=self.tterm_command.text().strip(),
                                 db_path=self.tterm_db.text().strip(), template=self.tterm_template.currentText())
        profiles["em34xx"].update(name="em34xx", command=self.em34xx_exe.text().strip())
        for client, executable in self.tn5250_executables.items():
            profiles[client].update(name=client, command=executable.text().strip())
        profiles["tn5250"]["wrapper"] = self.tn5250_wrapper.text().strip()
        if mode != "none":
            profiles[mode]["auto_launch"] = self.auto_terminal.isChecked()
        tterm = dict(self.settings.get("tterm", {}), enabled=False)
        for key in ("db_path", "template", "prefix"):
            if key in profiles["tterm"]:
                tterm[key] = profiles["tterm"][key]
        if mode == "none":
            terminal = {"name": "", "command": "", "auto_launch": False}
        elif mode == "em34xx":
            terminal = core.em34xx_settings(profiles[mode]["command"], self.auto_terminal.isChecked())
        elif mode in core.TN5250_CLIENTS:
            current = profiles[mode]
            terminal = core.tn5250_client_settings(mode, current["command"], self.auto_terminal.isChecked(),
                                                   current.get("wrapper", ""))
        else:
            current = profiles[mode]
            command = current["command"]
            args = core.terminal_command(command, "127.0.0.1", 2325, Path("example-vm"))
            if not core.is_executable(str(Path(args[0]).expanduser())):
                raise ValueError("Terminal executable not found. Install it, correct its path, or select another terminal.")
            terminal = {"name": current["name"] or args[0], "command": command,
                        "auto_launch": self.auto_terminal.isChecked()}
            if mode == "tterm":
                core.tterm_managed_template(command)
                db = Path(tterm["db_path"]).expanduser().resolve()
                if not tterm["template"]:
                    raise ValueError("Read the TTerm profiles and select a source profile.")
                with closing(core._sqlite_readonly(db)) as conn:
                    conn.row_factory = sqlite3.Row
                    core._tterm_template(conn, tterm["template"])
                tterm.update(enabled=True, db_path=str(db))
                profiles["tterm"]["db_path"] = str(db)
        return terminal, tterm, profiles


class SetupWizard(QWizard):
    """Guide first-run configuration without writing until Finish."""
    def __init__(self, path, parent=None):
        super().__init__(parent)
        self.path = Path(path).expanduser()
        self.original = self.path.read_bytes() if self.path.exists() else None
        self.settings = core.load_settings(self.path)
        self.setWindowTitle("Solstice VM Manager — setup wizard")
        self.setObjectName("setupWizard")
        self.resize(840, 690)
        self.setMinimumSize(620, 480)
        app = QApplication.instance()
        theme_name = appearance.selected_theme(appearance.preferences(self.path))
        self.setup_theme = appearance.Theme(appearance.resolve_theme(theme_name, app))
        self.setPalette(self.setup_theme.palette())
        self.setStyleSheet(self.setup_stylesheet())
        self.setOption(QWizard.WizardOption.NoBackButtonOnStartPage)
        self.setButtonText(QWizard.WizardButton.FinishButton, "Save and open")
        self.setButtonText(QWizard.WizardButton.CancelButton, "Cancel setup")
        self.setButtonText(QWizard.WizardButton.NextButton, "Next →")
        self.setButtonText(QWizard.WizardButton.BackButton, "← Back")
        for role in (QWizard.WizardButton.NextButton, QWizard.WizardButton.FinishButton):
            self.button(role).setObjectName("setupPrimary")

        page, layout = self.page_with("Welcome to Solstice VM Manager",
            "Organize and operate IBM AS/400 virtual machines running under Solstice.")
        _, card = self.card(layout, "Before you begin", "Hardware")
        self.note(card, "Solstice is the emulator itself; this manager is a separate application. "
                  "On Linux and macOS the manager can download and build upstream Solstice automatically. OS/400 installation media and disk images "
                  "are not included. You can point the manager at existing machines or start with an empty VM folder.")
        _, card = self.card(layout, "What we'll configure", "Settings")
        self.note(card, "Your virtual machine folder, tape library, emulator executable, and optional "
                  "5250 terminal integration. You can go back at any time to change your choices.")
        _, card = self.card(layout, "Nothing changes until you finish", "Health")
        self.note(card, "No VM is created, started, imported, or modified by this wizard.")
        self.note(card, "Settings file: " + str(self.path), muted=True)

        page, layout = self.page_with("Virtual machines and installation media",
            "Choose where the manager will store your machines and find your installation media.")
        _, card = self.card(layout, "Virtual machine directory", "Hardware")
        self.note(card, "Each existing machine is a subdirectory containing chassis.toml and its associated storage.")
        row, self.vmroot = file_field(page, self.settings["vm_root"], True)
        card.addWidget(row)
        self.note(card, "Choose a filesystem with enough free space for disk images. Newly created and imported "
                  "VMs will be stored here.", muted=True)
        _, card = self.card(layout, "Media library directory", "Tape")
        self.note(card, "Your reusable library of OS/400 installation, backup, and other tape images (.tap).")
        row, self.mediaroot = file_field(page, self.settings["media_root"], True)
        card.addWidget(row)
        self.note(card, "This directory may be empty initially. The manager does not download media.", muted=True)
        self.create_dirs = checked("Create missing directories when I finish setup")
        layout.addWidget(self.create_dirs)
        self.paths_page = page

        page, layout = self.page_with("Solstice emulator",
            "Select the executable program that actually runs the virtual AS/400.")
        _, card = self.card(layout, "Let's set up your Solstice emulator", "Builds")
        discovered = core.is_executable(self.settings["solstice"])
        self.note(card, ("A Solstice executable was found. Use it as-is or choose another option."
                         if discovered else "We couldn't find a working Solstice emulator. Would you like the "
                         "manager to download and build Solstice and configure it automatically?"))
        self.build_now = QRadioButton("Yes — install and build Solstice (recommended)")
        self.existing_choice = QRadioButton("I already have a Solstice executable")
        self.defer_choice = QRadioButton("I'll configure Solstice later")
        self.emulator_choices = QButtonGroup(self)
        for choice in (self.build_now, self.existing_choice, self.defer_choice):
            self.emulator_choices.addButton(choice)
            card.addWidget(choice)
        self.build_now.setVisible(updater.supported())
        self.build_now.setEnabled(updater.supported())
        self.exe_row, self.exe = file_field(page, self.settings["solstice"])
        card.addWidget(self.exe_row)
        self.follow_upstream = checked("Use managed upstream instead (optional; this path is a fallback)",
                                       updater.supported() and self.original is not None
                                       and self.settings.get("follow_upstream", True))
        self.follow_upstream.setEnabled(updater.supported())
        card.addWidget(self.follow_upstream)
        self.build_choice_hint = self.note(card, "", muted=True)
        (self.existing_choice if discovered else self.build_now if updater.supported()
         else self.defer_choice).setChecked(True)
        for choice in (self.build_now, self.existing_choice, self.defer_choice):
            choice.toggled.connect(self.update_emulator_choice)
        self.exe.textChanged.connect(self.emulator_path_changed)
        self.update_emulator_choice()
        _, card = self.card(layout, "IPL confirmation", "IPL")
        self.confirm_ipl = checked("Confirm before starting an IPL (recommended)",
                                   self.settings.get("confirm_ipl", True))
        card.addWidget(self.confirm_ipl)
        self.note(card, "IPL (Initial Program Load) starts the emulated machine. "
                  "The manager retains its safety checks even when confirmation is disabled.", muted=True)
        self.exe_page = page

        page, layout = self.page_with("5250 console access",
            "Choose how to open an interactive IBM 5250 terminal for each virtual machine.")
        _, card = self.card(layout, "Terminal integration (optional)", "Console")
        self.console_settings = ConsoleSettings(self.settings, page)
        card.addWidget(self.console_settings)
        # Keep the wizard's existing public controls for validation and automation.
        for key in ("terminal_mode", "terminal_fields", "terminal_name", "terminal_cmd",
                    "auto_terminal", "em34xx_fields", "em34xx_exe", "tterm_fields",
                    "tterm_db", "tterm_template", "load_profiles_button"):
            setattr(self, key, getattr(self.console_settings, key))
        self.terminal_page = page

        page, layout = self.page_with("Desktop integration and review",
            "Review your choices before saving. You can return to any previous step.")
        _, card = self.card(layout, "Optional desktop integration", "Console")
        self.note(card, "Focus console raises an existing terminal window. GNOME Wayland uses the optional "
                  "Window Calls extension; X11 uses optional wmctrl. Neither is required to use the manager.")
        link = QLabel('<a href="https://extensions.gnome.org/extension/4724/window-calls/">Window Calls installation page</a>')
        link.setOpenExternalLinks(True)
        card.addWidget(link)
        self.review_sections = {}
        for key, title, icon in (("storage", "VMs and media", "Hardware"),
                                 ("emulator", "Emulator", "Builds"),
                                 ("terminal", "5250 terminal", "Console"),
                                 ("save", "What will be saved", "Health")):
            _, card = self.card(layout, title, icon)
            self.review_sections[key] = self.note(card, "")
        self.review_page = page
        self.currentIdChanged.connect(self.update_review)

    def setup_stylesheet(self):
        t = self.setup_theme
        return f"""
        QWizard#setupWizard, QWizard#setupWizard QWizardPage {{
            background: {t.bg}; color: {t.text};
        }}
        QWizard#setupWizard QLabel, QWizard#setupWizard QCheckBox, QWizard#setupWizard QRadioButton {{
            font-size: 11pt; color: {t.text}; background: transparent;
        }}
        QWizard#setupWizard QLabel#setupHeading {{
            font-size: 18pt; font-weight: 700; color: {t.title};
        }}
        QWizard#setupWizard QLabel#setupStep {{
            font-size: 10pt; font-weight: 700; color: {t.accent};
        }}
        QWizard#setupWizard QLabel#setupCardTitle {{
            font-size: 13pt; font-weight: 700; color: {t.title};
        }}
        QWizard#setupWizard QLabel#setupHint {{
            font-size: 10.5pt; color: {t.muted};
        }}
        QWizard#setupWizard QFrame#setupCard {{
            background: {t.surface}; border: 1px solid {t.border}; border-radius: 8px;
        }}
        QWizard#setupWizard QFrame#setupSegment {{
            background: {t.border}; border: none; border-radius: 2px;
        }}
        QWizard#setupWizard QFrame#setupSegment[active="true"] {{
            background: {t.accent};
        }}
        QWizard#setupWizard QScrollArea, QWizard#setupWizard QWidget#setupBody {{
            border: none; background: {t.bg};
        }}
        QWizard#setupWizard QLineEdit, QWizard#setupWizard QComboBox {{
            font-size: 11pt; min-height: 24px; padding: 5px 8px;
            color: {t.field}; background: {t.alt}; border: 1px solid {t.muted};
            border-radius: 4px;
        }}
        QWizard#setupWizard QLineEdit:focus, QWizard#setupWizard QComboBox:focus {{
            border: 2px solid {t.accent}; padding: 4px 7px;
        }}
        QWizard#setupWizard QPushButton {{
            font-size: 11pt; min-height: 24px; padding: 5px 13px;
            background: {t.raised}; color: {t.text}; border: 1px solid {t.border};
            border-radius: 4px;
        }}
        QWizard#setupWizard QPushButton#setupPrimary {{
            background: {t.selected}; color: {t.selected_text}; border: 1px solid {t.accent};
            font-weight: 600;
        }}
        QWizard#setupWizard QPushButton:hover, QWizard#setupWizard QPushButton:focus {{
            border-color: {t.accent};
        }}
        QWizard#setupWizard QPushButton:disabled {{
            background: {t.alt}; color: {t.muted}; border-color: {t.border};
        }}
        """

    def page_with(self, title, subtitle):
        page = QWizardPage()
        step = len(self.pageIds()) + 1
        outer = QVBoxLayout(page)
        outer.setContentsMargins(12, 8, 12, 8)
        outer.setSpacing(9)
        label = self.note(outer, f"STEP {step} OF 5")
        label.setObjectName("setupStep")
        progress = QHBoxLayout()
        progress.setSpacing(5)
        for index in range(1, 6):
            segment = QFrame()
            segment.setObjectName("setupSegment")
            segment.setProperty("active", index <= step)
            segment.setFixedHeight(4)
            progress.addWidget(segment, 1)
        outer.addLayout(progress)
        heading = self.note(outer, title)
        heading.setObjectName("setupHeading")
        self.note(outer, subtitle, muted=True)
        scroll = QScrollArea(page)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        body = QWidget()
        body.setObjectName("setupBody")
        layout = QVBoxLayout(body)
        layout.setContentsMargins(0, 4, 4, 4)
        layout.setSpacing(12)
        layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        scroll.setWidget(body)
        outer.addWidget(scroll, 1)
        self.addPage(page)
        return page, layout

    def card(self, layout, title, glyph):
        frame = QFrame()
        frame.setObjectName("setupCard")
        box = QVBoxLayout(frame)
        box.setContentsMargins(16, 13, 16, 13)
        box.setSpacing(9)
        header = QHBoxLayout()
        icon = QLabel()
        icon.setPixmap(self.setup_theme.icon(glyph).pixmap(QSize(24, 24)))
        header.addWidget(icon)
        label = QLabel(title)
        label.setObjectName("setupCardTitle")
        label.setWordWrap(True)
        header.addWidget(label, 1)
        box.addLayout(header)
        layout.addWidget(frame)
        return frame, box

    @staticmethod
    def note(layout, text, muted=False):
        label = QLabel(text)
        label.setTextFormat(Qt.TextFormat.PlainText)
        label.setWordWrap(True)
        label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        if muted:
            label.setObjectName("setupHint")
        layout.addWidget(label)
        return label

    def update_terminal_mode(self):
        self.console_settings.update_terminal_mode()

    def load_profiles(self):
        self.console_settings.load_profiles()

    def directories(self):
        roots = []
        for field in (self.vmroot, self.mediaroot):
            value = field.text().strip()
            if not value:
                raise ValueError("Choose both the VM and media directories.")
            path = Path(value).expanduser().resolve()
            if not path.is_dir():
                if path.exists() or not self.create_dirs.isChecked():
                    raise ValueError("Directory not found: " + str(path) +
                                     ". Choose an existing folder or allow creation of missing folders.")
                ancestor = next(p for p in path.parents if p.exists())
                if not ancestor.is_dir():
                    raise ValueError("A parent is not a directory: " + str(ancestor))
            roots.append(path)
        return roots

    def build_requested(self):
        return updater.supported() and self.build_now.isChecked()

    def emulator_path_changed(self, value):
        if value.strip() and not self.existing_choice.isChecked():
            self.existing_choice.setChecked(True)

    def update_emulator_choice(self, *_):
        existing = self.existing_choice.isChecked()
        self.exe_row.setVisible(existing)
        self.follow_upstream.setVisible(existing and updater.supported())
        if existing:
            hint = ("Select an existing executable file, often crates/target/release/solstice "
                    "in a Solstice checkout, rather than its source directory.")
        elif self.build_requested():
            hint = ("After Save and open, we'll check Git, Rust/Cargo and the C compiler and offer to "
                    "install any missing prerequisites with your permission. Then we'll download and "
                    "compile Solstice, show the live build log and configure the resulting executable. "
                    "Internet access is required; compilation may take several minutes.")
        else:
            hint = ("No emulator will be downloaded or built. You can configure it later; creating a "
                    "blank VM or starting a guest requires a working Solstice executable.")
        self.build_choice_hint.setText(hint)

    def executable(self):
        if not self.existing_choice.isChecked():
            return ""
        value = self.exe.text().strip()
        expanded = str(Path(value).expanduser()) if value else ""
        found = shutil.which(expanded) if expanded else None
        candidate = str(Path(found or expanded).resolve()) if expanded else ""
        if not candidate or not core.is_executable(candidate):
            raise ValueError("Select an existing executable Solstice binary.")
        return candidate

    def terminal_settings(self):
        terminal, tterm, _ = self.console_settings.configuration()
        return terminal, tterm

    def proposed_settings(self):
        vmroot, mediaroot = self.directories()
        terminal, tterm, profiles = self.console_settings.configuration()
        executable = self.executable()
        follow = self.follow_upstream.isChecked() if executable else self.build_requested()
        # Deferring the first build must not trigger a silent automatic download.
        auto_update = self.settings["auto_update"] if executable or follow else False
        return dict(self.settings, vm_root=str(vmroot), media_root=str(mediaroot),
                    solstice=executable, terminal=terminal, tterm=tterm,
                    terminal_profiles=profiles, plain_telnet=self.console_settings.plain_configuration(),
                    follow_upstream=follow, auto_update=auto_update,
                    confirm_ipl=self.confirm_ipl.isChecked())

    def validateCurrentPage(self):
        try:
            if self.currentPage() is self.paths_page:
                self.directories()
            elif self.currentPage() is self.exe_page:
                self.executable()
            elif self.currentPage() is self.terminal_page:
                self.terminal_settings()
            return True
        except (OSError, ValueError, sqlite3.Error) as exc:
            error(self, exc)
            return False

    def update_review(self, _):
        if self.currentPage() is not self.review_page:
            return
        try:
            s = self.proposed_settings()
            roots = [Path(s[key]) for key in ("vm_root", "media_root")]
            terminal_mode = core.terminal_mode(s)
            terminal_command = s["terminal"]["command"] or (
                f"{terminal_mode} on PATH" if terminal_mode in core.TN5250_CLIENTS else "None")
            sections = {
                "storage": ["VM directory: " + str(roots[0]),
                            "Existing VMs found: " + str(len(core.list_vms(roots[0]))),
                            "Media directory: " + str(roots[1])],
                "emulator": ["Solstice executable: " + (s["solstice"] or "Not configured"),
                             "Emulator setup: " + ("Download and build after setup" if self.build_requested()
                                                  else "Use selected executable" if s["solstice"]
                                                  else "Configure later"),
                             "Confirm IPL: " + ("Yes" if s["confirm_ipl"] else "No")],
                "terminal": ["Terminal: " + (s["terminal"]["name"] or "Not configured"),
                             "Launch command: " + terminal_command,
                             "Auto-launch: " + ("Yes" if s["terminal"]["auto_launch"] else "No")],
                "save": ["Directories to create: " +
                         (", ".join(str(p) for p in roots if not p.exists()) or "None"),
                         "Settings file: " + str(self.path)]
            }
            if s["tterm"]["enabled"]:
                sections["terminal"] += ["TTerm database: " + s["tterm"]["db_path"],
                                         "TTerm source profile: " + s["tterm"]["template"]]
            for key, lines in sections.items():
                self.review_sections[key].setText("\n".join(lines))
        except (OSError, ValueError, sqlite3.Error) as exc:
            for label in self.review_sections.values():
                label.clear()
            self.review_sections["save"].setText(str(exc))

    def accept(self):
        created = []
        try:
            settings = self.proposed_settings()
            current = self.path.read_bytes() if self.path.exists() else None
            if current != self.original:
                raise ValueError("Settings changed during setup. Cancel and reopen the wizard.")
            for key in ("vm_root", "media_root"):
                path = Path(settings[key])
                missing = []
                while not path.exists():
                    missing.append(path)
                    path = path.parent
                for directory in reversed(missing):
                    directory.mkdir()
                    created.append(directory)
            core.save_settings(self.path, settings)
        except (OSError, ValueError, sqlite3.Error) as exc:
            for directory in reversed(created):
                try:
                    directory.rmdir()
                except OSError:
                    pass
            error(self, exc)
            return
        super().accept()


def setup_needed(path):
    """A pre-existing CLI/GUI configuration is never replaced automatically."""
    return not Path(path).exists() and not Path(path).is_symlink()


class Worker(QThread):
    progress = Signal(str)

    def __init__(self, fn, parent, report_progress=False):
        super().__init__(parent)
        self.fn = fn
        self.report_progress = report_progress

    def run(self):
        try:
            self.result = self.fn(self.progress.emit) if self.report_progress else self.fn()
            self.failure = None
        except Exception as exc:
            self.result = None
            self.failure = str(exc)


class BuildPrerequisiteDialog(QDialog):
    """Check in a worker; authorize distro packages separately from the emulator build."""
    def __init__(self, parent, path):
        super().__init__(parent)
        self.setWindowTitle("Solstice build prerequisites")
        self.resize(760, 480)
        self.path = path
        self.worker = None
        self.report = None
        self.log = None
        layout = QVBoxLayout(self)
        self.status = QLabel("Checking Git, Rust/Cargo and the C compiler…")
        self.status.setWordWrap(True)
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(self.status)
        self.output = QPlainTextEdit()
        self.output.setReadOnly(True)
        layout.addWidget(self.output, 1)
        buttons = QHBoxLayout()
        self.install_button = QPushButton("Install missing packages")
        self.install_button.clicked.connect(self.install)
        self.copy_button = QPushButton("Copy terminal command")
        self.copy_button.clicked.connect(lambda: QApplication.clipboard().setText(self.report.command))
        self.retry_button = QPushButton("Check again")
        self.retry_button.clicked.connect(self.check)
        self.skip_button = QPushButton("Not now")
        self.skip_button.setDefault(True)
        self.skip_button.clicked.connect(self.reject)
        for button in (self.install_button, self.copy_button, self.retry_button, self.skip_button):
            buttons.addWidget(button)
        layout.addLayout(buttons)
        self.timer = QTimer(self)
        self.timer.setInterval(750)
        self.timer.timeout.connect(self.refresh_log)
        self.set_busy(True)
        QTimer.singleShot(0, self.check)

    def set_busy(self, busy):
        self.install_button.setEnabled(not busy and self.report is not None and self.report.can_install)
        self.copy_button.setEnabled(not busy and self.report is not None and bool(self.report.command))
        self.retry_button.setEnabled(not busy)
        self.skip_button.setEnabled(not busy)

    def start(self, fn):
        if self.worker is not None:
            return
        self.set_busy(True)
        self.worker = Worker(fn, self)
        self.worker.finished.connect(self.check_finished)
        self.worker.start()

    def check(self):
        self.timer.stop()
        self.log = None
        self.status.setText("Checking build prerequisites…")
        self.start(prerequisites.check)

    def install(self):
        if self.worker is not None or self.report is None or not self.report.can_install:
            return
        packages = self.report.missing
        # Only the displayed, fixed distro packages are elevated, via Polkit.
        message = ("Install these Ubuntu/Debian packages using your system package manager?\n\n"
                   + ", ".join(packages)
                   + "\n\nAdministrator authorization is required. These are system-wide packages. No Solstice or VM files will be changed.")
        if not yes(self, message):
            return
        self.log = updater.root_for(self.path) / "logs" / f"prerequisites-{time.time_ns()}.log"
        log = self.log
        self.status.setText("Installing approved packages — respond to the system authorization prompt…")
        self.timer.start()
        self.start(lambda: prerequisites.install(packages, log))

    def refresh_log(self):
        if self.log is not None and self.log.is_file():
            try:
                self.output.setPlainText(updater.log_tail(self.log))
                self.output.moveCursor(QTextCursor.MoveOperation.End)
            except OSError:
                pass

    def check_finished(self):
        worker = self.worker
        worker.wait()
        self.worker = None
        self.timer.stop()
        self.refresh_log()
        worker.deleteLater()
        if worker.failure:
            self.status.setText("Prerequisite check or installation did not complete. Check again or choose Not now.")
            self.output.appendPlainText(worker.failure)
            self.set_busy(False)
            return
        self.report = worker.result
        if self.report.ready:
            self.accept()
            return
        self.status.setText("Solstice needs the following build prerequisites before it can be compiled.")
        details = "\n\n".join(self.report.details)
        if self.report.command:
            details += "\n\nTerminal alternative:\n" + self.report.command
        if not self.report.can_install:
            details += "\n\nAutomatic package installation is unavailable on this host."
        details += ("\n\nIf the distro Rust is too old or a Rustup toolchain is missing, install a "
                    "current stable Rust toolchain for this user, then select Check again.")
        self.output.setPlainText(details)
        self.set_busy(False)

    def reject(self):
        if self.worker is None and self.skip_button.isEnabled():
            super().reject()


class UpstreamWorker(Worker):
    log_opened = Signal(str)

    def __init__(self, path, parent, force=False):
        super().__init__(lambda progress: updater.update(
            path, progress, force=force, log_opened=lambda log: self.log_opened.emit(str(log))),
            parent, report_progress=True)


class UpdateLogDialog(QDialog):
    """Non-modal, read-only view of this attempt's on-disk compiler output."""

    def __init__(self, parent):
        super().__init__(parent)
        self.setWindowTitle("Solstice — live build log")
        self.resize(1000, 600)
        self.path = None
        self.signature = None
        layout = QVBoxLayout(self)
        self.status = QLabel()
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.filename = QLabel()
        self.filename.setTextFormat(Qt.TextFormat.PlainText)
        self.filename.setWordWrap(True)
        self.filename.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(self.filename)
        self.output = QPlainTextEdit()
        self.output.setReadOnly(True)
        self.output.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        layout.addWidget(self.output, 1)
        actions = QHBoxLayout()
        self.full_log = QPushButton("Open full log")
        self.full_log.clicked.connect(self.open_full_log)
        self.folder = QPushButton("Open log folder")
        self.folder.clicked.connect(parent.open_update_log_folder)
        close = QPushButton("Close")
        close.clicked.connect(self.close)
        for button in (self.full_log, self.folder, close):
            actions.addWidget(button)
        layout.addLayout(actions)
        self.set_log(None)

    def set_log(self, path):
        path = Path(path) if path else None
        if path != self.path:
            self.path = path
            self.signature = None
            self.output.clear()
        self.filename.setText(str(path) if path else "No log available for this attempt yet.")
        self.full_log.setEnabled(path is not None)
        self.refresh_log()

    def refresh_log(self):
        if self.path is None:
            return
        try:
            st = self.path.stat()
            signature = (st.st_size, st.st_mtime_ns)
            if signature == self.signature:
                return
            text = updater.log_tail(self.path)
        except OSError as exc:
            self.filename.setText(f"{self.path} — {exc}")
            return
        self.signature = signature
        self.filename.setText(str(self.path))
        bar = self.output.verticalScrollBar()
        follow = bar.value() == bar.maximum()
        position = bar.value()
        self.output.setPlainText(text)
        bar.setValue(bar.maximum() if follow else min(position, bar.maximum()))

    def open_full_log(self):
        if self.path is not None:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.path)))


def approve_tap_activation(parent, name):
    plan = net.activation_plan(name)
    if yes(parent, f"Activate the existing NetworkManager profile for {name}?\n\n"
           "This applies the profile's saved network settings immediately, independently of VM changes. "
           "No profile will be recreated or edited. Administrator authorization may be requested.\n\n"
           + net.command_preview(plan.commands)):
        return plan
    return None


def execute_tap_plan(plan):
    if isinstance(plan, net.TapActivation):
        return net.activate_tap(plan)
    n, b, commands, persistent = plan
    return net.create_tap(n, b, commands, persistent=persistent)


def tap_plan_name(plan):
    return plan.name if isinstance(plan, net.TapActivation) else plan[0]


def tap_creation_plan(parent, required="", reserved=()):
    if not sys.platform.startswith("linux"):
        QMessageBox.information(parent, "Host network", "TAP creation is available on Linux only.")
        return None
    inventory = net.links()
    profiles = net.inactive_tap_profiles(inventory)
    if required in profiles:
        return approve_tap_activation(parent, required)
    d = Form(parent, "Host networking — create or reuse TAP")
    summary = "\n".join(f"{link.name}: {link.kind}, {'up' if link.up else 'down'}"
                        + (f", bridge {link.master}" if link.master else "")
                        for link in sorted(inventory.values(), key=lambda x: x.name))
    if profiles:
        summary += "\n" + "\n".join(f"{name}: inactive TAP profile" for name in sorted(profiles))
    view = viewer()
    view.setPlainText(summary)
    view.setMaximumHeight(150)
    d.row("Host interfaces", view)
    name = d.row("New TAP name", QLineEdit(required if required and required not in inventory else net.suggest_tap(inventory, [*reserved, *profiles])))
    bridges = sorted(link.name for link in inventory.values() if link.kind == "bridge")
    bridge = d.row("Attach to existing bridge", combo(["No bridge (isolated)", *bridges]))
    mode = d.row("Lifetime", combo(["Persistent — NetworkManager", "Temporary — until reboot"]))
    try:
        net.trusted_binary("nmcli")
    except ValueError:
        mode.setCurrentIndex(1)
        mode.setEnabled(False)
    hint = QLabel("Persistent requires NetworkManager and an active managed bridge if selected. "
                  "No existing bridge, physical NIC, IP address or route is reconfigured. "
                  "Choose the bridge explicitly for LAN/SNA connectivity. One administrator authorization. "
                  "Host changes are immediate, independent of staged VM changes.")
    hint.setWordWrap(True)
    d.row("", hint)
    if not d.run():
        return None
    n = name.text().strip()
    if n in profiles:
        return approve_tap_activation(parent, n)
    b = bridge.currentText() if bridge.currentIndex() > 0 else ""
    persistent = mode.currentIndex() == 0
    commands = net.creation_commands(n, b, persistent=persistent)
    if yes(parent, "Create host TAP using the following steps in one privileged operation?\n\n"
           + net.command_preview(commands) + "\n\nThis is a host change, not a VM configuration edit."):
        return n, b, commands, persistent
    return None


def tap_reserved_names(root):
    result = set()
    for vm in core.list_vms(root):
        try:
            name = net.required_tap(core.read_chassis(vm))
            if name:
                result.add(name)
        except (OSError, ValueError):
            continue
    return result


class TapProgress(QDialog):
    """Keep the nested hardware editor responsive during Polkit authentication."""
    def __init__(self, parent, plan):
        super().__init__(parent)
        self.setWindowTitle("Activating host TAP" if isinstance(plan, net.TapActivation) else "Creating host TAP")
        self.setWindowFlag(Qt.WindowType.WindowCloseButtonHint, False)
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel("Complete the administrator authorization if requested."))
        progress = QProgressBar()
        progress.setRange(0, 0)
        layout.addWidget(progress)
        self.worker = Worker(lambda: execute_tap_plan(plan), self)
        self.worker.finished.connect(self.complete)
        self.completed = False

    def reject(self):
        if self.completed:
            super().reject()

    def complete(self):
        self.completed = True
        self.accept()

    def run(self):
        self.worker.start()
        self.exec()
        self.worker.wait()
        if self.worker.failure:
            raise RuntimeError(self.worker.failure)
        return self.worker.result


class ConsoleThumbnail(QWidget):
    """Scale redacted text to the available area; no guest keyboard handling."""
    def __init__(self, parent=None):
        super().__init__(parent)
        self.capture = None
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setAccessibleName("Read-only console preview")

    def sizeHint(self):
        return QSize(480, 360)

    def minimumSizeHint(self):
        return QSize(80, 64)

    def screen_rect(self):
        """Largest centered 4:3 viewport; never stretch terminal glyphs."""
        width = min(float(self.width()), self.height() * 4 / 3)
        height = width * 3 / 4
        return QRectF((self.width() - width) / 2, (self.height() - height) / 2,
                      width, height)

    def set_capture(self, capture):
        self.capture = capture
        self.update()

    def paintEvent(self, event):
        p = QPainter(self)
        viewport = self.screen_rect()
        p.fillRect(self.rect(), self.palette().window())
        p.fillRect(viewport, QColor("#080e09"))
        p.setClipRect(viewport)
        if self.capture is None:
            p.end()
            return
        _, rows, cols, lines = self.capture
        font = appearance.fixed_font()
        font.setPixelSize(16)
        p.setFont(font)
        fm = QFontMetricsF(font)
        cw, ch = fm.horizontalAdvance("M"), fm.lineSpacing()
        scale = max(0.01, min((viewport.width() - 16) / (cols * cw),
                             (viewport.height() - 16) / (rows * ch)))
        p.translate(viewport.x() + (viewport.width() - cols * cw * scale) / 2,
                    viewport.y() + (viewport.height() - rows * ch * scale) / 2)
        p.scale(scale, scale)
        p.setPen(QColor("#75e995"))
        for i, line in enumerate(lines):
            p.drawText(0, int(i * ch + fm.ascent()), line[:cols])
        p.end()


class RemoteBrowseDialog(Form):
    def __init__(self, parent, prefs):
        super().__init__(parent, "Browse remote Solstice VMs")
        self.resize(700, 380)
        self.worker = None
        self.remote_rows = []
        self.archive_warning = ""
        self.host = self.row("SSH host / user@host", QLineEdit(prefs.value("import/ssh_host", "", type=str)))
        self.host.setPlaceholderText("user@hostname or SSH alias")
        self.ssh_port = self.row("SSH port", spin(1, 65535, prefs.value("import/ssh_port", 22, type=int)))
        self.directory = self.row("Remote VM root", QLineEdit(prefs.value("import/ssh_root", "~/solstice-vms", type=str)))
        self.browse = self.row("", QPushButton("List remote VMs"))
        self.browse.clicked.connect(self.load)
        self.include_archived = self.row("", checked("Include archived VMs", False))
        self.include_archived.toggled.connect(self.render_vms)
        self.vms = self.row("Remote VM", QComboBox())
        self.vms.currentIndexChanged.connect(self.update_ok)
        self.status = self.row("", QLabel("Connect with an existing SSH key or agent. The host key must already be trusted."))
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setText("Inspect selected VM")
        self.host.textChanged.connect(self.invalidate)
        self.directory.textChanged.connect(self.invalidate)
        self.ssh_port.valueChanged.connect(self.invalidate)
        self.update_ok()

    def connection(self):
        return remote_import.Connection(self.host.text().strip(), self.ssh_port.value())

    def invalidate(self, *_):
        self.remote_rows = []
        self.archive_warning = ""
        self.vms.clear()
        self.status.setText("List remote VMs to refresh the inventory.")
        self.update_ok()

    def update_ok(self, *_):
        row = self.vms.currentData()
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(
            self.worker is None and bool(row and row[2] == "stopped"))

    def load(self):
        if self.worker is not None:
            return
        try:
            connection = self.connection()
            directory = self.directory.text().strip()
            if not directory:
                raise ValueError("Enter the remote VM root directory")
            self.remote_rows = []
            self.archive_warning = ""
            self.vms.clear()
            self.status.setText("Connecting and listing remote VMs…")
            for widget in (self.host, self.ssh_port, self.directory, self.browse, self.include_archived, self.vms, self.buttons):
                widget.setEnabled(False)
            self.worker = Worker(lambda: remote_import.browse(connection, directory), self)
            self.worker.finished.connect(self.loaded)
            self.worker.start()
        except Exception as exc:
            self.status.setText(str(exc))

    def loaded(self):
        self.worker.wait()
        result, failure = self.worker.result, self.worker.failure
        self.worker.deleteLater()
        self.worker = None
        for widget in (self.host, self.ssh_port, self.directory, self.browse, self.include_archived, self.vms, self.buttons):
            widget.setEnabled(True)
        if failure:
            self.status.setText(failure)
        else:
            self.remote_rows = result["rows"]
            self.archive_warning = result["warning"]
            self.render_vms()
        self.update_ok()

    def render_vms(self, *_):
        if self.worker is not None:
            return
        previous = self.vms.currentData()
        self.vms.clear()
        hidden = 0
        for row in self.remote_rows:
            if row[3] is True and not self.include_archived.isChecked():
                hidden += 1
                continue
            archive = " / Archived" if row[3] is True else (" / Archive unknown" if row[3] is None else "")
            self.vms.addItem(f"{row[0]} — {row[2]}{archive}", row)
            if previous and previous[1] == row[1]:
                self.vms.setCurrentIndex(self.vms.count() - 1)
        message = f"{self.vms.count()} VM directories shown."
        if hidden:
            message += f" {hidden} archived hidden."
        message += " Select a stopped VM."
        if self.archive_warning:
            message += "\n" + self.archive_warning
        self.status.setText(message)
        self.update_ok()

    def reject(self):
        if self.worker is None:
            super().reject()

    def closeEvent(self, event):
        if self.worker is not None:
            event.ignore()
        else:
            super().closeEvent(event)


class RemoteHostsDialog(QDialog):
    """Manage saved deployment destinations and inspect them without remote writes."""
    def __init__(self, parent, settings):
        super().__init__(parent)
        self.setWindowTitle("Remote Solstice hosts")
        self.resize(930, 660)
        self.settings = settings
        self.original = dict(settings.get("remote_hosts", {}))
        self.profiles = dict(self.original)
        self.worker = None
        layout = QVBoxLayout(self)
        hint = QLabel("Save SSH destinations and inspect host readiness. No VM is copied, "
                      "no service is changed, and no administrator credentials are requested.")
        hint.setWordWrap(True)
        layout.addWidget(hint)
        self.table = HardwareDialog.make_table(["Profile", "SSH destination", "VM root", "Emulator", "Bridge", "Ports", "Systemd"])
        layout.addWidget(self.table, 1)
        actions = QHBoxLayout()
        self.add = QPushButton("Add host…")
        self.edit = QPushButton("Edit host…")
        self.remove = QPushButton("Remove profile")
        self.inspect = QPushButton("Inspect host")
        self.install_services = QPushButton("Install services…")
        self.manage_vms = QPushButton("Manage VMs…")
        self.copy = QPushButton("Copy report")
        for button, callback in [(self.add, self.add_profile), (self.edit, self.edit_profile),
                                 (self.remove, self.remove_profile), (self.inspect, self.inspect_host),
                                 (self.install_services, self.discover_deployments), (self.manage_vms, self.open_vm_manager), (self.copy, self.copy_report)]:
            actions.addWidget(button)
            button.clicked.connect(callback)
        layout.addLayout(actions)
        self.report = QPlainTextEdit()
        self.report.setReadOnly(True)
        layout.addWidget(self.report, 2)
        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Apply | QDialogButtonBox.StandardButton.Cancel)
        self.buttons.button(QDialogButtonBox.StandardButton.Apply).clicked.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        layout.addWidget(self.buttons)
        self.table.itemSelectionChanged.connect(self.update_actions)
        self.refresh()

    def selected(self):
        item = self.table.item(self.table.currentRow(), 0)
        return item.text() if item else None

    def changed(self):
        return self.profiles != self.original

    def refresh(self, selected=None):
        rows = [(name, f"{p.get('host', '')}:{p.get('ssh_port', 22)}", p.get("vm_root", ""),
                 p.get("executable", ""), p.get("bridge") or "None",
                 f"{p.get('port_start', '')}–{p.get('port_end', '')}", p.get("service_mode", ""))
                for name, p in sorted(self.profiles.items()) if isinstance(p, dict)]
        self.table.blockSignals(True)
        try:
            HardwareDialog.fill_table(self.table, rows)
            if selected:
                for i, row in enumerate(rows):
                    if row[0] == selected:
                        self.table.selectRow(i)
                        break
        finally:
            self.table.blockSignals(False)
        self.report.clear()
        self.update_actions()

    def update_actions(self):
        idle = self.worker is None
        has_profile = self.selected() in self.profiles
        for button in (self.edit, self.remove, self.inspect, self.install_services, self.manage_vms):
            button.setEnabled(idle and has_profile)
        self.add.setEnabled(idle)
        self.copy.setEnabled(idle and bool(self.report.toPlainText()))
        self.buttons.setEnabled(idle)
        self.buttons.button(QDialogButtonBox.StandardButton.Apply).setEnabled(idle and self.changed())
        self.table.setEnabled(idle)

    def profile_form(self, old_name=None):
        data = self.profiles.get(old_name, {})
        d = Form(self, "Edit remote host" if old_name else "Add remote host")
        name = d.row("Profile name", QLineEdit(old_name or ""))
        host = d.row("SSH alias or user@host", QLineEdit(data.get("host", "")))
        host.setPlaceholderText("user@solstice-server.example")
        port = d.row("SSH port", spin(1, 65535, data.get("ssh_port", 22)))
        root = d.row("Remote VM root", QLineEdit(data.get("vm_root", "~/solstice-vms")))
        exe = d.row("Remote emulator", QLineEdit(data.get("executable", "~/.local/bin/solstice")))
        bridge = d.row("Existing Linux bridge", QLineEdit(data.get("bridge", "")))
        first = d.row("First console TCP port", spin(1024, 65535, data.get("port_start", 9500)))
        last = d.row("Last console TCP port", spin(1024, 65535, data.get("port_end", 9599)))
        service = d.row("Systemd service mode", combo(["system", "user"], data.get("service_mode", "system")))
        direct = d.row("", checked("Prefer direct LAN listeners when publishing (all configured sockets)", data.get("direct_lan", False)))
        console_host = d.row("Direct console host (optional)", QLineEdit(data.get("console_host", "")))
        console_host.setPlaceholderText("Default: hostname from SSH destination")
        hint = QLabel("Use existing SSH keys/agent and a trusted host key. Paths are on the remote server. "
                      "Bridge and service choices are preferences for future publishing, not changes made now.")
        hint.setWordWrap(True)
        d.row("", hint)
        if not d.run():
            return
        try:
            profile = remote_hosts.HostProfile(name.text().strip(), host.text().strip(), port.value(),
                      root.text().strip(), exe.text().strip(), bridge.text().strip(),
                      first.value(), last.value(), service.currentText(), direct.isChecked(), console_host.text().strip())
            if profile.name != old_name and profile.name in self.profiles:
                raise ValueError("Profile name already exists")
            if old_name:
                del self.profiles[old_name]
            self.profiles[profile.name] = profile.record()
            self.refresh(profile.name)
        except Exception as exc:
            error(self, exc)

    def add_profile(self):
        self.profile_form()

    def edit_profile(self):
        if self.selected() in self.profiles:
            self.profile_form(self.selected())

    def remove_profile(self):
        name = self.selected()
        if name in self.profiles and yes(self, "Remove local profile " + name + "? No remote files or services are changed."):
            del self.profiles[name]
            self.refresh()

    def inspect_host(self):
        name = self.selected()
        try:
            profile = remote_hosts.HostProfile.from_record(name, self.profiles[name])
            self.report.setPlainText("Connecting to " + profile.host + " (read-only discovery)…")
            self.worker = Worker(lambda: remote_hosts.probe(profile), self)
            self.worker.finished.connect(self.inspected)
            self.update_actions()
            self.worker.start()
        except Exception as exc:
            error(self, exc)

    def inspected(self):
        self.worker.wait()
        result, failure = self.worker.result, self.worker.failure
        self.worker.deleteLater()
        self.worker = None
        self.report.setPlainText(failure if failure else json.dumps(result, indent=2, ensure_ascii=False))
        self.report.moveCursor(QTextCursor.MoveOperation.Start)
        self.update_actions()

    def open_vm_manager(self):
        try:
            name = self.selected()
            profile = remote_hosts.HostProfile.from_record(name, self.profiles[name])
            RemoteVMDialog(self, profile, self.settings).exec()
        except Exception as exc:
            error(self, exc)

    def discover_deployments(self):
        try:
            name = self.selected()
            profile = remote_hosts.HostProfile.from_record(name, self.profiles[name])
            self.report.setPlainText("Discovering published VMs…")
            self.worker = Worker(lambda: service_install.discover(profile), self)
            self.worker.finished.connect(lambda: self.deployments_found(profile))
            self.update_actions()
            self.worker.start()
        except Exception as exc:
            error(self, exc)

    def deployments_found(self, profile):
        self.worker.wait()
        result, failure = self.worker.result, self.worker.failure
        self.worker.deleteLater()
        self.worker = None
        self.update_actions()
        if failure:
            self.report.setPlainText(failure)
            return
        report, rows = result
        self.report.setPlainText(json.dumps(rows, indent=2))
        self.update_actions()
        if not rows:
            QMessageBox.information(self, "Published VMs", "No deployment manifests found.")
            return
        name, ok = QInputDialog.getItem(self, "Install published VM services", "Published VM",
                                        [row["name"] for row in rows], 0, False)
        if not ok:
            return
        row = next(r for r in rows if r["name"] == name)
        try:
            spec = service_install.specification(profile, report, row)
            d = Form(self, "Review service installation — " + name)
            d.resize(950, 720)
            preview = viewer()
            preview.setPlainText("\n\n".join("# " + name + "\n" + body
                                               for name, body in service_install.render_units(spec).items()))
            d.row("Generated units", preview)
            enable = d.row("", checked("Enable emulator startup at server boot", False))
            start = d.row("", checked("Start emulator immediately after installation", False))
            hint = QLabel("Defaults only install the new service files. Starting or enabling a copied guest "
                          "requires unique guest network identities. Shut down OS/400 normally before stopping its service. "
                          "The command will run in a terminal using one interactive sudo authorization; the launcher "
                          "does not capture the password. Existing services are never replaced.")
            hint.setWordWrap(True)
            d.row("", hint)
            d.buttons.button(QDialogButtonBox.StandardButton.Ok).setText("Review installation command")
            if not d.run():
                return
            spec = service_install.specification(profile, report, row, enable=enable.isChecked(), start=start.isChecked())
            command = service_install.install_command(profile, spec)
            import shlex
            shell_command = shlex.join(command)
            review = Form(self, "Run reviewed installation")
            review.resize(850, 500)
            summary = QLabel("Host: " + profile.host + "\nVM: " + name +
                             "\nEnable at boot: " + str(spec["enable"]) + "\nStart now: " + str(spec["start"]) +
                             "\nThe terminal will show the actual result. Reinspect the host afterward.")
            summary.setWordWrap(True)
            summary.setTextFormat(Qt.TextFormat.PlainText)
            review.row("", summary)
            command_view = viewer()
            command_view.setPlainText(shell_command)
            review.row("SSH command", command_view)
            copy = QPushButton("Copy command")
            copy.clicked.connect(lambda: QApplication.clipboard().setText(shell_command))
            review.row("", copy)
            terminal = shutil.which("x-terminal-emulator") if sys.platform.startswith("linux") else None
            review.buttons.button(QDialogButtonBox.StandardButton.Ok).setText("Open installation terminal")
            review.buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(bool(terminal))
            if review.run() and terminal:
                import subprocess
                script = shell_command + '\nrc=$?\nprintf "\\nInstallation command exit status: %s\\n" "$rc"\nprintf "Press Enter to close…"; read -r unused'
                subprocess.Popen([terminal, "-e", "/bin/sh", "-c", script], start_new_session=True)
        except Exception as exc:
            error(self, exc)

    def copy_report(self):
        QApplication.clipboard().setText(self.report.toPlainText())

    def reject(self):
        if self.worker is None:
            super().reject()

    def closeEvent(self, event):
        if self.worker is not None:
            event.ignore()
        else:
            super().closeEvent(event)

    def apply_to(self, settings):
        remote_hosts.update_profiles(settings, self.original, self.profiles)


class PrinterOutput(QWidget):
    """Live print-job history; read-only, no emulator interaction."""
    def __init__(self, parent=None, profile=None, history_prefs=None):
        super().__init__(parent)
        self.profile = profile
        self.history_prefs = history_prefs if history_prefs is not None else QSettings("Solstice", "Printer History")
        self.clear_state = {}
        self.last_snapshot = None
        self.target = None
        self.worker = None
        self.generation = 0
        self.pending = False
        self.current_path = ""
        self.rendered_path = ""
        layout = QVBoxLayout(self)
        self.status = QLabel("Select a VM")
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        selectors = QHBoxLayout()
        selectors.addWidget(QLabel("Printer"))
        self.printers = QComboBox()
        selectors.addWidget(self.printers, 1)
        selectors.addWidget(QLabel("Print job"))
        self.jobs = QComboBox()
        selectors.addWidget(self.jobs, 2)
        layout.addLayout(selectors)
        actions = QHBoxLayout()
        self.live = checked("Live refresh", True)
        self.latest = checked("Follow latest job", True)
        self.end = checked("Follow end", True)
        for control in (self.live, self.latest, self.end):
            actions.addWidget(control)
        refresh = QPushButton("Refresh")
        refresh.clicked.connect(self.request_refresh)
        actions.addWidget(refresh)
        self.clear_jobs = QPushButton("Clear jobs…")
        self.clear_jobs.setToolTip("Hide completed print jobs; original text and SCS files are kept")
        self.clear_jobs.setEnabled(False)
        self.clear_jobs.clicked.connect(self.confirm_clear_jobs)
        actions.addWidget(self.clear_jobs)
        copy = QPushButton("Copy displayed text")
        copy.clicked.connect(lambda: QApplication.clipboard().setText(self.view.toPlainText()))
        actions.addWidget(copy)
        path = QPushButton("Copy file path")
        path.clicked.connect(lambda: QApplication.clipboard().setText(self.current_path))
        actions.addWidget(path)
        actions.addStretch(1)
        layout.addLayout(actions)
        self.path_label = QLabel()
        self.path_label.setTextFormat(Qt.TextFormat.PlainText)
        self.path_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.path_label.setWordWrap(True)
        layout.addWidget(self.path_label)
        findbar = QHBoxLayout()
        self.show_cleared = checked("Show cleared jobs", False)
        findbar.addWidget(self.show_cleared)
        self.show_cleared.toggled.connect(self.follow_changed)
        self.search = QLineEdit()
        self.search.setPlaceholderText("Find in displayed output")
        findbar.addWidget(self.search, 1)
        find = QPushButton("Find next")
        find.clicked.connect(self.find_next)
        self.search.returnPressed.connect(self.find_next)
        findbar.addWidget(find)
        layout.addLayout(findbar)
        self.view = viewer()
        layout.addWidget(self.view, 1)
        self.printers.activated.connect(self.printer_changed)
        self.jobs.activated.connect(self.job_changed)
        self.latest.toggled.connect(self.follow_changed)
        self.timer = QTimer(self)
        self.timer.setInterval(3000 if profile else 1500)
        self.timer.timeout.connect(self.auto_tick)
        self.timer.start()

    def clear_preview(self):
        self.current_path = ""
        self.rendered_path = ""
        self.path_label.clear()
        self.view.clear()

    def history_key(self):
        if self.target is None:
            return None
        identity = ([self.profile.host, self.profile.ssh_port, self.profile.vm_root, self.target]
                    if self.profile else ["local", str(Path(self.target).resolve())])
        return "cleared/" + hashlib.sha256(json.dumps(identity).encode()).hexdigest()

    def invalidate_clear(self):
        self.last_snapshot = None
        self.clear_jobs.setEnabled(False)

    def confirm_clear_jobs(self, *_):
        data = self.last_snapshot
        if not data or not data["clearable_count"] or not data["printer"] or self.target is None:
            return
        generation = self.generation
        count = data["clearable_count"]
        if not yes(self, f"Clear {count:,} completed job(s) from printer {data['printer']} history?\n\n"
                   "Unfinished jobs and new output remain visible. Original .txt and .scs files stay on disk "
                   "to preserve numbering. Select Show cleared jobs to view older reports again."):
            return
        if generation != self.generation or self.target is None:
            return
        self.clear_state[data["printer"]] = {"folder": data["folder"], "before_ns": data["clear_before_ns"]}
        self.history_prefs.setValue(self.history_key(), json.dumps(self.clear_state))
        self.history_prefs.sync()
        self.generation += 1
        self.invalidate_clear()
        self.show_cleared.blockSignals(True)
        self.show_cleared.setChecked(False)
        self.show_cleared.blockSignals(False)
        self.latest.blockSignals(True)
        self.latest.setChecked(True)
        self.latest.blockSignals(False)
        self.jobs.clear()
        self.clear_preview()
        self.request_refresh()

    def set_target(self, target):
        if target == self.target:
            return
        self.target = target
        self.generation += 1
        self.invalidate_clear()
        self.clear_state = {}
        if target is not None:
            try:
                stored = json.loads(self.history_prefs.value(self.history_key(), "{}", type=str))
                if isinstance(stored, dict):
                    self.clear_state = {k: v for k, v in stored.items() if isinstance(v, dict)}
            except (ValueError, TypeError):
                pass
        self.printers.clear()
        self.jobs.clear()
        self.clear_preview()
        self.status.setText("Select a VM" if target is None else "Waiting to load print jobs")
        self.request_refresh()

    def showEvent(self, event):
        super().showEvent(event)
        self.request_refresh()

    def auto_tick(self):
        if self.isVisible() and self.live.isChecked():
            self.tick()

    def request_refresh(self, *_):
        if self.target is not None and self.isVisible():
            self.pending = True
            self.tick()

    def follow_changed(self, *_):
        self.generation += 1
        self.invalidate_clear()
        self.request_refresh()

    def printer_changed(self, *_):
        self.generation += 1
        self.invalidate_clear()
        self.jobs.clear()
        self.clear_preview()
        self.request_refresh()

    def job_changed(self, *_):
        self.generation += 1
        self.invalidate_clear()
        self.latest.blockSignals(True)
        self.latest.setChecked(False)
        self.latest.blockSignals(False)
        self.clear_preview()
        self.request_refresh()

    def find_next(self):
        term = self.search.text()
        if term and not self.view.find(term):
            self.view.moveCursor(QTextCursor.MoveOperation.Start)
            self.view.find(term)

    def tick(self):
        if self.worker or self.target is None or not self.isVisible():
            return
        self.pending = False
        generation = self.generation
        target, profile = self.target, self.profile
        printer, job, follow = self.printers.currentData(), self.jobs.currentData(), self.latest.isChecked()
        cleared = dict(self.clear_state)
        show = self.show_cleared.isChecked()
        fn = (lambda: printer_output.remote_snapshot(profile, target, printer, job, follow, cleared, show)) if profile else (
            lambda: printer_output.snapshot(target, printer, job, follow, cleared, show))
        self.worker = Worker(fn, self)
        self.worker.finished.connect(lambda: self.finished(generation))
        self.worker.start()

    def finished(self, generation):
        worker = self.worker
        worker.wait()
        self.worker = None
        try:
            if generation == self.generation:
                if worker.failure:
                    self.invalidate_clear()
                    self.status.setText("Printer refresh failed; previous preview retained: " + worker.failure)
                else:
                    self.display(worker.result)
        finally:
            worker.deleteLater()
        if self.pending:
            self.tick()

    @staticmethod
    def update_combo(control, items, selected):
        control.blockSignals(True)
        if [(control.itemText(i), control.itemData(i)) for i in range(control.count())] != items:
            control.clear()
            for label, value in items:
                control.addItem(label, value)
        control.setCurrentIndex(control.findData(selected))
        control.blockSignals(False)

    def display(self, data):
        self.last_snapshot = data
        self.clear_jobs.setEnabled(bool(data["clearable_count"]))
        self.update_combo(self.printers,
                          [(p["address"] + " — " + p["device"], p["address"]) for p in data["printers"]],
                          data["printer"])
        jobs = data["jobs"]
        self.update_combo(self.jobs,
                          [(j["id"] + (" — live paper" if j.get("active") else " — SCS saved" if j["scs"] else " — not finalized")
                            + (" — cleared" if j["cleared"] else ""), j["id"]) for j in jobs],
                          data["job"])
        job = next((j for j in jobs if j["id"] == data["job"]), None)
        if job is None:
            self.clear_preview()
            self.status.setText("No printer configured" if not data["printers"] else
                                (f"{data['cleared_count']:,} jobs cleared; waiting for new output" if data["cleared_count"]
                                 else "No print jobs yet; waiting for output"))
            return
        if self.rendered_path != job["path"]:
            self.view.clear()
        self.current_path = job["path"]
        self.path_label.setText((self.profile.host + ": " if self.profile else "") + self.current_path)
        preview = data["preview"]
        if preview is None:
            self.status.setText("Printer is updating this file; refresh will retry")
            return
        if job.get("active"):
            message = "Active paper · raw SCS is still being written" if job["scs"] else "Active paper"
        else:
            message = f"Job {job['id']} · {job['size']:,} bytes · "
            message += "Raw SCS saved (not proof of complete guest report)" if job["scs"] else "No SCS yet — may be printing or incomplete"
        if preview["truncated"]:
            message += " · showing last 1 MiB only"
        if data["older_jobs_omitted"]:
            message += " · newest 2,000 jobs listed"
        if data["cleared_count"]:
            message += f" · {data['cleared_count']:,} cleared jobs"
        if not preview["text"] and not job["scs"]:
            message += " · waiting for first completed page"
        self.status.setText(message)
        text = printer_output.display_text(preview["text"])
        if text != self.view.toPlainText():
            vertical = self.view.verticalScrollBar()
            horizontal = self.view.horizontalScrollBar()
            v, h = vertical.value(), horizontal.value()
            self.view.setPlainText(text)
            vertical.setValue(vertical.maximum() if self.end.isChecked() else v)
            horizontal.setValue(h)
        self.rendered_path = job["path"]

    def can_close(self):
        return self.worker is None


class RemoteMediaDialog(QDialog):
    """Browse the server filesystem; never interpret its paths locally."""
    def __init__(self, parent, profile, row):
        super().__init__(parent)
        self.profile, self.row = profile, row
        self.worker = None
        self.snapshot = None
        self.setWindowTitle("Remote removable media — " + row["name"])
        self.resize(780, 620)
        layout = QVBoxLayout(self)
        self.kind = combo(["Tape", "Optical"])
        self.directory = QLineEdit("~")
        form = QFormLayout()
        form.addRow("Drive", self.kind)
        form.addRow("Server directory", self.directory)
        layout.addLayout(form)
        bar = QHBoxLayout()
        self.refresh_button = QPushButton("Refresh / Browse")
        self.up = QPushButton("Parent directory")
        bar.addWidget(self.refresh_button)
        bar.addWidget(self.up)
        layout.addLayout(bar)
        self.status = QLabel("Read drive status before changing media.")
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.files = QListWidget()
        layout.addWidget(self.files, 3)
        bar = QHBoxLayout()
        self.mount = QPushButton("Mount / exchange selected")
        self.eject = QPushButton("Eject")
        self.close_button = QPushButton("Close")
        for button in (self.mount, self.eject, self.close_button):
            bar.addWidget(button)
        layout.addLayout(bar)
        self.kind.currentTextChanged.connect(self.invalidate)
        self.directory.textChanged.connect(self.invalidate)
        self.directory.returnPressed.connect(self.refresh)
        self.refresh_button.clicked.connect(self.refresh)
        self.up.clicked.connect(self.parent_directory)
        self.files.currentItemChanged.connect(self.update_actions)
        self.files.itemDoubleClicked.connect(self.open_directory)
        self.mount.clicked.connect(lambda: self.change("load"))
        self.eject.clicked.connect(lambda: self.change("eject"))
        self.close_button.clicked.connect(self.accept)
        self.update_actions()
        self.refresh()

    def invalidate(self, *_):
        self.snapshot = None
        self.files.clear()
        self.status.setText("Refresh to read this drive and remote directory.")
        self.update_actions()

    def selected(self):
        item = self.files.currentItem()
        return item.data(Qt.ItemDataRole.UserRole) if item else None

    def update_actions(self, *_):
        idle = self.worker is None
        entry = self.selected()
        for widget in (self.kind, self.directory, self.refresh_button, self.files, self.close_button):
            widget.setEnabled(idle)
        self.up.setEnabled(idle and self.snapshot is not None)
        self.mount.setEnabled(idle and self.snapshot is not None and bool(
            entry and not entry["directory"] and entry["path"] != self.snapshot["mounted"]["path"]))
        self.eject.setEnabled(idle and self.snapshot is not None and bool(self.snapshot["mounted"]["path"]))

    def parent_directory(self):
        import posixpath
        if self.snapshot:
            self.directory.setText(posixpath.dirname(self.snapshot["directory"]))
            self.refresh()

    def open_directory(self, item):
        entry = item.data(Qt.ItemDataRole.UserRole)
        if not self.worker and entry["directory"]:
            self.directory.setText(entry["path"])
            self.refresh()

    def job(self, mode, payload, complete):
        if self.worker:
            return
        self.worker = Worker(lambda: remote_manager.request(
            self.profile, mode, {**remote_manager.selection(self.row), **payload}), self)
        self.worker.finished.connect(lambda: self.finished(complete))
        self.update_actions()
        self.worker.start()

    def finished(self, complete):
        worker = self.worker
        worker.wait()
        self.worker = None
        try:
            if worker.failure:
                self.invalidate()
                self.status.setText("Remote media operation failed; actual drive state may have changed. "
                                    "Refresh before retrying.\n" + worker.failure)
            else:
                complete(worker.result)
        finally:
            worker.deleteLater()
            self.update_actions()

    def refresh(self):
        if self.worker:
            return
        self.invalidate()
        self.status.setText("Reading remote drive and directory…")
        self.job("media_read", {"kind": self.kind.currentText().lower(),
                                "directory": self.directory.text().strip() or "~"}, self.display)

    def display(self, snapshot):
        import posixpath
        self.directory.blockSignals(True)
        self.directory.setText(snapshot["directory"])
        self.directory.blockSignals(False)
        self.snapshot = snapshot
        self.files.clear()
        for entry in snapshot["entries"]:
            name = posixpath.basename(entry["path"])
            if entry["directory"]:
                name += "/"
            else:
                name += f"  ({entry['size']:,} bytes)"
            item = QListWidgetItem(name)
            item.setData(Qt.ItemDataRole.UserRole, entry)
            item.setToolTip(entry["path"])
            self.files.addItem(item)
        self.show_status()

    def show_status(self):
        mounted = self.snapshot["mounted"]
        message = ("Mounted: " + mounted["path"] + "\nVolume: " + (mounted["volume"] or "Unknown")
                   if mounted["path"] else "Drive empty")
        if self.snapshot["truncated"]:
            message += "\nDirectory listing limited to the first 5,000 entries."
        self.status.setText(message)

    def change(self, operation):
        if self.worker or not self.snapshot:
            return
        entry = self.selected()
        if operation == "load" and (not entry or entry["directory"]):
            return
        mounted = self.snapshot["mounted"]["path"]
        path = entry["path"] if operation == "load" else None
        prompt = ("Mount " + path if path else "Eject " + str(mounted))
        if path and mounted:
            prompt += "\nReplace " + mounted
        if self.kind.currentText() == "Tape" and path:
            prompt += "\nThe guest may write to this tape. A failed exchange may leave the drive empty."
        if not yes(self, prompt + "\n\nConfirm guest media I/O has finished."):
            return
        payload = {"kind": self.kind.currentText().lower(), "operation": operation,
                   "confirmed": True, "identity": self.snapshot["identity"],
                   "mounted": self.snapshot["mounted"], "directory": self.snapshot["directory"],
                   "path": path}
        self.status.setText("Requesting native media change…")
        def complete(actual):
            self.snapshot["mounted"] = actual
            self.show_status()
        self.job("media_change", payload, complete)

    def reject(self):
        if not self.worker:
            super().reject()

    def closeEvent(self, event):
        if self.worker:
            event.ignore()
        else:
            super().closeEvent(event)


class RemoteVMDialog(QDialog):
    def __init__(self, parent, profile, settings):
        super().__init__(parent)
        self.profile, self.settings = profile, settings
        self.rows, self.worker = [], None
        self.inventory_valid = False
        self.setWindowTitle("Remote VMs — " + profile.host)
        self.resize(1100, 740)
        layout = QVBoxLayout(self)
        self.status = QLabel("Reading remote inventory…")
        self.status.setWordWrap(True)
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(self.status)
        self.table = HardwareDialog.make_table(["VM", "Model", "RAM MB", "Lock", "Systemd", "At boot", "Console", "TAP"])
        layout.addWidget(self.table, 2)
        self.table.itemSelectionChanged.connect(self.update_actions)
        self.buttons = {}
        for actions in (("Refresh", "Console", "Control Panel…", "Start", "IPL once…", "Stop…", "Restart…", "Enable at boot", "Disable at boot"),
                        ("Recent logs", "Follow logs…", "Hardware…", "Media…", "Listener settings…", "Copy console address", "Close")):
            bar = QHBoxLayout()
            for action in actions:
                button = QPushButton(action)
                self.buttons[action] = button
                button.clicked.connect(lambda _checked=False, a=action: self.action(a))
                bar.addWidget(button)
            layout.addLayout(bar)
        self.detail = viewer()
        self.detail_tabs = QTabWidget()
        self.detail_tabs.addTab(self.detail, "Details / Logs")
        self.printer_output = PrinterOutput(self, profile)
        self.detail_tabs.addTab(self.printer_output, "Printer Output")
        layout.addWidget(self.detail_tabs, 3)
        self.auto = checked("Refresh inventory every 10 seconds", True)
        layout.addWidget(self.auto)
        self.timer = QTimer(self)
        self.timer.setInterval(10000)
        self.timer.timeout.connect(lambda: self.refresh() if self.auto.isChecked() and not self.worker else None)
        self.timer.start()
        self.refresh()

    def selected(self):
        item = self.table.item(self.table.currentRow(), 0)
        return next((r for r in self.rows if item and r["name"] == item.text()), None)

    def update_actions(self):
        row = self.selected()
        svc = (row or {}).get("service")
        idle = self.worker is None
        usable = idle and self.inventory_valid
        state = (svc or {}).get("ActiveState")
        stopped = state in ("inactive", "failed") and row and row.get("state") == "stopped"
        for action, button in self.buttons.items():
            allowed = idle
            if action in ("Console", "Copy console address"):
                allowed = usable and bool(row and (row.get("port") or row.get("displays")))
            elif action == "Control Panel…":
                allowed = usable and bool(svc and state == "active" and row.get("state") == "running"
                                          and not row.get("protected") and row.get("model") != "S38")
            elif action in ("Recent logs", "Follow logs…", "Enable at boot", "Disable at boot"):
                allowed = usable and bool(svc)
            elif action in ("Start", "IPL once…"):
                allowed = usable and bool(stopped and not row.get("protected"))
            elif action in ("Stop…", "Restart…"):
                allowed = usable and bool(svc and state == "active")
            elif action == "Media…":
                allowed = usable and bool(svc and state == "active" and row.get("state") == "running" and not row.get("protected"))
            elif action in ("Listener settings…", "Hardware…"):
                allowed = usable and bool(stopped and not row.get("protected"))
            button.setEnabled(bool(allowed))
        self.table.setEnabled(idle)
        if self.inventory_valid:
            self.printer_output.set_target(row["name"] if row else None)
        if row and usable:
            self.status.setText(self.profile.host + " · " + row["name"] + " · " +
                                ((svc or {}).get("unit") or "No unique managed service") +
                                " · Listener addresses: " + ", ".join(row.get("addresses", [])))

    def job(self, fn, complete):
        if self.worker:
            return
        self.worker = Worker(fn, self)
        self.worker.finished.connect(lambda: self.finished(complete))
        self.update_actions()
        self.worker.start()

    def finished(self, complete):
        worker = self.worker
        worker.wait()
        self.worker = None
        self.timer.stop()
        try:
            if worker.failure:
                self.status.setText("Remote operation failed: " + worker.failure)
                self.detail.setPlainText(worker.failure)
            else:
                complete(worker.result)
        except Exception as exc:
            error(self, exc)
        finally:
            worker.deleteLater()
            self.update_actions()
            self.timer.start()

    def refresh(self):
        if self.worker:
            return
        self.inventory_valid = False
        self.status.setText("Refreshing remote inventory…")
        self.job(lambda: remote_manager.request(self.profile, "inventory"), self.display)

    def display(self, rows):
        self.rows = rows
        self.inventory_valid = True
        def values(r):
            s = r.get("service") or {}
            return (r["name"], r.get("model", "?"), r.get("ram", "?"), r.get("state", "?"),
                    s.get("ActiveState", "Ambiguous" if r.get("services", 0) > 1 else "Unmanaged"),
                    s.get("UnitFileState", "—"), r.get("port", "—"), r.get("tap", ""))
        self.table.blockSignals(True)
        try:
            HardwareDialog.fill_table(self.table, [values(r) for r in rows])
        finally:
            self.table.blockSignals(False)
        self.update_actions()
        self.status.setText("Inventory refreshed; systemd running is not proof of completed IPL.")

    def terminal(self, argv):
        import shlex, subprocess
        cmd = shlex.join(argv)
        terminal = shutil.which("x-terminal-emulator") if sys.platform.startswith("linux") else None
        d = Form(self, "Remote command")
        d.resize(850, 500)
        view = viewer()
        view.setPlainText(cmd)
        d.row("Reviewed SSH command", view)
        copy = QPushButton("Copy command")
        copy.clicked.connect(lambda: QApplication.clipboard().setText(cmd))
        d.row("", copy)
        d.buttons.button(QDialogButtonBox.StandardButton.Ok).setText("Open terminal")
        d.buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(bool(terminal))
        if d.run() and terminal:
            script = cmd + '\nrc=$?\nprintf "\\nExit status: %s\\n" "$rc"\nprintf "Press Enter to close…"; read -r unused'
            subprocess.Popen([terminal, "-e", "/bin/sh", "-c", script], start_new_session=True)
            return True
        return False

    def action(self, action):
        try:
            if action == "Close":
                if self.printer_output.can_close():
                    self.accept()
                return
            if action == "Refresh":
                self.refresh()
                return
            row = self.selected()
            if not row or not self.inventory_valid or self.worker:
                return
            self.timer.stop()
            if action in ("Console", "Copy console address"):
                displays = remote_manager.console_displays(row)
                display = select_console_display(self, displays)
                if display is None and len(displays) > 1:
                    return
                target = remote_manager.display_row(row, display)
                if action == "Console" and target.get("console_protocol") == "TWX1":
                    host, port = remote_manager.console_endpoint(self.profile, target)
                    QMessageBox.information(self, "TWX1 console", hw.twx1_instructions(host, port))
                elif action == "Console":
                    self.job(lambda: remote_manager.launch_console(self.profile, target, self.settings).pid,
                             lambda pid: self.detail.setPlainText("Console launched, PID " + str(pid)))
                else:
                    host, port = remote_manager.console_endpoint(self.profile, target)
                    address = hw.console_address(host, port)
                    QApplication.clipboard().setText(address)
                    self.detail.setPlainText(f"{target.get('console_protocol', 'TN5250')} · {address}")
            elif action == "Control Panel…":
                self.terminal(remote_manager.panel_command(self.profile, row))
            elif action == "Recent logs":
                self.detail_tabs.setCurrentWidget(self.detail)
                self.job(lambda: remote_manager.request(self.profile, "logs", remote_manager.selection(row)),
                         lambda result: self.detail.setPlainText(result or "No accessible journal entries. Use Follow logs for sudo access."))
            elif action == "Follow logs…":
                self.terminal(remote_manager.command(self.profile, "follow", remote_manager.selection(row), tty=True))
            elif action == "IPL once…":
                self.ipl_once(row)
            elif action == "Media…":
                dialog = RemoteMediaDialog(self, self.profile, row)
                dialog.exec()
                dialog.deleteLater()
                self.inventory_valid = False
                self.refresh()
            elif action == "Hardware…":
                self.job(lambda: remote_manager.request(self.profile, "hardware_read", remote_manager.selection(row)),
                         lambda result: self.edit_hardware(row, result))
            elif action == "Listener settings…":
                self.job(lambda: remote_manager.request(self.profile, "read", remote_manager.selection(row)),
                         lambda result: self.edit_listener(row, result))
            else:
                op = {"Start":"start", "Stop…":"stop", "Restart…":"restart",
                      "Enable at boot":"enable", "Disable at boot":"disable"}[action]
                shutdown = op in ("stop", "restart")
                message = (f"{action} {row['name']} on {self.profile.host}?\n\n" +
                           ("This is a host-level service operation, NOT an OS/400 shutdown. "
                            "Only continue after PWRDWNSYS has completed and disk activity has ceased. "
                            "Otherwise guest disks may be damaged.\n\n"
                            "Has normal guest shutdown completed, and do you want to continue?" if shutdown else
                            "Ensure no duplicate guest network identities are active. This changes only the selected emulator service."))
                if not yes(self, message):
                    return
                if self.terminal(remote_manager.control_command(self.profile, row, op, shutdown_confirmed=shutdown)):
                    self.inventory_valid = False
                    self.status.setText("Service command opened in terminal. Refresh after it completes.")
                    self.update_actions()
        except Exception as exc:
            error(self, exc)
        finally:
            self.timer.start()

    def ipl_once(self, row):
        from solstice_remote_ipl import boot_args
        args = boot_args(row["service"]["ExecStart"])
        default_ipl = args[args.index("--ipl") + 1]
        default_key = args[args.index("--keyswitch") + 1]
        d = Form(self, "One-time IPL — " + row["name"])
        d.resize(640, 380)
        d.row("Usual service IPL", QLabel(default_ipl + " / " + ("Normal" if default_key == "N" else "Manual")))
        ipl = d.row("IPL type", combo(["A", "B", "C"], default_ipl))
        key = d.row("Keyswitch", combo(["N — Normal", "M — Manual"], "N — Normal" if default_key == "N" else "M — Manual"))
        hint = QLabel("Start this stopped VM once with the selected IPL and keyswitch. "
                      "The default service command and automatic startup setting are preserved. "
                      "The following service start uses the usual mode. D IPL requires installation media and is not yet supported here. "
                      "Ensure no other copy of this guest is active on the same network.")
        hint.setWordWrap(True)
        d.row("", hint)
        d.buttons.button(QDialogButtonBox.StandardButton.Ok).setText("Review one-time IPL")
        if not d.run():
            return
        argv = remote_manager.ipl_once_command(self.profile, row, ipl.currentText(), key.currentText()[0])
        if self.terminal(argv):
            self.inventory_valid = False
            self.status.setText("One-time IPL command opened in terminal. Review its result, then refresh.")
            self.update_actions()

    def edit_hardware(self, row, snapshot):
        editor = RemoteHardwareEdit(self.profile, row, snapshot)
        dialog = RemoteHardwareDialog(self, editor, self.rows)
        dialog.exec()
        self.inventory_valid = False
        self.status.setText("Refresh remote inventory before further operations.")
        self.update_actions()
        dialog.deleteLater()

    def edit_listener(self, row, snapshot):
        import difflib, ipaddress
        from solstice_publish import set_value
        d = Form(self, "Offline remote listener settings")
        d.resize(720, 350)
        addresses = d.row("Bind IP addresses (comma separated)", QLineEdit(", ".join(row["addresses"])))
        hint = QLabel("127.0.0.1 is server-only; 0.0.0.0 exposes ALL configured listeners, including any control socket. "
                      "Use a specific server LAN IP for a narrower binding. Restrict access with your firewall. "
                      "The guest must remain stopped; a validated chassis backup is retained.")
        hint.setWordWrap(True)
        d.row("", hint)
        if not d.run():
            return
        values = [str(ipaddress.ip_address(a.strip())) for a in addresses.text().split(",")]
        new = set_value(snapshot["text"], "listen", "addresses", values)
        if new == snapshot["text"]:
            return
        diff = "\n".join(difflib.unified_diff(snapshot["text"].splitlines(), new.splitlines(),
                                              fromfile="current", tofile="proposed", lineterm=""))
        review = Form(self, "Review remote chassis diff")
        view = viewer()
        view.setPlainText(diff)
        review.row("", view)
        if review.run():
            payload = {**remote_manager.selection(row), "sha256": snapshot["sha256"], "text": new}
            self.inventory_valid = False
            self.job(lambda: remote_manager.request(self.profile, "edit", payload),
                     lambda backup: self.detail.setPlainText("Validated configuration saved. Backup: " + backup + "\nRefresh inventory before further operations."))

    def reject(self):
        if not self.worker and self.printer_output.can_close():
            super().reject()

    def closeEvent(self, event):
        if self.worker or not self.printer_output.can_close():
            event.ignore()
        else:
            super().closeEvent(event)


class ImportDialog(Form):
    def __init__(self, parent, root, source, snapshot=None, connection=None):
        super().__init__(parent, "Import existing Solstice VM")
        self.resize(720, 420)
        self.root = root
        self.source = source
        self.snapshot = snapshot
        self.connection = connection
        name = re.sub(r"[^A-Za-z0-9._-]", "-", source.name).lstrip(".-_") or "imported-vm"
        proposed = name
        suffix = 2
        while (root / proposed).exists() or (root / proposed).is_symlink():
            proposed = f"{name}-{suffix}"
            suffix += 1
        plan = self.make_plan(proposed)
        label = QLabel(f"{connection.host}:{source}" if connection else str(source))
        label.setTextFormat(Qt.TextFormat.PlainText)
        label.setWordWrap(True)
        self.row("Source directory", label)
        self.name = self.row("VM name", QLineEdit(proposed))
        self.destination = self.row("Destination", QLabel())
        self.destination.setTextFormat(Qt.TextFormat.PlainText)
        self.destination.setWordWrap(True)
        self.name.textChanged.connect(self.update_destination)
        self.update_destination()
        self.row("Source model", QLabel(plan.model))
        if snapshot is not None:
            self.row("Logical source size", QLabel(f"{snapshot['bytes'] / (1024**3):.2f} GiB (sparse files may transfer/store less)"))
        self.row("Target OS/400", QLabel(plan.release or "Unknown"))
        console = next((p.new for p in plan.ports if p.section == 'station."0.0"'), None)
        self.port = self.row("Console port", spin(1024, 65535, console)) if console is not None else None
        hint = QLabel("Copies the stopped VM, including disk images and historical logs. "
                      "The original is not moved or edited. Other conflicting known listener ports "
                      "are remapped and shown for confirmation. Review host-specific LAN and media settings before IPL.")
        hint.setWordWrap(True)
        self.row("", hint)
        if plan.protected:
            self.row("", QLabel("Template protection will be preserved."))
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setText("Review import")

    def update_destination(self, *_):
        self.destination.setText(str(self.root / self.name.text().strip()))

    def make_plan(self, name, port=None):
        if self.snapshot is not None:
            return remote_import.make_plan(self.snapshot, self.root, name, port)
        return vm_import.plan_import(self.source, self.root, name, port)

    def plan(self):
        return self.make_plan(self.name.text().strip(), self.port.value() if self.port is not None else None)


def select_console_display(parent, displays):
    if len(displays) <= 1:
        return displays[0] if displays else None
    labels = [display.label for display in displays]
    label, ok = QInputDialog.getItem(parent, "Open console", "Display", labels, 0, False)
    return displays[labels.index(label)] if ok else None


def tap_choices(current="", inventory=None, profiles=None):
    """Discover actual TAP devices while retaining custom/disconnected names."""
    if inventory is None:
        try:
            inventory = net.links()
        except OSError:
            inventory = {}
    profiles = {} if profiles is None else profiles
    choices = ["", *sorted({name for name, link in inventory.items() if link.kind == "tap"} | set(profiles))]
    if current and current not in choices:
        choices.append(current)
    return choices


class NativeDialog(Form):
    def __init__(self, parent, settings, build):
        super().__init__(parent, "Create native AS/400")
        self.settings = settings
        self.build = build
        self.release = self.row("Target OS/400", combo(["Manual", *hw.RELEASE_PROFILES], "V2R3"))
        self.model = self.row("System model", combo(hw.model_choices()))
        self.io_mode = self.row("B10 MFIOP", combo(["High-level / stand-in", "IBM own-code"]))
        self.io_mode.setToolTip("Selects the 2507 MFIOP implementation. The workstation layout is independent.")
        self.workstation = self.row("Workstation layout", combo(hw.WORKSTATION_LAYOUTS))
        self.card_position = self.row("Hybrid card position", combo([]))
        self.cable_display = self.row("Hybrid display type", combo(hw.CABLE_DISPLAYS))
        self.cable_port = self.row("Hybrid display port", spin(1024, 65535, 2326))
        self.description = self.row("", QLabel())
        self.description.setWordWrap(True)
        self.memory = self.row("Memory (MB)", combo([]))
        self.environment = self.row("Firmware environment", combo(["hardware", "simulator"]))
        self.environment.setToolTip("Hardware models real firmware; simulator is the documented V5R1/V5R2 environment.")
        self.name = self.row("VM name", QLineEdit())
        self._suggested_name = ""
        self.port = self.row("Console port", spin(1024, 65535, core.suggest_port(Path(settings["vm_root"]), 2325)))
        self.console = self.row("Console type", combo(hw.CONSOLES))
        self.disk = self.row("Default disk model", combo([]))
        self.capacity = self.row("", QLabel())
        self.count = self.row("Number of disks", spin(1, 16, 2))
        self.mixed = self.row("Optional mixed disk types", QLineEdit())
        self.mixed.setPlaceholderText("Comma-separated types; overrides count and default")
        self.positions = self.row("B10 disk positions", QLineEdit())
        self.positions.setPlaceholderText("Optional, e.g. 1,2,3,5")
        self.positions.setToolTip(hw.B10_LAYOUT)
        self.firmware = {}
        self.firmware_rows = []
        for key, (filename, _) in hw.FIRMWARE.items():
            row, field = file_field(self)
            self.row(filename + " (optional)", row)
            self.firmware_rows.append(row)
            self.firmware[key] = field
        self.tape = self.row("Tape device", combo([]))
        row, self.image = tape_field(self, settings)
        self.row("Installation tape (optional)", row)
        self.tape_image_row = row
        row, self.cdrom = file_field(self, start_dir=settings.get("media_root", ""), file_filter="Optical images (*.iso *.ISO *.iso.gz *.iso.bz2);;All files (*)")
        self.row("Installation optical disc", row)
        self.cdrom_row = row
        self.factory = self.row("", checked("Initialize F02 factory load source from tape"))
        self.printer = self.row("", checked("Include 3812-1 printer"))
        self.lan = self.row("", checked("Include Ethernet adapter"))
        tap_row = QWidget()
        tap_layout = QHBoxLayout(tap_row)
        tap_layout.setContentsMargins(0, 0, 0, 0)
        self.tap = combo(tap_choices())
        self.tap.setEditable(True)
        self.tap.setToolTip("Select an existing TAP or enter a custom name. Blank leaves the adapter disconnected.")
        tap_layout.addWidget(self.tap, 1)
        self.refresh_taps = QPushButton("Refresh TAPs")
        self.refresh_taps.setEnabled(sys.platform.startswith("linux"))
        self.refresh_taps.clicked.connect(self.reload_taps)
        tap_layout.addWidget(self.refresh_taps)
        self.row("Host TAP interface", tap_row)
        self.lan_adapter = self.row("Ethernet adapter type", combo([]))
        self.lan_code = self.row("2617 code", combo(["stand-in", "own"]))
        self.lan_rom_row, self.lan_rom_tape = tape_field(self, settings)
        self.row("V3R2 ROM source tape", self.lan_rom_row)
        self.lan_code.setToolTip("Own-code requires a V3R2 installation tape and may change guest resource names.")
        self.lan_adapter.currentTextChanged.connect(self.update_lan_code)
        self.environment.currentTextChanged.connect(self.update_lan_adapters)
        self.lan_code.currentTextChanged.connect(self.update_lan_code)
        self.note = self.row("", QLabel())
        self.note.setWordWrap(True)
        self.release.currentTextChanged.connect(self.apply_release)
        self.model.currentTextChanged.connect(self.apply_model)
        self.disk.currentTextChanged.connect(self.disk_label)
        self.io_mode.currentIndexChanged.connect(self.apply_io_mode)
        self.workstation.currentIndexChanged.connect(self.apply_io_mode)
        self.lan.toggled.connect(self.apply_io_mode)
        self.port.valueChanged.connect(self.suggest_cable_port)
        self.suggest_cable_port()
        self.hybrid_port_edited = False
        self.cable_port.valueChanged.connect(lambda _: setattr(self, "hybrid_port_edited", True))
        self.apply_release()

    def reload_taps(self):
        current = self.tap.currentText()
        self.tap.clear()
        self.tap.addItems(tap_choices(current))
        self.tap.setCurrentText(current)

    def apply_release(self, *_):
        rel = self.release.currentText()
        if rel == "Manual":
            self.note.setText("Manual selection. Guest compatibility is not guaranteed.")
            self.apply_model()
            return
        p = hw.release_defaults(rel)
        self.model.setCurrentText(p["model"])
        self.apply_model()
        self.io_mode.setCurrentIndex(int(p["own_code"]))
        self.workstation.setCurrentIndex(int(p["own_code"]))
        self.memory.setCurrentText(str(p["memory"]))
        self.environment.setCurrentText(p["environment"])
        self.count.setValue(p["count"])
        self.disk.setCurrentText(p["disk"])
        self.tape.setCurrentText(p["tape"])
        self.update_release_note()

    def apply_model(self, *_):
        model = self.model.currentText()
        self.description.setText(hw.MODEL_DESCRIPTIONS[model] + ("\nV1 guest identities: 9335-B01 disk, 6346-001 tape. Use SAVSYS plus B10 model-unique LIC when requested." if model == "B10" else ""))
        self.lan.setText("Include Ethernet adapter")
        if hw.is_risc(model):
            sizes, disks, tape, disk, default = hw.RISC_MEMORY, hw.RISC_DISKS, ["6380-001", "None"], "6607-050", "6380-001"
        else:
            _, _, disk, default = hw.MODELS[model]
            sizes = hw.memory_presets(model)
            disks, tape = hw.disk_types(model), hw.tape_types(model)
        self.memory.setEditable(model in ("A02", "F02", "B10"))
        self.form.setRowVisible(self.io_mode, model == "B10")
        self.form.setRowVisible(self.positions, model == "B10")
        if model == "B10":
            self.count.setValue(2)
        elif model == "200":
            self.count.setValue(1)
        self.apply_io_mode()
        for w, values, current in [(self.memory, sizes, hw.memory_default(model)),
                                    (self.disk, disks, disk), (self.tape, tape, default)]:
            w.clear()
            w.addItems([str(v) for v in values])
            w.setCurrentText(str(current))
        risc = hw.is_risc(model)
        self.environment.setEnabled(risc and model != "400")
        if not self.environment.isEnabled():
            self.environment.setCurrentText("hardware")
        self.update_lan_adapters(reset=True)
        self.form.setRowVisible(self.cdrom_row, risc)
        self.form.setRowVisible(self.tape_image_row, not risc)
        self.factory.setEnabled(model == "F02")
        if model != "F02":
            self.factory.setChecked(False)
        self.update_release_note()
        self.update_suggested_name()

    def update_suggested_name(self):
        release = self.release.currentText()
        prefix = "new" if release == "Manual" else release.split()[0].lower()
        suggestion = prefix + "-" + self.model.currentText().lower()
        # Keep a custom name, but continue updating the wizard's own suggestion.
        if not self.name.text().strip() or self.name.text() == self._suggested_name:
            self.name.setText(suggestion)
            self._suggested_name = suggestion

    def update_release_note(self):
        self.note.setText(hw.release_selection_note(self.release.currentText(),
                                                    self.model.currentText(), self.own_code(), self.controller_position()))

    def own_code(self):
        return self.model.currentText() == "B10" and self.io_mode.currentIndex() == 1

    def controller_position(self):
        if self.model.currentText() not in hw.WORKSTATION_CONTROLLERS or self.workstation.currentIndex() == 0:
            return None
        return 2 if self.workstation.currentIndex() == 1 else int(self.card_position.currentText() or "4")

    def suggest_cable_port(self, *_):
        if getattr(self, "hybrid_port_edited", False):
            return
        start = self.port.value() + 1 if self.port.value() < 65535 else 1024
        try:
            port = core.suggest_port(Path(self.settings["vm_root"]), start)
        except (OSError, ValueError):
            port = start
        self.cable_port.blockSignals(True)
        self.cable_port.setValue(start if port == self.port.value() else port)
        self.cable_port.blockSignals(False)

    def update_lan_adapters(self, *_, reset=False):
        model = self.model.currentText()
        choices = hw.lan_adapter_choices(hw.is_risc(model), self.environment.currentText())
        previous = self.lan_adapter.currentText()
        self.lan_adapter.blockSignals(True)
        self.lan_adapter.clear()
        self.lan_adapter.addItems(choices)
        self.lan_adapter.setCurrentText(previous if not reset and previous in choices else hw.lan_type(model))
        self.lan_adapter.blockSignals(False)
        self.update_lan_code()

    def update_lan_code(self, *_):
        enabled = self.lan.isChecked()
        own = enabled and self.lan_adapter.currentText() == "2617-001" and not hw.is_risc(self.model.currentText())
        self.form.setRowVisible(self.lan_adapter, enabled)
        self.form.setRowVisible(self.lan_code, own)
        self.form.setRowVisible(self.lan_rom_row, own and self.lan_code.currentText() == "own")

    def apply_io_mode(self, *_):
        self.update_lan_code()
        b10 = self.model.currentText() == "B10"
        model = self.model.currentText()
        native = model in hw.WORKSTATION_CONTROLLERS
        if native:
            for index, label in enumerate(hw.workstation_layouts(model)):
                self.workstation.setItemText(index, label)
        hybrid = native and self.workstation.currentIndex() == 2
        position = self.card_position.currentText() or "4"
        allowed = list(map(str, hw.controller_positions(self.lan.isChecked())))
        self.card_position.clear()
        self.card_position.addItems(allowed)
        self.card_position.setCurrentText(position if position in allowed else "4")
        self.form.setRowVisible(self.workstation, native)
        for field in (self.card_position, self.cable_display, self.cable_port):
            self.form.setRowVisible(field, hybrid)
        native_primary = self.controller_position() == 2
        previous = self.console.currentText()
        choices = hw.CABLE_DISPLAYS if native_primary else hw.CONSOLES
        self.console.clear()
        self.console.addItems(choices)
        self.console.setCurrentText(previous if previous in choices else "3179-2")
        self.console.setToolTip("Plain Telnet console at 2.0.0" if native_primary else "TN5250 console at 0.0")
        self.printer.setEnabled(not native_primary)
        self.printer.setText(("5225-1 included at 2.0.1" if b10 else "Primary layout uses native cable stations")
                             if native_primary else "Include 3812-1 printer")
        for row in self.firmware_rows:
            self.form.setRowVisible(row, self.own_code())
            row.setToolTip("Optional user-supplied firmware. Solstice can stand in for both ROMs.")
        self.update_release_note()

    def disk_label(self, unit):
        self.capacity.setText(hw.disk_description(unit) if unit else "")

    def values(self):
        rel = self.release.currentText()
        disks = [x.strip() for x in self.mixed.text().split(",") if x.strip()] or [self.disk.currentText()] * self.count.value()
        positions = self.positions.text().strip()
        if self.model.currentText() == "B10" and positions:
            positions = [int(n.strip()) for n in positions.split(",")]
            if len(positions) != len(disks) or len(set(positions)) != len(disks):
                raise ValueError("Enter one distinct position for each disk")
            disks = dict(zip(positions, disks))
        firmware = {key: field.text().strip() for key, field in self.firmware.items()
                    if self.own_code() and field.text().strip()}
        lan_adapter = self.lan_adapter.currentText() if self.lan.isChecked() else None
        native_lan = (not hw.is_risc(self.model.currentText()) and
                      lan_adapter == "2617-001" and self.lan_code.currentText() == "own")
        lan_rom_tape = self.lan_rom_tape.text().strip() if native_lan else ""
        if native_lan and not lan_rom_tape:
            raise ValueError("Select the V3R2 ROM source tape for native 2617 code")
        return dict(name=self.name.text().strip(), model=self.model.currentText(), memory=int(self.memory.currentText()),
                    lan_adapter=lan_adapter, lan_rom_tape=lan_rom_tape,
                    own_code=self.own_code(), firmware=firmware, controller_position=self.controller_position(),
                    cable_device=self.cable_display.currentText(), cable_port=self.cable_port.value(),
                    disks=disks, tape_type=None if self.tape.currentText() == "None" else self.tape.currentText(),
                    console=self.console.currentText(), port=self.port.value(), printer=self.printer.isChecked(),
                    lan=self.tap.currentText().strip() if self.lan.isChecked() else None, build=self.build[0],
                    executable=self.build[1], release=None if rel == "Manual" else rel,
                    tape="" if hw.is_risc(self.model.currentText()) else self.image.text().strip(),
                    factory=self.factory.isChecked(), environment=self.environment.currentText(),
                    cdrom=self.cdrom.text().strip() if hw.is_risc(self.model.currentText()) else "")


class BuildsDialog(QDialog):
    """Manage registrations without changing remembered VM executable paths."""
    def __init__(self, parent, settings):
        super().__init__(parent)
        self.setWindowTitle("Solstice builds")
        self.resize(1200, 680)
        self.original = dict(settings.get("builds", {}))
        self.original_default = settings.get("solstice", "")
        self.registered = dict(self.original)
        self.default = self.original_default
        self.vm_builds = settings.get("vm_builds", {})
        self.sessions = settings.get("sessions", [])
        self.original_notes = dict(settings.get("build_notes", {}))
        self.notes = dict(self.original_notes)
        layout = QVBoxLayout(self)
        self.default_label = QLabel()
        self.default_label.setWordWrap(True)
        self.default_label.setTextFormat(Qt.TextFormat.PlainText)
        self.default_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(self.default_label)
        hint = QLabel("Select a registered build to edit, remove or make it the global default. "
                      "Changes are staged until Apply. Remembered per-VM IPL executable paths are unchanged.")
        hint.setWordWrap(True)
        layout.addWidget(hint)
        self.table = HardwareDialog.make_table(["Build name", "Status", "Default", "VM preferences", "Version", "Branch", "Built (UTC)", "Commit", "Executable"])
        layout.addWidget(self.table, 1)
        actions = QHBoxLayout()
        self.add_button = QPushButton("Add build…")
        self.edit_button = QPushButton("Edit selected…")
        self.default_button = QPushButton("Set as default")
        self.remove_button = QPushButton("Remove registration")
        self.discover_button = QPushButton("Discover builds…")
        self.custom_button = QPushButton("Browse for default…")
        for button, callback in [(self.add_button, self.add_build), (self.edit_button, self.edit_build),
                                 (self.default_button, self.set_default), (self.remove_button, self.remove_build),
                                 (self.discover_button, self.discover), (self.custom_button, self.custom_default)]:
            button.clicked.connect(callback)
            actions.addWidget(button)
        layout.addLayout(actions)
        extras = QHBoxLayout()
        for label, callback in [("Inspect default", self.inspect_default), ("Refresh metadata", self.refresh_metadata), ("Check upstream", self.check_upstream),
                                ("Compare builds", self.compare_builds), ("Build notes…", self.edit_notes),
                                ("Copy info", self.copy_info)]:
            button = QPushButton(label)
            button.clicked.connect(callback)
            extras.addWidget(button)
        layout.addLayout(extras)
        self.details = QPlainTextEdit()
        self.details.setReadOnly(True)
        layout.addWidget(self.details, 1)
        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Apply | QDialogButtonBox.StandardButton.Cancel)
        self.buttons.button(QDialogButtonBox.StandardButton.Apply).clicked.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        layout.addWidget(self.buttons)
        self.table.itemSelectionChanged.connect(self.update_actions)
        self.table.cellDoubleClicked.connect(self.edit_build)
        self.refresh()

    @staticmethod
    def executable_path(value):
        # Expand home paths and PATH commands; no executable is run here.
        import shutil
        p = str(Path(value).expanduser())
        return str(Path(shutil.which(p) or p).resolve()) if value else ""

    @classmethod
    def same_path(cls, left, right):
        return bool(left and right and cls.executable_path(left) == cls.executable_path(right))

    def selected(self):
        item = self.table.item(self.table.currentRow(), 0)
        return item.text() if item else None

    def changed(self):
        return self.registered != self.original or self.default != self.original_default or self.notes != self.original_notes

    def refresh(self, selected=None):
        previous = selected or self.selected()
        self.default_label.setText("Global default: " + (self.default or "Not configured")
                                   + (" (available)" if core.is_executable(self.default) else " (unavailable)"))
        rows = []
        for name, path in sorted(self.registered.items(), key=lambda x: x[0].casefold()):
            count = sum(self.same_path(path, entry.get("executable", ""))
                        for entry in self.vm_builds.values() if isinstance(entry, dict))
            meta = build_info.inspect(path)
            rows.append((name, "Available" if core.is_executable(path) else "Missing / not executable",
                         "Yes" if self.same_path(path, self.default) else "", count,
                         meta.get("version", "Unknown"), meta.get("branch", "Unknown"),
                         meta.get("built_utc", "Unknown"), meta.get("commit", "Unknown"), path))
        self.table.blockSignals(True)
        try:
            HardwareDialog.fill_table(self.table, rows)
        finally:
            self.table.blockSignals(False)
        for index, row in enumerate(rows):
            if row[0] == previous:
                self.table.selectRow(index)
                break
        self.update_actions()

    def update_actions(self):
        name = self.selected()
        path = self.registered.get(name, "")
        self.edit_button.setEnabled(name in self.registered)
        self.remove_button.setEnabled(name in self.registered)
        self.default_button.setEnabled(bool(path and core.is_executable(path)
                                            and not self.same_path(path, self.default)))
        self.buttons.button(QDialogButtonBox.StandardButton.Apply).setEnabled(self.changed())
        if path:
            self.details.setPlainText(self.info_text(name, path))
        elif self.default:
            self.details.setPlainText("Global default (not selected as a registration)\n" + self.info_text("Default", self.default))
        else:
            self.details.setPlainText("No registered build selected.")

    def info_text(self, name, path, upstream=False):
        meta = build_info.inspect(path)
        if upstream:
            meta.update(build_info.checkout(path, meta.get("commit"), upstream=True))
        else:
            meta.update(build_info.checkout(path, meta.get("commit")))
        used = [s["started"] for s in self.sessions if isinstance(s, dict)
                and isinstance(s.get("started"), str) and isinstance(s.get("executable"), str)
                and s["executable"] and self.same_path(path, s["executable"])]
        meta["last_launcher_use_of_path"] = max(used, default="Not recorded")
        meta["notes"] = self.notes.get(name, "")
        return json.dumps(meta, indent=2, ensure_ascii=False)

    def inspect_default(self):
        self.table.setCurrentCell(-1, -1)
        self.table.clearSelection()
        self.update_actions()

    def refresh_metadata(self):
        build_info.refresh()
        self.refresh()

    def check_upstream(self):
        name = self.selected() or "Default"
        path = self.registered.get(name, self.default)
        if not path:
            return
        # Only explicit user action contacts upstream. No fetch or source mutation.
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            self.details.setPlainText(self.info_text(name, path, upstream=True))
        finally:
            QApplication.restoreOverrideCursor()

    def compare_builds(self):
        names = ["Default", *sorted(self.registered)]
        d = Form(self, "Compare build metadata")
        left = d.row("First", combo(names, self.selected() or "Default"))
        right = d.row("Second", combo(names, "Default"))
        if d.run():
            a, b = left.currentText(), right.currentText()
            self.details.setPlainText(a + "\n" + self.info_text(a, self.registered.get(a, self.default))
                                      + "\n\n" + b + "\n" + self.info_text(b, self.registered.get(b, self.default)))

    def edit_notes(self):
        name = self.selected() or "Default"
        notes, ok = QInputDialog.getMultiLineText(self, "Build notes", name, self.notes.get(name, ""))
        if ok:
            self.notes[name] = notes
            self.update_actions()

    def copy_info(self):
        QApplication.clipboard().setText(self.details.toPlainText())

    def build_form(self, old_name=None):
        d = Form(self, "Edit build" if old_name is not None else "Add build")
        name = d.row("Build name", QLineEdit(old_name or ""))
        row, executable = file_field(d, self.registered.get(old_name, ""), start_dir=Path.home() / "src")
        d.row("Executable", row)
        if not d.run():
            return
        try:
            new_name = name.text().strip()
            path = self.executable_path(executable.text().strip())
            if not new_name or new_name.casefold() == "default":
                raise ValueError("Use a nonempty build name other than Default")
            if new_name != old_name and new_name in self.registered:
                raise ValueError("That name is already registered; select it to edit")
            if not core.is_executable(path):
                raise ValueError("Executable not found or not executable")
            if old_name is not None:
                del self.registered[old_name]
                if old_name in self.notes:
                    self.notes[new_name] = self.notes.pop(old_name)
            self.registered[new_name] = path
            self.refresh(new_name)
        except Exception as exc:
            error(self, exc)

    def add_build(self):
        self.build_form()

    def edit_build(self, *_):
        name = self.selected()
        if name in self.registered:
            self.build_form(name)

    def set_default(self):
        name = self.selected()
        path = self.registered.get(name, "")
        if core.is_executable(path):
            self.default = path
            self.refresh(name)

    def custom_default(self):
        path, _ = QFileDialog.getOpenFileName(self, "Choose default Solstice executable",
                                             self.default or str(Path.home() / "src"))
        if path:
            if not core.is_executable(path):
                error(self, "Executable not found or not executable")
                return
            self.default = self.executable_path(path)
            self.refresh()

    def remove_build(self):
        name = self.selected()
        if name in self.registered and optional_confirm(self, "remove_build", "Remove registration for " + name
                                            + "? The executable, default path and remembered VM paths are not deleted or changed."):
            del self.registered[name]
            self.notes.pop(name, None)
            self.refresh()

    def discover(self):
        try:
            candidates = core.discover_builds()
            unique = {}
            for name, path in candidates:
                canonical = self.executable_path(path)
                if not any(self.same_path(canonical, existing) for existing in self.registered.values()):
                    unique.setdefault(canonical, name)
            if not unique:
                QMessageBox.information(self, "Discover builds", "No unregistered compiled builds found under ~/src.")
                return
            d = QDialog(self)
            d.setWindowTitle("Discover compiled Solstice builds")
            d.resize(900, 440)
            layout = QVBoxLayout(d)
            layout.addWidget(QLabel("Select one or more compiled builds to register."))
            table = HardwareDialog.make_table(["Suggested name", "Executable"])
            table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
            HardwareDialog.fill_table(table, [(name, path) for path, name in unique.items()])
            layout.addWidget(table, 1)
            select_all = QPushButton("Select all")
            select_all.clicked.connect(table.selectAll)
            layout.addWidget(select_all)
            buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
            buttons.accepted.connect(d.accept)
            buttons.rejected.connect(d.reject)
            layout.addWidget(buttons)
            if d.exec() != QDialog.DialogCode.Accepted:
                return
            for index in sorted(table.selectionModel().selectedRows(), key=lambda i: i.row()):
                name, path = (table.item(index.row(), i).text() for i in range(2))
                if not core.is_executable(path):
                    continue
                base, suffix = name, 2
                while name in self.registered:
                    name = f"{base} {suffix}"
                    suffix += 1
                self.registered[name] = path
            self.refresh()
        except Exception as exc:
            error(self, exc)

    def apply_to(self, settings):
        if (settings.get("builds", {}) != self.original
                or settings.get("solstice", "") != self.original_default
                or settings.get("build_notes", {}) != self.original_notes):
            raise ValueError("Build settings changed externally; reopen Builds and try again")
        # Only these two keys are changed. Existing sessions and exact VM paths survive.
        settings["builds"] = dict(self.registered)
        settings["build_notes"] = dict(self.notes)
        if self.default != self.original_default:
            settings["follow_upstream"] = False
        settings["solstice"] = self.default

    def reject(self):
        if not self.changed() or yes(self, "Discard staged build changes?"):
            super().reject()


class HardwareDialog(QDialog):
    def __init__(self, parent, vm, executable, root, *, editor=None):
        super().__init__(parent)
        self.setWindowTitle("Hardware — " + vm.name)
        self.resize(1020, 700)
        self.edit = editor if editor is not None else HardwareEdit(vm, executable, root)
        self.layout = QVBoxLayout(self)
        self.layout.addWidget(QLabel("Changes are staged. Existing disks are never resized or deleted."))
        self.tabs = QTabWidget()
        self.layout.addWidget(self.tabs, 1)
        self.setup_guided_pages()
        advanced = QWidget()
        advanced_layout = QVBoxLayout(advanced)
        advanced_layout.addWidget(QLabel("Raw configuration fields — use for custom hardware and experimental settings."))
        self.fields = self.make_table(["Section", "Key", "Value"])
        advanced_layout.addWidget(self.fields, 1)
        advanced_buttons = QHBoxLayout()
        for label, fn in [("Edit value", self.edit_value), ("Add device / field", self.add_field),
                          ("Remove device", self.remove_device), ("Disk operations", self.disks)]:
            b = QPushButton(label)
            b.clicked.connect(fn)
            advanced_buttons.addWidget(b)
        advanced_buttons.addStretch(1)
        advanced_layout.addLayout(advanced_buttons)
        self.tabs.addTab(advanced, "Advanced")
        self.raw_tab = None
        if not getattr(self.edit, "remote", False):
            self.raw_tab = QWidget()
            raw_layout = QVBoxLayout(self.raw_tab)
            hint = QLabel("Edit the complete chassis.toml, including experimental settings. "
                          "Changes are staged; structured views may not understand every field.")
            hint.setWordWrap(True)
            raw_layout.addWidget(hint)
            self.raw_editor = viewer()
            raw_layout.addWidget(self.raw_editor, 1)
            raw_buttons = QHBoxLayout()
            edit_raw = QPushButton("Edit raw TOML…")
            edit_raw.clicked.connect(self.edit_raw_toml)
            raw_buttons.addWidget(edit_raw)
            raw_buttons.addStretch()
            override = QPushButton("Apply with validation override…")
            override.setToolTip("Only a native Solstice rejection can be overridden; syntax and safety checks remain mandatory.")
            override.clicked.connect(self.apply_raw_override)
            raw_buttons.addWidget(override)
            raw_layout.addLayout(raw_buttons)
            self.raw_notice = QLabel()
            self.raw_notice.setWordWrap(True)
            raw_layout.addWidget(self.raw_notice)
            self.tabs.addTab(self.raw_tab, "Raw TOML")
        self.diff = viewer()
        self.tabs.addTab(self.diff, "Change preview")
        self.skip_native_validation = None
        if self.raw_tab is not None:
            self.validation_build_label = QLabel("Validation executable: " + str(self.edit.executable))
            self.validation_build_label.setTextFormat(Qt.TextFormat.PlainText)
            self.validation_build_label.setWordWrap(True)
            self.validation_build_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            self.layout.addWidget(self.validation_build_label)
            self.skip_native_validation = QCheckBox("Expert: skip native Solstice validation")
            self.skip_native_validation.setToolTip("For experimental builds or unsupported config commands. Host safety checks still run. Applies only to this editor session.")
            self.layout.addWidget(self.skip_native_validation)
        self.hardware_status = QLabel("No staged changes.")
        self.hardware_status.setTextFormat(Qt.TextFormat.PlainText)
        self.hardware_status.setWordWrap(True)
        self.layout.addWidget(self.hardware_status)
        self.buttons = QWidget()
        row = QHBoxLayout(self.buttons)
        self.layout.addWidget(self.buttons)
        row.addStretch(1)
        self.hardware_buttons = {}
        for label, fn in [("Validate", self.validate), ("Cancel", self.reject), ("Close", self.apply)]:
            b = QPushButton(label)
            b.setAutoDefault(False)
            b.clicked.connect(fn)
            row.addWidget(b)
            self.hardware_buttons[label] = b
        self.save_close_button = self.hardware_buttons["Close"]
        self.fields.cellDoubleClicked.connect(lambda *_: self.edit_value())
        self.worker = None
        self.refresh()

    def showEvent(self, event):
        super().showEvent(event)
        QTimer.singleShot(0, self.fit_hardware_dialog)

    def fit_hardware_dialog(self):
        screen = self.screen()
        if screen is None or not self.isVisible():
            return
        area = screen.availableGeometry()
        frame = self.frameGeometry()
        extra_w = max(0, frame.width() - self.width())
        extra_h = max(0, frame.height() - self.height())
        self.resize(min(self.width(), max(1, area.width() - extra_w)),
                    min(self.height(), max(1, area.height() - extra_h)))
        frame = self.frameGeometry()
        self.move(max(area.left(), min(frame.left(), area.right() - frame.width() + 1)),
                  max(area.top(), min(frame.top(), area.bottom() - frame.height() + 1)))

    @staticmethod
    def make_table(headers):
        table = QTableWidget(0, len(headers))
        table.setHorizontalHeaderLabels(headers)
        table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        table.horizontalHeader().setStretchLastSection(True)
        table.verticalHeader().hide()
        return table

    @staticmethod
    def fill_table(table, rows):
        selected = table.item(table.currentRow(), 0)
        previous = selected.text() if selected else None
        table.setRowCount(len(rows))
        for i, values in enumerate(rows):
            for j, value in enumerate(values):
                table.setItem(i, j, QTableWidgetItem(str(value)))
        if rows:
            index = next((i for i, values in enumerate(rows) if str(values[0]) == previous), 0)
            table.selectRow(index)

    def setup_guided_pages(self):
        guided = QWidget()
        layout = QHBoxLayout(guided)
        self.categories = QListWidget()
        self.categories.setMaximumWidth(185)
        layout.addWidget(self.categories)
        self.device_pages = QStackedWidget()
        layout.addWidget(self.device_pages, 1)
        self.category_tables = {}
        self.category_actions = {}
        def page(name, hint, headers, actions):
            self.categories.addItem(name)
            panel = QWidget()
            box = QVBoxLayout(panel)
            title = QLabel(name)
            title.setObjectName("sectionTitle")
            box.addWidget(title)
            explanation = QLabel(hint)
            explanation.setWordWrap(True)
            box.addWidget(explanation)
            table = self.make_table(headers)
            box.addWidget(table, 1)
            self.category_tables[name] = table
            buttons = QHBoxLayout()
            self.category_actions[name] = {}
            for label, callback in actions:
                button = QPushButton(label)
                button.clicked.connect(callback)
                buttons.addWidget(button)
                self.category_actions[name][label] = button
            buttons.addStretch(1)
            box.addLayout(buttons)
            self.device_pages.addWidget(panel)
            return table
        system = page("System", "Edit system identity and memory. Changing the model, feature or firmware image may prevent an existing LIC from IPLing.",
                      ["Setting", "Value"], [("Edit selected setting…", self.edit_system),
                      ("Clock…", self.configure_clock), ("Tracing…", self.configure_tracing), ("B10 MFIOP…", self.configure_mfiop)])
        system.cellDoubleClicked.connect(lambda *_: self.edit_system())
        page("Disk units", "System/38 uses filename-declared storage; AS/400 uses disk unit declarations. Existing images are never resized or deleted.",
             ["Unit", "Type", "Capacity", "Image", "Load source"], [("Disk operations…", self.disks)])
        if self.edit.config.get("machine", {}).get("model") == "B10":
            self.category_tables["Disk units"].setToolTip(hw.B10_LAYOUT)
        page("Tape drive", "Configure the emulated tape device. Mount and eject cartridges in the separate Tape dialog.",
             ["Setting", "Value"], [("Configure tape…", self.configure_tape), ("Remove tape drive", self.remove_tape)])
        page("Workstations", "Conventional displays use TN5250. Native 6140 and 2661 displays use plain Telnet or TWX1.",
             ["Address", "Device", "TCP port", "Protocol"], [("Controller layout…", self.configure_workstation),
             ("Add workstation…", self.add_station), ("Edit workstation…", self.edit_station), ("Remove workstation", self.remove_station)])
        page("Printers", "Configure twinax printer addresses and output paths.",
             ["Address", "Device", "Output"], [("Add printer…", self.add_printer), ("Edit printer…", self.edit_printer), ("Remove printer", self.remove_printer)])
        page("LAN adapter", "Add or configure an adapter independently of host network setup. Select an existing TAP, leave it disconnected, or enter a custom interface name.",
             ["Setting", "Value"], [("Configure LAN…", self.configure_lan), ("Remove LAN adapter", self.remove_lan)])
        page("Meridian / SNA", "Connect a native B10 6152 or System/38 SDLC line to Ethernet, DLSw or a Snusnu concentrator. "
             "The converter role is opposite the guest's role. Host TAP interfaces must already exist.",
             ["Machine line", "Station (hex)", "Role", "Destination"],
             [("Add route…", self.add_meridian_route), ("Edit route…", self.edit_meridian_route),
              ("Remove route…", self.remove_meridian_route)])
        self.categories.currentRowChanged.connect(self.device_pages.setCurrentIndex)
        self.categories.setCurrentRow(0)
        self.tabs.addTab(guided, "Hardware")

    def refresh_guided(self):
        cfg = self.edit.config
        self.system_rows = [(section, key, value)
                            for section in ("machine", "iop", "listen")
                            for key, value in cfg.get(section, {}).items()
                            if not isinstance(value, dict)]
        mode = self.edit.mfiop_mode()
        self.category_actions["System"]["B10 MFIOP…"].setEnabled(mode is not None)
        names = {"model": "System model", "feature": "Processor feature",
                 "main_store": "Main storage (MB)", "image": "Firmware image",
                 "environment": "Environment", "addresses": "Listener addresses",
                 "control_port": "Control port"}
        self.fill_table(self.category_tables["System"],
                        [(names.get(key, section + "." + key), str(value))
                         for section, key, value in self.system_rows] +
                        [("Trace log", "Enabled" if cfg.get("log", {}).get("trace") is True else "Disabled" if cfg.get("log", {}).get("trace") is False else "Build default")] +
                        ([("B10 MFIOP mode", mode), ("Console protocol", hw.console_protocol(cfg)),
                          *([("Snapshots and resume", "Unavailable with own-code 2507")]
                            if mode in ("own", "implicit-own") else [])] if mode else []))
        try:
            disk_catalog = self.edit.disk_catalog()
        except ValueError:
            disk_catalog = {}
        def disk_capacity(disk):
            sectors = disk_catalog.get(disk.get("type"))
            return hw.capacity_label(sectors) if sectors is not None else "Unknown"
        disk_rows = [(n, d.get("type", ""), disk_capacity(d), d.get("image", ""),
                      "Yes" if d.get("load_source") else "") for n, d in cfg.get("disk_unit", {}).items()]
        if core.is_system38(cfg) and not getattr(self.edit, "remote", False):
            try:
                disk_rows = s38_storage.inventory(self.edit.vm)
            except (OSError, ValueError) as exc:
                disk_rows = [("", "Storage unavailable", str(exc), "", "")]
        self.fill_table(self.category_tables["Disk units"], disk_rows)
        tape = cfg.get("tape")
        self.fill_table(self.category_tables["Tape drive"],
                        [(k.replace("_", " ").capitalize(), v) for k, v in tape.items()] if tape is not None
                        else [("Status", "Not configured")])
        self.category_actions["Tape drive"]["Remove tape drive"].setEnabled(tape is not None)
        self.category_actions["Workstations"]["Controller layout…"].setEnabled(
            cfg.get("machine", {}).get("model") in hw.WORKSTATION_CONTROLLERS)
        self.fill_table(self.category_tables["Workstations"],
                        [(d.address, d.device, d.port, d.protocol) for d in hw.console_displays(cfg)])
        self.fill_table(self.category_tables["Printers"],
                        [(addr, row.get("device", ""), row.get("output", ""))
                         for addr, row in printer_rows(cfg).items()])
        lan = cfg.get("lan")
        self.fill_table(self.category_tables["LAN adapter"],
                        [("Adapter type", lan.get("type", "Not specified")),
                         ("Host wire", lan.get("mode") or lan.get("tap") or
                          ("Build default" if "tap" not in lan else "Disconnected")),
                         *[(k, v) for k, v in lan.items() if k not in ("type", "tap")]]
                        if lan is not None else [("Status", "Not configured")])
        self.category_actions["LAN adapter"]["Remove LAN adapter"].setEnabled(lan is not None)
        routes = cfg.get("meridian", {}).get("line", [])
        self.fill_table(self.category_tables["Meridian / SNA"],
                        [(r.get("machine", ""), r.get("station", ""), r.get("role", "auto"),
                          r.get("tap") or r.get("snusnu") or ("DLSw" if r.get("dlsw") else "Unknown"))
                         for r in routes])
        local = not getattr(self.edit, "remote", False)
        actions = self.category_actions["Meridian / SNA"]
        actions["Add route…"].setEnabled(local and bool(meridian.machines(cfg)))
        actions["Edit route…"].setEnabled(local and bool(routes))
        actions["Remove route…"].setEnabled(local and bool(routes))


    def refresh(self):
        if self.raw_tab is not None:
            self.raw_editor.setPlainText(self.edit.text)
            self.raw_notice.clear()
        rows = []
        def walk(data, prefix=""):
            for k, v in data.items():
                if isinstance(v, dict):
                    part = json.dumps(k) if "." in k else k
                    walk(v, prefix + "." + part if prefix else part)
                elif prefix:
                    rows.append((prefix, k, v))
        walk(self.edit.config)
        self.fields.setRowCount(len(rows))
        self.rows = rows
        for i, (section, key, value) in enumerate(rows):
            for j, x in enumerate((section, key, pretty(value).replace("\n", " "))):
                self.fields.setItem(i, j, QTableWidgetItem(x))
        self.diff.setPlainText((self.edit.diff() or "No chassis changes")
                               + "\nNew blank disks: " + pretty(self.edit.blank)
                               + "\nFirmware imports: " + ", ".join(self.edit.firmware))
        self.update_close_action()
        self.hardware_status.setText("Changes staged — Validate or Save & Close to continue."
                                     if self.edit.has_changes() else "No staged changes.")
        try:
            self.refresh_guided()
        except (AttributeError, KeyError, TypeError, ValueError) as exc:
            if self.raw_tab is None:
                raise
            self.tabs.setTabEnabled(0, False)
            self.tabs.setTabEnabled(1, False)
            self.tabs.setCurrentWidget(self.raw_tab)
            self.raw_notice.setText("Structured views cannot interpret this draft: " + str(exc))
        else:
            self.tabs.setTabEnabled(0, True)
            self.tabs.setTabEnabled(1, True)

    def stage_raw_text(self, text):
        old = self.edit.config
        candidate = tomllib.loads(text)
        if old.get("listen", {}) != candidate.get("listen", {}) and not yes(
                self, "Listener changes may expose console or control sockets. Stage these changes?"):
            return False
        if old.get("disk_unit", {}) != candidate.get("disk_unit", {}) and not yes(
                self, "Raw disk configuration changes can prevent IPL or cause data loss. "
                      "Ensure detached disks have been removed safely from the guest. Stage changes?"):
            return False
        if old.get("machine", {}) != candidate.get("machine", {}) and not yes(
                self, "Machine identity or memory changes can prevent the installed LIC from IPLing. Stage changes?"):
            return False
        self.edit.stage_raw(text)
        self.refresh()
        return True

    def edit_raw_toml(self):
        dialog = QDialog(self)
        dialog.setWindowTitle("Edit raw chassis.toml — staged only")
        dialog.resize(850, 620)
        layout = QVBoxLayout(dialog)
        text = viewer()
        text.setReadOnly(False)
        text.setPlainText(self.edit.text)
        layout.addWidget(text, 1)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        stage_button = buttons.addButton("Stage changes", QDialogButtonBox.ButtonRole.ActionRole)
        validate_button = buttons.addButton("Stage & validate", QDialogButtonBox.ButtonRole.ActionRole)
        stage_button.setAutoDefault(False)
        validate_button.setAutoDefault(False)
        layout.addWidget(buttons)
        buttons.rejected.connect(dialog.reject)
        validate_after = False

        def stage(validate=False):
            nonlocal validate_after
            try:
                if self.stage_raw_text(text.toPlainText()):
                    validate_after = validate
                    dialog.accept()
            except Exception as exc:
                error(dialog, exc)

        stage_button.clicked.connect(lambda: stage(False))
        validate_button.clicked.connect(lambda: stage(True))
        if dialog.exec() == QDialog.DialogCode.Accepted:
            # Return to a visible, unambiguous next step; start validation only
            # after the nested modal event loop has finished.
            self.tabs.setCurrentWidget(self.diff)
            self.hardware_buttons["Validate"].setFocus(Qt.FocusReason.OtherFocusReason)
            if validate_after:
                QTimer.singleShot(0, self.validate)

    def apply_raw_override(self):
        if self.raw_tab is None or not self.edit.diff() or self.worker is not None:
            return
        self.tabs.setCurrentWidget(self.diff)
        if yes(self, "EXPERT OVERRIDE — apply this reviewed draft even if Solstice rejects it?\n\n"
                     "The native validator still runs. Only an explicit nonzero validation result "
                     "may be overridden; malformed TOML, protected/running VMs, stale chassis, "
                     "disk and port checks cannot be bypassed. The previous chassis will be backed up. "
                     "The VM may not IPL. No guest is started."):
            self.work(lambda: self.edit.commit(allow_native_rejection=True), self.saved)

    def edit_system(self):
        i = self.category_tables["System"].currentRow()
        if not 0 <= i < len(self.system_rows):
            return
        section, key, value = self.system_rows[i]
        if section == "machine" and key == "main_store":
            self.edit_row(section, key, value)
        elif isinstance(value, str):
            if section == "machine" and key in ("model", "feature", "image") and not yes(
                    self, "Changing machine identity can prevent the installed LIC from IPLing. Continue?"):
                return
            if section == "machine" and key == "model":
                choices = sorted(set(hw.model_choices()) | {value})
                answer, ok = QInputDialog.getItem(self, "System model", "Model (custom values allowed):",
                                                   choices, choices.index(value), True)
            else:
                answer, ok = QInputDialog.getText(self, "System setting", section + "." + key, text=value)
            if ok:
                self.change(section, key, answer.strip())
        elif section == "listen" and key == "addresses" and isinstance(value, list):
            answer, ok = QInputDialog.getText(self, "Listener addresses", "Comma-separated host addresses:",
                                             text=", ".join(map(str, value)))
            if ok:
                self.change(section, key, [a.strip() for a in answer.split(",") if a.strip()])
        else:
            self.edit_row(section, key, value)

    def configure_clock(self):
        cfg = self.edit.config
        current = cfg.get("clock", {})
        d = Form(self, "Machine clock")
        source = d.row("Clock source", combo(["Default", "host", "instructions"], current.get("source", "Default")))
        rate = d.row("Clock rate (optional)", QLineEdit(str(current.get("rate", ""))))
        tod = d.row("Time-of-day start (optional)", QLineEdit(current.get("tod_start", "")))
        tod.setPlaceholderText("host, ISO date/time, or 0x units")
        note = QLabel("IMPI instruction mode uses instructions per guest second (default 1,000,000). "
                      "Other clock modes use ticks per second, which must divide 4,096,000,000. "
                      "Leave optional fields blank to keep their upstream defaults.")
        note.setWordWrap(True)
        d.row("", note)
        if d.run():
            try:
                value = int(rate.text()) if rate.text().strip() else None
                impi = cfg.get("machine", {}).get("model") in hw.MODELS
                if value is not None and (value <= 0 or (not (impi and source.currentText() == "instructions")
                                                         and 4_096_000_000 % value)):
                    raise ValueError("Invalid clock rate for the selected clock source")
                self.stage_fields([("clock", "source", None if source.currentIndex() == 0 else source.currentText()),
                                   ("clock", "rate", value), ("clock", "tod_start", tod.text().strip() or None)])
            except ValueError as exc:
                error(self, exc)

    def add_meridian_route(self):
        self.meridian_route_form()

    def edit_meridian_route(self):
        index = self.category_tables["Meridian / SNA"].currentRow()
        if index >= 0:
            self.meridian_route_form(index)

    def remove_meridian_route(self):
        if getattr(self.edit, "remote", False):
            return
        index = self.category_tables["Meridian / SNA"].currentRow()
        if index < 0:
            return
        if not yes(self, "Remove this Meridian route? The guest SDLC line will be disconnected if it has no other routes."):
            return
        try:
            self.edit.stage_raw(meridian.stage_route(self.edit.text, index, None))
            self.refresh()
        except (ValueError, KeyError, TypeError) as exc:
            error(self, exc)

    def meridian_route_form(self, index=None):
        if getattr(self.edit, "remote", False):
            return
        cfg = self.edit.config
        existing = cfg.get("meridian", {})
        old = existing.get("line", [])[index] if index is not None else {}
        choices = meridian.machines(cfg)
        if not choices or (old and old.get("machine") not in choices):
            error(self, "Configure explicit own-code B10 MFIOP first, or select a System/38.")
            return
        d = Form(self, "Meridian / SNA route")
        d.resize(650, 500)
        machine = d.row("Machine line (S/38 transmit OU)", combo(choices, old.get("machine")))
        machine.setEnabled(index is None)
        station = d.row("SDLC station (hex)", QLineEdit(old.get("station", "C1")))
        role = d.row("Meridian converter role", combo(meridian.ROLE, old.get("role", "auto")))
        note = QLabel("Meridian secondary means the guest is primary, and vice versa. Auto negotiates.")
        note.setWordWrap(True)
        d.row("", note)
        destination = d.row("Destination", combo(meridian.ROUTES, meridian.kind(old) if old else None))
        tap = d.row("Existing host TAP", combo(tap_choices(old.get("tap", "")), old.get("tap", "")))
        tap.setEditable(True)
        tap.setToolTip("Select an existing host TAP or enter its name manually. The interface must exist at startup.")
        fields = {}
        for key, label in [("own", "Converter MAC"),
                           ("other", "Remote station MAC"), ("snusnu", "Target (NETID.NAME)"),
                           ("cp", "Guest CP (NETID.NAME)"), ("lu", "Guest LU (optional)")]:
            fields[key] = d.row(label, QLineEdit(old.get(key, "")))
        switch = existing.get("dlsw")
        concentrator = existing.get("snusnu")
        shared_label = QLabel()
        shared_label.setWordWrap(True)
        d.row("", shared_label)
        listen = d.row("DLSw listen (optional)", QLineEdit())
        listen.setPlaceholderText("127.0.0.1:2065")
        peers = d.row("DLSw peers (comma separated)", QLineEdit())
        window = d.row("DLSw pacing window (optional)", QLineEdit())
        url = d.row("Concentrator URL", QLineEdit())
        url.setPlaceholderText("wss://host/router/v1/ws")
        host = d.row("Host header (optional)", QLineEdit())
        token_file = d.row("Token file path (not the token)", QLineEdit())
        token_file.setPlaceholderText("snusnu.token")
        def update(*_):
            dest = destination.currentText()
            d.form.setRowVisible(tap, dest == meridian.ROUTES[0])
            for key, field in fields.items():
                d.form.setRowVisible(field, key in ("own", "other") or
                                     (key in ("snusnu", "cp", "lu") and dest == meridian.ROUTES[2]))
            for field in (listen, peers, window):
                d.form.setRowVisible(field, dest == meridian.ROUTES[1] and switch is None)
            for field in (url, host, token_file):
                d.form.setRowVisible(field, dest == meridian.ROUTES[2] and concentrator is None)
            reuse = (dest == meridian.ROUTES[1] and switch is not None or
                     dest == meridian.ROUTES[2] and concentrator is not None)
            shared_label.setText("Existing shared settings will be reused; edit shared settings in Raw TOML." if reuse else
                                 "The token file is read by Solstice at startup, relative to chassis.toml. Do not paste credentials."
                                 if dest == meridian.ROUTES[2] else "")
            d.form.setRowVisible(shared_label, bool(shared_label.text()))
        destination.currentIndexChanged.connect(update)
        update()
        def apply():
            try:
                dest = destination.currentText()
                values = {k: f.text().strip() for k, f in fields.items()}
                route = meridian.make_route(machine.currentText(), station.text().strip(),
                                            role.currentText(), dest, tap=tap.currentText().strip(), own=values["own"],
                                            other=values["other"], target=values["snusnu"], cp=values["cp"],
                                            lu=values["lu"], existing=old)
                shared = None
                if dest == meridian.ROUTES[1] and switch is None:
                    data = meridian.dlsw_config(listen.text().strip(),
                        [p.strip() for p in peers.text().split(",") if p.strip()], window.text().strip())
                    if "listen" in data and not ipaddress.ip_address(meridian.address(data["listen"])[0]).is_loopback:
                        if not yes(d, "Expose the DLSw listener beyond loopback?"):
                            return
                    shared = ("dlsw", data)
                if dest == meridian.ROUTES[2] and concentrator is None:
                    shared = ("snusnu", meridian.snusnu_config(url.text().strip(), host.text().strip(),
                                                              token_file.text().strip()))
                current = (cfg.get("mfiop", {}) if machine.currentText() == "mfiop" else
                           cfg.get("communications_line", {}).get(machine.currentText(), {})).get("line", "")
                candidate = meridian.stage_route(self.edit.text, index, route, shared)
                if current not in ("", "meridian") and not yes(
                        d, "Replace the existing SDLC endpoint with embedded Meridian?"):
                    return
                self.edit.stage_raw(candidate)
                self.refresh()
                d.accept()
            except (ValueError, KeyError, TypeError) as exc:
                error(d, exc)
        d.buttons.accepted.disconnect(d.accept)
        d.buttons.accepted.connect(apply)
        d.run()

    def configure_mfiop(self):
        current = self.edit.config.get("mfiop", {})
        mode = self.edit.mfiop_mode()
        d = Form(self, "B10 MFIOP")
        d.resize(700, 590)
        labels = ["High-level / stand-in", "Native I/O / own-code"]
        if "mfiop" not in self.edit.config:
            labels.insert(0, "Automatic from existing panel firmware (" + str(mode) + ")")
        selection = d.row("Emulation mode", combo(labels, labels[0] if len(labels) == 3 or mode == "stand-in" else labels[1]))
        hint = QLabel("Changing MFIOP mode can affect installed LIC. Optional images "
                      "replace the individual ROM or panel stand-in. Current builds use UDP or Meridian; "
                      "legacy TCP is for older builds only. The selected build validates the result.")
        hint.setWordWrap(True)
        d.row("", hint)
        try:
            old_line = hw.parse_sdlc_line(current.get("line"))
        except ValueError as exc:
            error(self, exc)
            return
        modes = {"": "Disconnected", "udp": "UDP serial pseudowire", "meridian": "Embedded Meridian",
                 "listen": "Legacy TCP listen", "connect": "Legacy TCP connect"}
        line_mode = d.row("6152 line", combo(list(modes.values()), modes[old_line.kind]))
        endpoint = d.row("Local / TCP IP address", QLineEdit(old_line.host or "127.0.0.1"))
        line_port = d.row("Local / TCP port", QLineEdit(str(old_line.port or "")))
        line_port.setPlaceholderText("Required, e.g. 24001")
        peer = d.row("UDP peer IP (optional)", QLineEdit(old_line.peer_host))
        peer_port = d.row("UDP peer port (optional)", QLineEdit(str(old_line.peer_port or "")))
        line_hint = QLabel("Configure embedded routes in Hardware → Meridian / SNA. "
                           "Leaving the peer empty accepts the first sender.")
        line_hint.setWordWrap(True)
        d.row("", line_hint)
        def update_line(*_):
            kind = list(modes)[line_mode.currentIndex()]
            for widget in (endpoint, line_port):
                d.form.setRowVisible(widget, kind in ("udp", "listen", "connect"))
            for widget in (peer, peer_port):
                d.form.setRowVisible(widget, kind == "udp")
            d.form.setRowVisible(line_hint, kind in ("udp", "meridian"))
        line_mode.currentIndexChanged.connect(update_line)
        update_line()
        line_speed = d.row("Line speed (600–19200, default 9600)", QLineEdit(str(current.get("line_speed", ""))))
        rate = d.row("2507 rate (1–16, default 4)", QLineEdit(str(current.get("rate", ""))))
        choices = {}
        for key, (filename, _) in hw.FIRMWARE.items():
            option = d.row(filename, combo(["Default", "stand-in", "image"], current.get(key, "Default")))
            status = QLabel()
            status.setWordWrap(True)
            d.row("Stored image", status)
            def update_status(*_, key=key, option=option, status=status):
                required = option.currentText() == "image" or (
                    selection.currentText().startswith("Automatic") and key == "panel" and mode == "implicit-own")
                status.setText(self.edit.firmware_status(key, required))
            option.currentIndexChanged.connect(update_status)
            selection.currentIndexChanged.connect(update_status)
            update_status()
            field = None
            if not getattr(self.edit, "remote", False):
                row, field = file_field(d)
                field.setPlaceholderText("Optional replacement image")
                d.row("Import " + filename, row)
            choices[key] = option, field
        def number(field, label, low, high, *, required=False):
            value = field.text().strip()
            if not value and not required:
                return None
            if not value.isascii() or not value.isdecimal() or not low <= int(value) <= high:
                field.setFocus()
                field.selectAll()
                raise ValueError(f"{label} is required and must be a whole number ({low}–{high})."
                                 if required else f"{label} must be a whole number ({low}–{high}), or blank.")
            return int(value)

        def apply():
            before, firmware = self.edit.text, self.edit.firmware.copy()
            try:
                kind = list(modes)[line_mode.currentIndex()]
                selected_host = endpoint.text().strip() if kind in ("udp", "listen", "connect") else ""
                entered_port = number(line_port, "6152 port", 1, 65535, required=True) if kind in (
                    "udp", "listen", "connect") else None
                peer_host = peer.text().strip() if kind == "udp" else ""
                entered_peer_port = number(peer_port, "UDP peer port", 1, 65535) if kind == "udp" else None
                proposed = hw.sdlc_line(kind, selected_host, entered_port, peer_host, entered_peer_port)
                line = current.get("line", "") if hw.parse_sdlc_line(proposed) == old_line else proposed
                if line != current.get("line", ""):
                    if getattr(self.edit, "remote", False) and "udp" in (kind, old_line.kind):
                        raise ValueError("Remote UDP endpoint changes require host-side review; edit locally on the VM host")
                    if "meridian" in (kind, old_line.kind):
                        raise ValueError("Configure the line and its routing together in Hardware → Meridian / SNA")
                    if kind in ("listen", "udp") and not ipaddress.ip_address(
                            hw.parse_sdlc_line(line).host.strip("[]")).is_loopback and not yes(
                            d, "Expose the 6152 endpoint beyond loopback?"):
                        return
                speed = number(line_speed, "Line speed", 600, 19200)
                pace = number(rate, "2507 rate", 1, 16)
                choice = selection.currentText()
                automatic = choice.startswith("Automatic")
                new_mode = "own" if choice == "Native I/O / own-code" else "stand-in"
                settings = {"line": line or ("" if current.get("line") == "" else None), "line_speed": speed, "rate": pace}
                for key, (option, field) in choices.items():
                    settings[key] = None if option.currentIndex() == 0 else option.currentText()
                imports = {key: field.text().strip() for key, (_, field) in choices.items() if field and field.text().strip()}
                if automatic:
                    if any(value is not None for value in settings.values()) or imports:
                        raise ValueError("Select explicit native I/O mode before setting 2507 options")
                    d.accept()
                    return
                if new_mode != mode and not yes(
                        d, "Change the B10 MFIOP mode? Installed LIC may require its existing mode."):
                    return
                if new_mode == "stand-in":
                    if imports or line or speed is not None or any(settings[k] == "image" for k in choices):
                        raise ValueError("Disconnect the 6152 and select stand-in firmware to use high-level emulation")
                else:
                    self.edit.configure_mfiop(new_mode)
                for key, value in settings.items():
                    self.edit.set("mfiop", key, value)
                if new_mode == "stand-in":
                    self.edit.configure_mfiop(new_mode)
                for key, source_path in imports.items():
                    target = self.edit.firmware_target(key)
                    replace = target.exists()
                    if (replace or key in self.edit.firmware) and not yes(
                            d, f"Replace existing or staged {target.name} with this firmware image?"):
                        self.edit.text, self.edit.firmware = before, firmware
                        return
                    self.edit.stage_firmware(key, source_path, replace=replace)
                self.refresh()
                d.accept()
            except Exception as exc:
                self.edit.text, self.edit.firmware = before, firmware
                error(d, exc)

        # Validate and stage before accepting so invalid inputs keep this form open.
        d.buttons.accepted.disconnect(d.accept)
        d.buttons.accepted.connect(apply)
        d.run()

    def edit_value(self):
        i = self.fields.currentRow()
        if i < 0:
            return
        self.edit_row(*self.rows[i])

    def edit_row(self, section, key, value):
        if section.startswith("disk_unit."):
            QMessageBox.information(self, "Storage", "Use Disk operations to change disk attachments or load source.")
            return
        if section == "machine" and key in ("model", "feature", "image") and not yes(self, "Changing machine identity can prevent the installed LIC from IPLing. Continue?"):
            return
        if section == "lan" and key == "tap" and sys.platform.startswith("linux"):
            choices = tap_choices(value)
            answer, ok = QInputDialog.getItem(self, "Host TAP", "Select existing TAP (empty = disconnected), or enter a name:",
                                               choices, choices.index(value), True)
            if ok:
                self.change(section, key, answer)
            return
        if section == "machine" and key == "main_store":
            model = self.edit.config["machine"].get("model")
            if model in ("B10", "A02", "F02"):
                note = "Main storage in whole MB. Presets: " + ", ".join(map(str, hw.memory_presets(model)))
                if model == "B10":
                    note += "\n" + hw.B10_DUMP_WARNING
                answer, ok = QInputDialog.getText(self, "Main storage", note, text=str(value))
                if ok:
                    try:
                        hw.validate_memory(model, int(answer))
                        self.change(section, key, int(answer))
                    except ValueError as exc:
                        error(self, exc)
                return
            sizes = hw.RISC_MEMORY if hw.is_risc(model) else hw.MODELS.get(model, (None, (), None, None))[1]
            if sizes:
                answer, ok = QInputDialog.getItem(self, "Main storage", "Memory (MB)", [str(x) for x in sizes], sizes.index(value) if value in sizes else 0, False)
                if ok:
                    self.change(section, key, int(answer))
                return
        if section == "tape" and key == "type":
            model = self.edit.config["machine"].get("model")
            choices = ["6380-001"] if hw.is_risc(model) else list(hw.tape_types(model))
            answer, ok = QInputDialog.getItem(self, "Tape device", "Drive type", choices, choices.index(value) if value in choices else 0, False)
            if ok:
                self.change(section, key, answer)
            return
        answer, ok = QInputDialog.getText(self, "Edit hardware", section + "." + key + " (TOML literal)", text=json.dumps(value))
        if ok:
            try:
                self.change(section, key, tomllib.loads("v = " + answer)["v"])
            except Exception as exc:
                error(self, exc)

    def change(self, section, key, value):
        try:
            if section == "listen" and key == "addresses" and not yes(self, "Network listeners may expose console and control sockets. Apply this staged change?"):
                return
            self.edit.set(section, key, value)
            self.refresh()
        except Exception as exc:
            error(self, exc)

    def stage_fields(self, fields):
        """A group of field changes succeeds together or is rolled back."""
        old = self.edit.text
        try:
            for section, key, value in fields:
                self.edit.set(section, key, value)
        except Exception:
            self.edit.text = old
            raise
        self.refresh()

    def remove_guided(self, section, label):
        if optional_confirm(self, "stage_remove_device", "Remove " + label + " from the staged configuration?"):
            try:
                self.edit.remove(section)
                self.refresh()
            except Exception as exc:
                error(self, exc)

    def configure_tracing(self):
        cfg = self.edit.config
        current = cfg.get("log", {})
        d = Form(self, "Tracing and logs")
        fields = []
        toggles = {"Enabled": True, "Disabled": False}

        def setting(key, label, values):
            selected = next((name for name, value in values.items() if current.get(key) == value),
                            "Build default")
            control = d.row(label, combo(["Build default", *values], selected))
            fields.append((key, control, selected, values))

        detail = {value.title(): value for value in ("silent", "quiet", "verbose")}
        setting("trace", "Trace log", toggles)
        setting("level", "Log verbosity", {"Quiet": "quiet", "Verbose": "verbose"})
        setting("wall_clock", "Operator timestamps", toggles)
        setting("bus_trace", "Bus command tracing", toggles)
        setting("lan_trace", "LAN frame tracing", detail)
        impi = cfg.get("machine", {}).get("model") in hw.MODELS and not hw.risc_chassis(cfg)
        if impi:
            setting("twinax_trace", "Twinax poll tracing", detail)
            setting("sp_trace", "Service processor tracing", toggles)
            count = current.get("ring")
            ring = d.row("Instructions retained in stop dump", spin(0, 65536, count if type(count) is int else 0))
            ring.setSpecialValueText("Build default")
            initial_ring = ring.value()
        setting("keep_state_at_stop", "Retain machine state at stop", toggles)
        note = QLabel("The trace log is opt-in. Trace dumps can contain guest input, including passwords, "
                      "and grow quickly. A retained stop state contains guest RAM. Store both privately.")
        note.setWordWrap(True)
        d.row("", note)
        if d.run():
            changes = [("log", key, values.get(control.currentText()))
                       for key, control, initial, values in fields if control.currentText() != initial]
            if impi and ring.value() != initial_ring:
                changes.append(("log", "ring", ring.value() or None))
            try:
                self.stage_fields(changes)
            except Exception as exc:
                error(self, exc)

    def configure_lan(self):
        cfg = self.edit.config
        current = cfg.get("lan", {})
        risc = hw.risc_chassis(cfg)
        environment = cfg.get("machine", {}).get("environment", "simulator")
        choices = list(hw.lan_adapter_choices(risc, environment))
        # Keep existing and custom adapter types; native validation is authoritative.
        existing = current.get("type", hw.lan_type(cfg.get("machine", {}).get("model")))
        if existing not in choices:
            choices.insert(0, existing)
        d = Form(self, "Configure LAN adapter" if "lan" in cfg else "Add LAN adapter")
        adapter = d.row("Adapter type", combo(choices, existing))
        adapter.setEditable(True)
        initial_mac = str(current.get("mac", ""))
        mac = d.row("Adapter MAC address", QLineEdit(initial_mac))
        mac.setPlaceholderText("Automatic when blank")
        code_options = ["stand-in", "own"]
        if current.get("code", "stand-in") not in code_options:
            code_options.append(current["code"])
        code = d.row("2617 code", combo(code_options, current.get("code", "stand-in")))
        rom_status = d.row("Stored ROM", QLabel())
        rom_status.setWordWrap(True)
        settings = getattr(self.parent(), "settings", {})
        rom_row, rom_source = file_field(d, start_dir=settings.get("media_root") or core.default_media_root(),
            file_filter="V3R2 tape or ROM (*.tap *.TAP *.aws *.AWS *.rom *.ROM);;All files (*)")
        d.row("Import ROM or V3R2 tape", rom_row)
        source_kind = d.row("ROM source type", combo(["V3R2 installation tape", "Extracted 2617 ROM (raw or media header)"]))
        mode_note = d.row("", QLabel("Native 2617 diagnostics can pause an IPL for 2–3 minutes. "
                                      "Changing code can change guest adapter/port resource names."))
        mode_note.setWordWrap(True)
        try:
            inventory = net.links()
        except OSError:
            inventory = {}
        previous = current.get("tap", "")
        profiles = net.inactive_tap_profiles(inventory)
        taps = tap_choices(previous, inventory, profiles)
        tap_row = QWidget()
        tap_layout = QHBoxLayout(tap_row)
        tap_layout.setContentsMargins(0, 0, 0, 0)
        tap = combo(taps, previous)
        tap.setEditable(True)
        tap_layout.addWidget(tap, 1)
        refresh_taps = QPushButton("Refresh TAPs")
        refresh_taps.setEnabled(sys.platform.startswith("linux"))
        tap_layout.addWidget(refresh_taps)
        create_tap_button = QPushButton("Create TAP…")
        create_tap_button.setEnabled(sys.platform.startswith("linux"))
        tap_layout.addWidget(create_tap_button)
        activate_tap_button = QPushButton("Activate TAP…")
        tap_layout.addWidget(activate_tap_button)
        d.row("Host TAP interface", tap_row)
        tap_editable = sys.platform != "darwin" and not current.get("mode")
        d.form.setRowVisible(tap_row, tap_editable)
        wire_mode = None
        vmnet_inputs = {}
        if sys.platform == "darwin":
            modes = ["Keep existing wire", *net.VMNET_REQUIRED]
            initial_mode = current.get("mode", "") if current else "none"
            wire_mode = d.row("Host wire mode", combo(modes, initial_mode if initial_mode in modes else modes[0]))
            for key, label in (("interface", "Physical interface"), ("network_id", "Isolated network UUID"),
                               ("host_address", "Host IPv4 address / prefix"), ("guest_address", "Guest static IPv4 address"),
                               ("dhcp_end", "Last DHCP IPv4 address"), ("gateway", "Guest gateway"),
                               ("dns", "Guest DNS server")):
                vmnet_inputs[key] = d.row(label, QLineEdit(str(current.get(key, ""))))
            interfaces = net.bridge_interfaces()
            vmnet_inputs["interface"].setPlaceholderText(
                "Eligibility unavailable" if interfaces is None else "Eligible: " + (", ".join(interfaces) or "none"))
        hint = QLabel()
        hint.setWordWrap(True)
        d.row("", hint)
        preview = viewer()
        preview.setMaximumHeight(105)
        d.row("Staged field preview", preview)
        def update(*_):
            supported = not risc and cfg.get("machine", {}).get("model") in hw.MODELS and adapter.currentText().strip() == "2617-001"
            own = supported and code.currentText() == "own"
            for widget in (code, mode_note):
                d.form.setRowVisible(widget, supported)
            for widget in (rom_status, rom_row, source_kind):
                d.form.setRowVisible(widget, own)
            if own:
                rom_status.setText(self.edit.firmware_status("lan", True))
            name = tap.currentText().strip()
            link = inventory.get(name)
            if not name:
                message = "Disconnected (empty TAP name)."
            elif link and link.kind == "tap":
                message = f"Existing TAP — {'up' if link.up else 'down'}, bridge: {link.master or 'none'}."
            elif link:
                message = "This name exists but is not a TAP interface."
            elif name in profiles:
                message = "Inactive NetworkManager TAP profile — activate it before connecting."
                if len(profiles[name]) != 1:
                    message += " Multiple matching profiles; resolve the ambiguity in NetworkManager."
            else:
                message = "TAP not detected. Use Create TAP or Host Network before connecting."
            activate_tap_button.setEnabled(tap_editable and len(profiles.get(name, [])) == 1)
            wire = {"tap": name} if tap_editable else {}
            if tap_editable:
                count = sum(link.kind == "tap" for link in inventory.values())
                message += f" Detected {count} host TAP interface{'s' if count != 1 else ''}."
                message += f" {len(profiles)} inactive TAP profile(s)."
                message += " VM fields are staged. Create/Activate TAP changes the host immediately."
            else:
                message = "The existing host wire declaration is preserved."
            if wire_mode is not None:
                mode = wire_mode.currentText()
                visible = net.VMNET_REQUIRED.get(mode, ()) + net.VMNET_OPTIONAL.get(mode, ())
                for key, field in vmnet_inputs.items():
                    d.form.setRowVisible(field, key in visible)
                if mode in net.VMNET_REQUIRED:
                    wire = {"mode": mode, **{key: vmnet_inputs[key].text().strip() for key in visible}}
                    message = ("No host wire is attached." if mode == "none" else
                               "vmnet needs host authorization. Set the matching static IPv4 address in OS/400. "
                               "Use an address with a prefix for bridged mode.")
            hint.setText(message)
            fields = {"type": adapter.currentText().strip(), **wire, "mac": mac.text().strip()}
            if supported:
                fields["code"] = code.currentText()
            preview.setPlainText("[lan]\n" + "\n".join(f"{key} = {json.dumps(value)}" for key, value in fields.items()))
            d.buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(bool(adapter.currentText().strip()))
        def populate_taps(current_name):
            tap.clear()
            tap.addItems(tap_choices(current_name, inventory, profiles))
            for i in range(tap.count()):
                name = tap.itemText(i)
                if name in profiles:
                    tap.setItemData(i, "Inactive NetworkManager TAP profile", Qt.ItemDataRole.ToolTipRole)
                elif name in inventory:
                    tap.setItemData(i, "Existing TAP device", Qt.ItemDataRole.ToolTipRole)
            tap.setCurrentText(current_name)
            update()

        def reload_taps():
            try:
                current_name = tap.currentText()
                discovered = net.links()
                discovered_profiles = net.inactive_tap_profiles(discovered)
                inventory.clear()
                inventory.update(discovered)
                profiles.clear()
                profiles.update(discovered_profiles)
                populate_taps(current_name)
            except OSError as exc:
                error(d, exc)

        def run_plan(plan):
            if plan is None:
                return
            result = TapProgress(d, plan).run()
            tap.setCurrentText(tap_plan_name(plan))
            reload_taps()
            QMessageBox.information(d, "Host TAP ready", result + "\n\nApply the VM hardware changes separately.")

        def activate_here():
            try:
                run_plan(approve_tap_activation(d, tap.currentText().strip()))
            except Exception as exc:
                error(d, exc)

        def create_here():
            try:
                requested = tap.currentText().strip()
                plan = tap_creation_plan(d, requested if requested not in inventory else "", tap_reserved_names(self.edit.vm_root))
                run_plan(plan)
            except Exception as exc:
                error(d, exc)

        refresh_taps.clicked.connect(reload_taps)
        create_tap_button.clicked.connect(create_here)
        activate_tap_button.clicked.connect(activate_here)
        adapter.currentTextChanged.connect(update)
        code.currentTextChanged.connect(update)
        tap.currentTextChanged.connect(update)
        mac.textChanged.connect(update)
        if wire_mode is not None:
            wire_mode.currentTextChanged.connect(update)
            for field in vmnet_inputs.values():
                field.textChanged.connect(update)
        populate_taps(previous)
        def apply():
            before, firmware = self.edit.text, self.edit.firmware.copy()
            try:
                name = tap.currentText().strip()
                if tap_editable and name and name != previous:
                    net.tap_name(name)
                    if name in inventory and inventory[name].kind != "tap":
                        raise ValueError("Selected host interface is not a TAP")
                    if name in profiles:
                        plan = approve_tap_activation(d, name)
                        if plan is None:
                            return  # Keep dialog open; no host or VM change.
                        run_plan(plan)
                kind = adapter.currentText().strip()
                if not kind:
                    raise ValueError("Enter an adapter type")
                if risc and kind != current.get("type"):
                    if kind == "2617-001" and environment != "hardware":
                        raise ValueError("RISC 2617 requires the hardware firmware environment")
                    if kind == "2625-001":
                        raise ValueError("2625 is a CISC-only adapter")
                supported = not risc and cfg.get("machine", {}).get("model") in hw.MODELS and kind == "2617-001"
                previous_code = current.get("code", "stand-in")
                # Preserve custom/unsupported configurations rather than silently changing mode.
                selected = code.currentText() if supported else previous_code
                if not supported and previous_code == "own" and kind != current.get("type"):
                    raise ValueError("Switch to stand-in code before changing the adapter type")
                if selected != previous_code and not yes(d, "Change LAN code mode? Guest resource names may change."):
                    return
                self.edit.set("lan", "type", kind)
                if mac.text() != initial_mac:
                    self.edit.set("lan", "mac", net.lan_mac(mac.text().strip()))
                if tap_editable and ("lan" not in cfg or name != previous):
                    self.edit.set("lan", "tap", name)
                if wire_mode is not None:
                    mode = wire_mode.currentText()
                    values = {key: field.text().strip() for key, field in vmnet_inputs.items()}
                    if mode in net.VMNET_REQUIRED and (mode != current.get("mode") or
                            any(values[key] != current.get(key, "")
                                for key in net.VMNET_REQUIRED[mode] + net.VMNET_OPTIONAL[mode])):
                        if current and mode != current.get("mode") and not yes(
                                d, "Stage the new host wire mode and replace the previous wire settings?"):
                            self.edit.text = before
                            return
                        for key, value in net.vmnet_fields(current, mode, values).items():
                            self.edit.set("lan", key, value)
                elif "lan" not in cfg and not tap_editable:
                    self.edit.set("lan", "tap", "")
                if supported:
                    source = rom_source.text().strip()
                    data = None
                    replace = False
                    if selected == "own" and source:
                        replace = self.edit.firmware_target("lan").exists()
                        if (replace or "lan" in self.edit.firmware) and not yes(d, "Replace the stored or staged 2617 ROM?"):
                            self.edit.text, self.edit.firmware = before, firmware
                            return
                        if source_kind.currentIndex() == 0:
                            QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
                            try:
                                data = lan_firmware.extract_rom(self.edit.executable, source)
                            finally:
                                QApplication.restoreOverrideCursor()
                        else:
                            data = hw.read_firmware("lan", source)
                    self.edit.configure_lan_code(selected, data=data, replace=replace)
                self.refresh()
                d.accept()
            except Exception as exc:
                self.edit.text, self.edit.firmware = before, firmware
                error(d, exc)
        d.buttons.accepted.disconnect(d.accept)
        d.buttons.accepted.connect(apply)
        d.run()

    def remove_lan(self):
        if "lan" in self.edit.config:
            self.remove_guided("lan", "LAN adapter")

    def configure_tape(self):
        cfg = self.edit.config
        current = cfg.get("tape", {})
        risc = hw.risc_chassis(cfg)
        choices = ["6380-001"] if risc else list(hw.tape_types(cfg.get("machine", {}).get("model")))
        default = hw.MODELS.get(cfg.get("machine", {}).get("model"), (None, None, None, "6341-001"))[3] if not risc else "6380-001"
        existing = current.get("type", default)
        if existing not in choices:
            choices.append(existing)
        d = Form(self, "Configure tape drive" if "tape" in cfg else "Add tape drive")
        drive = d.row("Drive type", combo(choices, existing))
        drive.setEditable(True)
        serial = d.row("Serial (optional)", QLineEdit(str(current.get("serial", ""))))
        if not d.run():
            return
        try:
            kind = drive.currentText().strip()
            if not kind:
                raise ValueError("Enter a drive type")
            fields = [("tape", "type", kind)]
            if serial.text().strip() or "serial" in current:
                fields.append(("tape", "serial", serial.text().strip()))
            if risc and "tape_controller" not in cfg:
                fields.append(("tape_controller", "type", "63A0-001"))
            self.stage_fields(fields)
        except Exception as exc:
            error(self, exc)

    def remove_tape(self):
        if "tape" in self.edit.config:
            self.remove_guided("tape", "tape drive (controller configuration retained)")

    def selected_device(self, category):
        table = self.category_tables[category]
        item = table.item(table.currentRow(), 0)
        return item.text() if item else None

    def suggest_station_port(self, used):
        default_port = core.suggest_port(self.edit.vm_root, 2325)
        while default_port in used:
            if default_port >= 65535:
                raise ValueError("No free port found")
            default_port = core.suggest_port(self.edit.vm_root, default_port + 1)
        return default_port

    def configure_workstation(self):
        cfg = self.edit.config
        try:
            current = hw.workstation_position(cfg)
            index = 0 if current is None else 1 if current == 2 else 2
            model = cfg["machine"]["model"]
            d = Form(self, f"{model} workstation controller")
            layouts = hw.workstation_layouts(model)
            layout = d.row("Layout", combo(layouts, layouts[index]))
            positions = list(map(str, hw.controller_positions("lan" in cfg)))
            slot = d.row("Hybrid card position", combo(positions, str(current) if index == 2 else "4"))
            device = d.row("Additional display", combo(hw.CABLE_DISPLAYS))
            reference = next((item for item in hw.console_displays(cfg) if item.group == "twinax_station" and not item.primary), None)
            if reference and reference.device in hw.CABLE_DISPLAYS:
                device.setCurrentText(reference.device)
            default = reference.port if reference else self.suggest_station_port(set(hw.listener_ports(cfg)))
            port = d.row("Additional display TCP port", spin(1024, 65535, default))
            printer_hint = " The B10 also adds a 5225-1 at 2.0.1." if model == "B10" else ""
            note = QLabel("Card 2 replaces the conventional console with 2.0.0." + printer_hint +
                          " A hybrid controller adds a separate display. Use Advanced TOML for custom layouts.")
            note.setWordWrap(True)
            d.row("", note)
            def show_hybrid():
                for field in (slot, device, port):
                    d.form.setRowVisible(field, layout.currentIndex() == 2)
            layout.currentIndexChanged.connect(show_hybrid)
            show_hybrid()
            if not d.run():
                return
            position = (None, 2, int(slot.currentText()))[layout.currentIndex()]
            if position != current and yes(self, "Change the workstation layout? Review the affected resource addresses before saving."):
                self.edit.configure_workstation(position, cable_port=port.value(), cable_device=device.currentText())
                self.refresh()
        except (OSError, KeyError, TypeError, ValueError, RuntimeError) as exc:
            error(self, exc)

    def configure_station(self, address=None, printer=False):
        cfg = self.edit.config
        cards = cfg.get("twinax_controller", {})
        cable = address.count(".") == 2 if address else hw.console_section(cfg)[0] == "twinax_station"
        if not address and cards and not cable:
            mode, ok = QInputDialog.getItem(self, "Connection", "Station connection",
                                           ["Conventional", "Native cable"], 0, False)
            if not ok:
                return
            cable = mode == "Native cable"
        group = "twinax_station" if cable else "printer" if printer else "station"
        current = (printer_rows(cfg) if printer else cfg.get(group, {})).get(address, {}) if address else {}
        card = next(iter(cards), "2")
        d = Form(self, ("Edit " if address else "Add ") + ("printer" if printer else "workstation"))
        addr = d.row("Twinax address", QLineEdit(address or (f"{card}.0.1" if cable else "3.0" if printer else "1.0")))
        addr.setReadOnly(address is not None and not printer)
        choices = list(hw.CABLE_PRINTERS if cable else ("3812-1",)) if printer else list(hw.CABLE_DISPLAYS if cable else hw.CONSOLES)
        existing = current.get("device", choices[0])
        if existing not in choices:
            choices.append(existing)
        device = d.row("Device type", combo(choices, existing))
        device.setEditable(True)
        if cable and printer:
            endpoint = None
            d.row("", QLabel("Cable printer output is saved under printers/C.P.A."))
        elif printer:
            endpoint = d.row("Output path", QLineEdit(current.get("output", "printers/" + addr.text())))
            if not address:
                addr.textChanged.connect(lambda a: endpoint.setText("printers/" + a) if not endpoint.isModified() else None)
            else:
                hint = QLabel("Changing the twinax address preserves the existing output path and print history unless you also edit the output path.")
                hint.setWordWrap(True)
                d.row("", hint)
        else:
            used = {v.get("port") for g in ("station", "twinax_station", "work_station")
                    for v in cfg.get(g, {}).values() if isinstance(v, dict)}
            used.add(cfg.get("listen", {}).get("control_port"))
            default_port = current.get("port")
            if not isinstance(default_port, int):
                try:
                    default_port = self.suggest_station_port(used)
                except (OSError, ValueError, RuntimeError) as exc:
                    if getattr(self.edit, "remote", False):
                        error(self, exc)
                        return
                    default_port = next((p for p in range(2325, 65536) if p not in used), 2325)
            endpoint = d.row("TCP port", spin(1024, 65535, default_port))
            if cable:
                link = current.get("link", "")
                if link not in ("", "twinax"):
                    error(self, "Use Advanced TOML to edit this custom workstation link.")
                    return
                protocol = d.row("Connection protocol", combo(["Plain Telnet", "TWX1"], hw.station_protocol(group, link)))
                hint = QLabel("For TWX1, connect a compatible terminal emulator with its ROMs manually. "
                              "The emulator supplies the display model.")
                hint.setWordWrap(True)
                d.row("", hint)

                def update_protocol():
                    twx1 = protocol.currentText() == "TWX1"
                    d.form.setRowVisible(device, not twx1)
                    d.form.setRowVisible(hint, twx1)

                protocol.currentIndexChanged.connect(update_protocol)
                update_protocol()
            else:
                text_assist = d.row("Text Assist", QCheckBox("Enable for a compatible TN5250 client"))
                text_assist.setChecked(current.get("text_assist", False) is True)
                hint = QLabel(hw.TEXT_ASSIST_WARNING)
                hint.setWordWrap(True)
                d.row("", hint)
        if not d.run():
            return
        try:
            a = addr.text().strip()
            if not printer:
                a = twinax_address(a) if not address else address
                if (a.count(".") == 2) != cable or (cable and a.split(".")[0] not in cards):
                    raise ValueError("Choose a station on the selected controller")
            if not printer and not address and (a == "0.0" or any(a in cfg.get(g, {}) for g in
                         ("station", "printer", "twinax_station", "work_station"))):
                raise ValueError("Twinax address is occupied or reserved")
            twx1 = not printer and cable and protocol.currentText() == "TWX1"
            kind = device.currentText().strip()
            if not kind and not twx1:
                raise ValueError("Enter a device type")
            value = (None if cable else endpoint.text().strip()) if printer else endpoint.value()
            if printer and not cable and not value:
                raise ValueError("Enter a printer output path")
            if twx1 and current.get("device") in hw.CABLE_PRINTERS:
                raise ValueError("TWX1 requires a native display address")
            if not printer and value != current.get("port") and value in used:
                raise ValueError("Port is already configured in this VM")
            if printer:
                self.edit.configure_printer(a, kind, value, previous=address)
                self.refresh()
            else:
                section = group + "." + json.dumps(a)
                fields = [(section, "port", value)]
                if not twx1:
                    fields.append((section, "device", kind))
                if cable:
                    fields.append((section, "link", "twinax" if twx1 else None))
                elif text_assist.isChecked() != current.get("text_assist", False):
                    fields.append((section, "text_assist", True if text_assist.isChecked() else None))
                self.stage_fields(fields)
        except Exception as exc:
            error(self, exc)

    def add_station(self):
        self.configure_station()

    def edit_station(self):
        address = self.selected_device("Workstations")
        if address:
            self.configure_station(address)

    def remove_station(self):
        address = self.selected_device("Workstations")
        if address == hw.console_section(self.edit.config)[1]:
            error(self, "The system console is reserved. Use the controller layout dialog or Advanced TOML.")
        elif address:
            group = "twinax_station" if address.count(".") == 2 else "station"
            self.remove_guided(group + "." + json.dumps(address), "workstation " + address)

    def add_printer(self):
        self.configure_station(printer=True)

    def edit_printer(self):
        address = self.selected_device("Printers")
        if address:
            self.configure_station(address, printer=True)

    def remove_printer(self):
        address = self.selected_device("Printers")
        if address:
            group = "twinax_station" if address.count(".") == 2 else "printer"
            self.remove_guided(group + "." + json.dumps(address), "printer " + address)

    def add_field(self):
        choices = ["Advanced TOML field", "3812-1 printer", "Ethernet TAP", "Service processor trace"]
        kind, ok = QInputDialog.getItem(self, "Add hardware field / device", "Choose a field or device:", choices, 0, False)
        if not ok:
            return
        if kind == "3812-1 printer":
            self.add_printer()
            return
        if kind == "Ethernet TAP":
            self.configure_lan()
            return
        if kind == "Service processor trace":
            self.change("log", "sp_trace", True)
            return
        d = Form(self, "Add advanced TOML field")
        section = d.row("Section", QLineEdit())
        key = d.row("Key", QLineEdit())
        value = d.row("TOML literal", QLineEdit())
        if not d.run():
            return
        try:
            s = section.text().strip()
            from solstice_editor import section_path
            if section_path(s)[0] == "disk_unit":
                raise ValueError("Use Disk operations")
            if yes(self, "Stage advanced field? Hardware identity and network changes may affect IPL or expose services."):
                self.stage_fields([(s, key.text().strip(), tomllib.loads("v = " + value.text())["v"])])
        except Exception as exc:
            error(self, exc)

    def remove_device(self):
        i = self.fields.currentRow()
        if i < 0:
            return
        section = self.rows[i][0]
        if section not in ("lan", "tape", "tape_controller") and not section.startswith(("station.", "printer.")):
            error(self, "Select a removable device; use Disk operations for storage.")
            return
        if optional_confirm(self, "stage_remove_device", "Remove [" + section + "] from the staged configuration?"):
            try:
                self.edit.remove(section)
                self.refresh()
            except Exception as exc:
                error(self, exc)

    def s38_disks(self):
        try:
            if getattr(self.edit, "remote", False):
                raise ValueError("System/38 drive creation is available only on a local VM")
            if self.edit.has_changes():
                raise ValueError("Save or discard staged hardware changes before adding a System/38 drive")
            self.edit.guard()
            if self.edit.source.read_bytes() != self.edit.original:
                raise ValueError("Chassis changed externally; reopen editor")
            slots = s38_storage.available_ous(self.edit.vm)
            if not slots:
                raise ValueError("No free 3370 drive positions on strings 1 or 2")
            d = Form(self, "Add blank System/38 3370 drive")
            model = d.row("Drive model", combo(["Model 1 (A11/B11)", "Model 2 (A12/B12)"]))
            labels = [f"{ou:02X}/{ou + 1:02X} — string {1 if ou < 0xC8 else 2}" for ou in slots]
            position = d.row("Actuator pair", combo(labels))
            note = QLabel("Creates one empty actuator file immediately after confirmation. "
                          "Solstice opens and sizes both actuators at the next IPL. "
                          "The guest MCR and auxiliary storage initialization must be updated manually; "
                          "string 2 requires a suitable larger system configuration. Existing files are never changed.")
            note.setWordWrap(True)
            d.form.addRow(note)
            if not d.run():
                return
            selected_model = model.currentIndex() + 1
            ou = slots[position.currentIndex()]
            filename = s38_storage.drive_names(selected_model, ou)[0]
            if yes(self, f"Create empty storage/{filename} now? Guest MCR changes remain manual."):
                self.edit.guard()
                if self.edit.source.read_bytes() != self.edit.original:
                    raise ValueError("Chassis changed externally; reopen editor")
                s38_storage.add_blank_drive(self.edit.vm, selected_model, ou)
                self.refresh()
                QMessageBox.information(self, "3370 drive declared", f"Created storage/{filename}. Use SM1 MCR Update and initialize auxiliary storage as needed before a normal CPF IPL.")
        except (OSError, ValueError) as exc:
            error(self, exc)

    def disks(self):
        if core.is_system38(self.edit.config):
            self.s38_disks()
            return
        d = Form(self, "Disk operations")
        action = d.row("Operation", combo(["Create blank", "Attach private image", "Detach (keep file)", "Select load source"]))
        units = self.edit.config.get("disk_unit", {})
        unused = next((i for i in hw.disk_positions(self.edit.config.get("machine", {}).get("model")) if str(i) not in units), 1)
        n = d.row("Disk unit number", spin(1, 126, unused))
        catalog_error = ""
        try:
            catalog = self.edit.disk_catalog()
        except ValueError as exc:
            catalog = {}
            catalog_error = str(exc)
        unit = d.row("New disk type", combo(list(catalog)))
        capacity = QLabel()
        capacity.setObjectName("diskCapacity")
        capacity.setWordWrap(True)
        d.row("Capacity", capacity)
        row = QWidget()
        layout = QHBoxLayout(row)
        layout.setContentsMargins(0, 0, 0, 0)
        path = QLineEdit()
        path.setReadOnly(True)
        layout.addWidget(path, 1)
        browse = QPushButton("Browse…")
        layout.addWidget(browse)
        d.row("Image inside VM", row)
        hint = QLabel()
        hint.setWordWrap(True)
        d.row("", hint)
        attached = ""
        def update_path(*_):
            op = action.currentText()
            creating = op == "Create blank"
            attaching = op == "Attach private image"
            unit.setEnabled(creating or attaching)
            disk_type = unit.currentText() if creating or attaching else units.get(str(n.value()), {}).get("type", "")
            sectors = catalog.get(disk_type)
            capacity.setText(hw.capacity_label(sectors) + f"; {sectors:,} sectors"
                             if sectors is not None else "Capacity unavailable for this disk type")
            capacity.setToolTip("Nominal sector data capacity and raw 520-byte-sector image size, not allocated host space or guest free space.")
            browse.setVisible(attaching)
            path.setEnabled(creating or attaching)
            d.buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(True)
            if (creating or attaching) and catalog_error:
                unit.setEnabled(False)
                browse.setEnabled(False)
                capacity.setText(catalog_error)
                path.clear()
                hint.setText("Adding or attaching disks requires a recognized disk catalog.")
                d.buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(False)
                return
            browse.setEnabled(True)
            if creating:
                try:
                    if str(n.value()) in units:
                        raise ValueError("Choose an unused disk unit number")
                    path.setText(self.edit.suggest_blank_path(n.value()))
                    hint.setText("New sparse raw disk in this VM's storage directory. Created only when hardware changes are applied.")
                except (OSError, ValueError) as exc:
                    path.clear()
                    hint.setText(str(exc))
                    d.buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(False)
            elif attaching:
                path.setText(attached)
                hint.setText("Select a private disk image inside this VM directory. Geometry is checked before attachment.")
            else:
                path.setText(units.get(str(n.value()), {}).get("image", ""))
                hint.setText("Existing disk images are retained; this operation changes only the configuration.")
        def choose_image():
            nonlocal attached
            if getattr(self.edit, "remote", False):
                choices = self.edit.available_images()
                if not choices:
                    error(d, "No unattached private images found directly in remote VM storage")
                    return
                filename, ok = QInputDialog.getItem(d, "Remote disk images", "Existing image on the remote host:", choices, 0, False)
                if ok:
                    attached = filename
                    update_path()
                return
            filename, _ = QFileDialog.getOpenFileName(
                d, "Choose private disk image", str(self.edit.vm / "storage"),
                "Disk images (*.hda *.HDA *.qcow2 *.img *.bin);;All files (*)")
            if not filename:
                return
            try:
                relative = Path(filename).relative_to(self.edit.vm).as_posix()
                self.edit.private_path(relative)
                attached = relative
                update_path()
            except (OSError, ValueError) as exc:
                error(d, "Choose a private image inside this VM: " + str(exc))
        def operation_changed(*_):
            if action.currentText() in ("Detach (keep file)", "Select load source"):
                selected = self.selected_device("Disk units")
                if selected and selected.isdigit() and selected in units:
                    n.setValue(int(selected))
            else:
                n.setValue(unused)
            update_path()
        action.currentTextChanged.connect(operation_changed)
        n.valueChanged.connect(update_path)
        unit.currentTextChanged.connect(update_path)
        browse.clicked.connect(choose_image)
        update_path()
        if not d.run():
            return
        try:
            op = action.currentText()
            if op == "Detach (keep file)":
                if yes(self, "Detach this disk without deleting its image?\n\n"
                             "Ensure the disk has been safely removed from any guest ASP or other disk configuration. "
                             "Detaching an active guest disk may prevent IPL or cause data loss."):
                    self.edit.detach_disk(n.value())
            elif op == "Select load source":
                if yes(self, "Changing the load source may prevent IPL. Continue?"):
                    self.edit.load_source(n.value())
            else:
                self.edit.add_disk(n.value(), unit.currentText(), path.text(), blank=op == "Create blank")
            self.refresh()
        except Exception as exc:
            error(self, exc)

    def work(self, fn, callback):
        if self.worker is not None:
            return
        self.hardware_status.setText("Operation in progress…")
        self.buttons.setEnabled(False)
        self.tabs.setEnabled(False)
        if self.skip_native_validation is not None:
            self.skip_native_validation.setEnabled(False)
        self.worker = Worker(fn, self)
        self.callback = callback
        self.worker.finished.connect(self.worker_finished)
        self.worker.start()

    def worker_finished(self):
        self.worker.wait()
        result, failure = self.worker.result, self.worker.failure
        self.worker.deleteLater()
        self.worker = None
        self.buttons.setEnabled(True)
        self.tabs.setEnabled(True)
        if self.skip_native_validation is not None:
            self.skip_native_validation.setEnabled(True)
        if failure is not None:
            self.hardware_status.setText("Operation failed — staged changes retained. Review the error and try again.")
            error(self, failure)
        else:
            self.callback(result)

    def update_close_action(self):
        dirty = self.edit.has_changes()
        # Escape the ampersand so Qt displays it literally.
        self.save_close_button.setText("Save && Close" if dirty else "Close")
        self.save_close_button.setAccessibleName("Save & Close" if dirty else "Close")
        self.save_close_button.setToolTip("Back up and save staged changes, then close" if dirty
                                          else "Close without writing the configuration")

    def skip_native_requested(self):
        return self.skip_native_validation is not None and self.skip_native_validation.isChecked()

    def validate(self):
        if self.skip_native_requested():
            self.work(lambda: self.edit.validate(skip_native=True), self.host_validated)
        else:
            self.work(self.edit.validate, self.validated)

    def host_validated(self, _):
        self.hardware_status.setText("Host checks passed — native validation skipped. Save & Close to save.")
        QMessageBox.warning(self, "Host checks only", "Host safety checks passed. Native Solstice validation was skipped; configuration compatibility is unverified.")

    def validated(self, _):
        self.hardware_status.setText("Validation passed — Save & Close to save staged changes. Not an IPL test."
                                     if self.edit.has_changes() else "Validation passed — no changes to save.")
        QMessageBox.information(self, "Validation", "Selected Solstice build accepted the configuration. This is not an IPL test.")

    def apply(self):
        if self.worker is not None:
            return
        if not self.edit.has_changes():
            self.accept()
            return
        self.tabs.setCurrentWidget(self.diff)
        if self.skip_native_requested():
            if yes(self, "EXPERT: Back up and save without running the native Solstice validator? "
                         "Host safety checks still apply. The VM may not IPL."):
                self.work(lambda: self.edit.commit(skip_native=True), self.saved)
        elif yes(self, "Validate, back up and save these staged changes, then close?"):
            self.work(self.edit.commit, self.saved)

    def saved(self, backup):
        rejection = getattr(self.edit, "last_native_rejection", None)
        if rejection:
            QMessageBox.warning(self, "Saved with validation override",
                                rejection + "\n\nBackup: " + str(backup) +
                                "\nConfiguration was saved, not validated for IPL.")
        else:
            QMessageBox.information(self, "Saved", "Backup: " + str(backup))
        self.accept()

    def reject(self):
        if self.worker is not None:
            return
        if not self.edit.has_changes() or yes(self, "Discard all unsaved changes?"):
            super().reject()

    def closeEvent(self, event):
        event.ignore()
        self.reject()


class RemoteHardwareDialog(HardwareDialog):
    """Reuse local staging UI, but all validation/commit runs on the SSH host."""
    def __init__(self, parent, editor, rows):
        self.remote_rows = rows
        super().__init__(parent, editor.vm, None, editor.vm_root, editor=editor)
        self.setWindowTitle("Remote hardware — " + editor.profile.host + " / " + editor.row["name"])
        storage = editor.storage
        storage_info = storage["error"] or f"{storage['free'] / (1024**3):.2f} GiB available in remote storage"
        hint = QLabel("Remote disk operations are staged; existing images are never resized or deleted. "
                      "Existing TAP/service topology is preserved. " + storage_info + ". "
                      "Validation uses the remote service's Solstice build.")
        hint.setWordWrap(True)
        self.layout.insertWidget(1, hint)

    def refresh_guided(self):
        super().refresh_guided()
        self.category_actions["Disk units"]["Disk operations…"].setEnabled(True)
        self.category_actions["LAN adapter"]["Remove LAN adapter"].setEnabled(False)
        self.category_actions["LAN adapter"]["Configure LAN…"].setEnabled("lan" in self.edit.config)

    def suggest_station_port(self, used):
        reserved = set(used)
        for row in self.remote_rows:
            reserved.update(row.get("ports", []))
            reserved.update(row.get("busy_ports") or [])
        for port in range(self.edit.profile.port_start, self.edit.profile.port_end + 1):
            if port not in reserved:
                return port
        raise ValueError("No candidate in the remote profile's port range; expand the range in Remote Hosts")

    def configure_lan(self):
        current = self.edit.config.get("lan")
        if current is None:
            error(self, "Adding a remote LAN adapter requires separate service/network provisioning")
            return
        value, ok = QInputDialog.getText(self, "Remote LAN adapter", "Adapter type (existing TAP unchanged):",
                                         text=str(current.get("type", "")))
        if ok and value.strip():
            self.change("lan", "type", value.strip())

    def edit_row(self, section, key, value):
        if section == "lan" and key != "type":
            error(self, "Remote TAP and LAN topology are managed separately")
            return
        super().edit_row(section, key, value)

    def remove_lan(self):
        error(self, "Remote LAN removal requires separate service/network provisioning")

class SrcLogView(QPlainTextEdit):
    src_requested = Signal(str)

    @staticmethod
    def code_at(cursor):
        block = cursor.block()
        pos = cursor.position() - block.position()
        text = block.text()
        for start, end, code in src.log_codes(text):
            a = len(text[:start].encode("utf-16-le", "surrogatepass")) // 2
            b = len(text[:end].encode("utf-16-le", "surrogatepass")) // 2
            if a <= pos < b:
                return code
        return ""

    def mouseDoubleClickEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            code = self.code_at(self.cursorForPosition(event.position().toPoint()))
            if code:
                self.src_requested.emit(code)
                return
        super().mouseDoubleClickEvent(event)


class HardwareReferenceDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        import solstice_hardware_reference as reference
        self.reference = reference
        data = reference.load_reference()
        self.setWindowTitle("AS/400 Hardware Reference")
        self.resize(1080, 650)
        layout = QVBoxLayout(self)
        hint = QLabel("Historical hardware data — not a Solstice compatibility list. Values are contributor-supplied and not independently verified.")
        hint.setWordWrap(True)
        layout.addWidget(hint)
        self.tabs = QTabWidget()
        layout.addWidget(self.tabs, 1)
        self.tables = []
        for spec in data["tables"]:
            page = QWidget()
            stack = QVBoxLayout(page)
            search = QLineEdit()
            search.setPlaceholderText("Search any column…")
            stack.addWidget(search)
            table = QTableWidget(0, len(spec["headers"]))
            table.setHorizontalHeaderLabels(spec["headers"])
            table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
            table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
            table.setAlternatingRowColors(True)
            table.setWordWrap(True)
            table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
            table.horizontalHeader().setStretchLastSection(True)
            table.setColumnWidth(0, 250 if len(spec["headers"]) == 5 else 390)
            stack.addWidget(table, 1)
            count = QLabel()
            stack.addWidget(count)
            def refresh(query="", spec=spec, table=table, count=count):
                rows = reference.filter_rows(spec["rows"], query)
                header = table.horizontalHeader()
                column, order = header.sortIndicatorSection(), header.sortIndicatorOrder()
                table.setSortingEnabled(False)
                table.setRowCount(len(rows))
                for r, row in enumerate(rows):
                    for c, value in enumerate(row):
                        item = ReferenceTableItem(value, spec["headers"][c] in ("Year", "Base CPW"))
                        item.setToolTip(value)
                        table.setItem(r, c, item)
                table.setSortingEnabled(True)
                if 0 <= column < table.columnCount():
                    table.sortItems(column, order)
                table.resizeRowsToContents()
                count.setText(f"{len(rows)} of {len(spec['rows'])} entries")
            search.textChanged.connect(refresh)
            table.horizontalHeader().sectionResized.connect(lambda *_args, table=table: table.resizeRowsToContents())
            refresh()
            self.tables.append((search, table))
            self.tabs.addTab(page, spec["name"])
        notes = QWidget()
        notes_layout = QVBoxLayout(notes)
        note = QLabel("\n\n".join(data["notes"]) + "\n\n" + data["source"])
        note.setWordWrap(True)
        note.setTextFormat(Qt.TextFormat.PlainText)
        notes_layout.addWidget(note)
        for label, url in data["links"]:
            button = QPushButton("Open source: " + label)
            button.clicked.connect(lambda _=False, url=url: QDesktopServices.openUrl(QUrl(url)))
            notes_layout.addWidget(button)
        notes_layout.addStretch(1)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(notes)
        self.tabs.addTab(scroll, "Notes & sources")
        close = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        close.rejected.connect(self.reject)
        layout.addWidget(close)


class ReferenceTableItem(QTableWidgetItem):
    def __init__(self, value, numeric=False):
        super().__init__(value)
        self.numeric = numeric

    def __lt__(self, other):
        from solstice_hardware_reference import sort_key
        return sort_key(self.text(), self.numeric) < sort_key(other.text(), self.numeric)


class SrcLookupDialog(QDialog):
    def __init__(self, owner, code=""):
        super().__init__(owner)
        self.owner = owner
        self.worker = None
        self.setWindowTitle("System Reference Code (SRC) lookup")
        self.resize(790, 530)
        layout = QVBoxLayout(self)
        controls = QHBoxLayout()
        controls.addWidget(QLabel("SRC"))
        self.code = QLineEdit(code)
        self.code.setPlaceholderText("A6005001 or A600 5001")
        controls.addWidget(self.code, 1)
        lookup = QPushButton("Look up")
        lookup.clicked.connect(self.lookup)
        self.code.returnPressed.connect(self.lookup)
        controls.addWidget(lookup)
        layout.addLayout(controls)
        context = owner.src_context()
        scope = QHBoxLayout()
        scope.addWidget(QLabel("OS/400 release"))
        self.release = QLineEdit(context.release)
        self.release.setPlaceholderText("Unknown")
        scope.addWidget(self.release)
        scope.addWidget(QLabel("Model"))
        self.model = QLineEdit(context.model)
        self.model.setPlaceholderText("Unknown")
        scope.addWidget(self.model)
        scope.addWidget(QLabel("Machine type"))
        self.machine_type = QLineEdit(context.machine_type)
        self.machine_type.setPlaceholderText("Unknown")
        scope.addWidget(self.machine_type)
        scope.addWidget(QLabel("Platform"))
        self.platform = QLineEdit(context.platform)
        self.platform.setPlaceholderText("Unknown")
        scope.addWidget(self.platform)
        layout.addLayout(scope)
        scope_hint = QLabel("Defaults from current VM catalog and chassis; edit for historical logs or a different release. This does not change the VM.")
        scope_hint.setWordWrap(True)
        layout.addWidget(scope_hint)
        for field in (self.release, self.model, self.machine_type, self.platform):
            field.returnPressed.connect(self.lookup)
        self.status = QLabel()
        self.status.setWordWrap(True)
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(self.status)
        self.report = viewer()
        self.report.setLineWrapMode(QPlainTextEdit.LineWrapMode.WidgetWidth)
        layout.addWidget(self.report, 1)
        row = QHBoxLayout()
        self.load_button = QPushButton("Manage reference documents…")
        self.load_button.clicked.connect(self.choose_reference)
        row.addWidget(self.load_button)
        self.open_button = QPushButton("Open reference PDF")
        self.open_button.clicked.connect(self.open_reference)
        row.addWidget(self.open_button)
        row.addStretch(1)
        self.close_button = QPushButton("Close")
        self.close_button.clicked.connect(self.reject)
        row.addWidget(self.close_button)
        layout.addLayout(row)
        self.reference_status()
        self.lookup()
        self.index_next()

    def lookup(self):
        if not self.code.text().strip():
            self.report.setPlainText("Enter an SRC, or double-click an SRC in the log. "
                                     "Manage local reference documents to extend the built-in catalog.")
            return
        try:
            context = src.Context(*(field.text().strip() for field in
                                    (self.release, self.model, self.machine_type, self.platform)))
            self.report.setPlainText(src.format_lookup(self.code.text(), self.owner.src_library, context))
        except ValueError as exc:
            self.report.setPlainText(str(exc))

    def reference_status(self):
        library = self.owner.src_library
        self.status.setText(f"Bundled catalog: {src.GUIDE.count:,} entries | Local documents: {len(library.paths)} | Indexed: {len(library.indexes)} | Unavailable: {len(library.errors)}")
        self.open_button.setEnabled(any(Path(path).is_file() for path in library.paths))

    def save_library(self):
        if self.owner.src_prefs is not None:
            self.owner.src_prefs.setValue("src/reference_pdfs", self.owner.src_library.paths)
            self.owner.src_prefs.remove("src/reference_pdf")
            self.owner.src_prefs.sync()

    def choose_reference(self):
        if self.worker is not None:
            return
        dialog = ReferenceDocumentsDialog(self, self.owner.src_library)
        dialog.exec()
        self.save_library()
        self.reference_status()
        self.lookup()
        self.index_next()

    def index_next(self):
        if self.worker is not None:
            return
        library = self.owner.src_library
        for path in library.paths:
            if path not in library.indexes and path not in library.errors:
                self.pending_path = path
                self.reference_status()
                self.status.setText(self.status.text() + " | Indexing " + Path(path).name)
                self.load_button.setEnabled(False)
                self.close_button.setEnabled(False)
                self.worker = Worker(lambda path=path: src.load_document(path), self)
                self.worker.finished.connect(self.reference_loaded)
                self.worker.start()
                return
        self.reference_status()
        self.load_button.setEnabled(True)
        self.close_button.setEnabled(True)

    def reference_loaded(self):
        self.worker.wait()
        result, failure = self.worker.result, self.worker.failure
        self.worker.deleteLater()
        self.worker = None
        library = self.owner.src_library
        if failure:
            library.errors[self.pending_path] = str(failure)
        else:
            library.indexes[self.pending_path] = result
        self.lookup()
        self.index_next()

    def open_reference(self):
        library = self.owner.src_library
        paths = [path for path in library.paths if Path(path).is_file()]
        if not paths:
            self.reference_status()
            return
        try:
            matches = dict(library.page_matches(self.code.text()))
        except ValueError:
            matches = {}
        paths.sort(key=lambda path: (path not in matches, Path(path).name.casefold()))
        if len(paths) == 1:
            path = paths[0]
        else:
            labels = [f"{Path(path).name} — {path}" + (" (PDF pages " + ", ".join(map(str, matches[path])) + ")" if path in matches else "") for path in paths]
            selected, ok = QInputDialog.getItem(self, "Open reference PDF", "Choose document:", labels, 0, False)
            if not ok:
                return
            path = paths[labels.index(selected)]
        open_reference_document(self, path)

    def reject(self):
        if self.worker is None:
            super().reject()

    def closeEvent(self, event):
        if self.worker is not None:
            event.ignore()
        else:
            super().closeEvent(event)


def open_reference_document(parent, path):
    if not Path(path).is_file():
        QMessageBox.warning(parent, "Open reference PDF", "Document not found. Add its current location.")
    elif not QDesktopServices.openUrl(QUrl.fromLocalFile(path)):
        QMessageBox.warning(parent, "Open reference PDF", "Could not open the system PDF viewer.")


class ReferenceDocumentsDialog(QDialog):
    def __init__(self, parent, library):
        super().__init__(parent)
        self.library = library
        self.setWindowTitle("AS/400 Reference Documents")
        self.resize(850, 400)
        layout = QVBoxLayout(self)
        hint = QLabel("Add local IBM manuals and SRC almanacs. Files are never copied or deleted. Almanac tables supply structured results; other PDFs are searched for literal full-code mentions when text is available.")
        hint.setWordWrap(True)
        layout.addWidget(hint)
        self.table = QTableWidget(0, 3)
        self.table.setHorizontalHeaderLabels(["Document / publication", "Index status", "Local path"])
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.setColumnWidth(0, 270)
        self.table.setColumnWidth(1, 220)
        layout.addWidget(self.table, 1)
        row = QHBoxLayout()
        for label, callback in (("Add PDFs…", self.add), ("Open PDF", self.open), ("Remove from library", self.remove), ("Reindex", self.reindex)):
            button = QPushButton(label)
            button.clicked.connect(callback)
            row.addWidget(button)
        row.addStretch(1)
        close = QPushButton("Close")
        close.clicked.connect(self.accept)
        row.addWidget(close)
        layout.addLayout(row)
        self.refresh()

    def selected(self):
        row = self.table.currentRow()
        return self.library.paths[row] if 0 <= row < len(self.library.paths) else None

    def refresh(self):
        self.table.setRowCount(len(self.library.paths))
        for row, path in enumerate(self.library.paths):
            index = self.library.indexes.get(path)
            if not Path(path).is_file():
                status = "Missing file"
            elif path in self.library.errors:
                status = "Open only — indexing failed"
            elif index is None:
                status = "Pending indexing"
            elif not index.has_text:
                status = "Open only — no text"
            elif index.count:
                status = f"{index.count:,} almanac entries"
            else:
                status = "Literal code search"
            for column, text in enumerate((Path(path).stem, status, path)):
                item = QTableWidgetItem(text)
                item.setToolTip(self.library.errors.get(path, text) if column == 1 else text)
                self.table.setItem(row, column, item)

    def add(self):
        paths, _ = QFileDialog.getOpenFileNames(self, "Add local reference PDFs", str(Path.home()), "PDF documents (*.pdf *.PDF)")
        self.library.add(paths)
        self.refresh()

    def open(self):
        path = self.selected()
        if path:
            open_reference_document(self, path)

    def remove(self):
        path = self.selected()
        if path:
            self.library.remove(path)
            self.refresh()

    def reindex(self):
        path = self.selected()
        if path:
            self.library.indexes.pop(path, None)
            self.library.errors.pop(path, None)
            self.refresh()


class LiveLogs(QWidget):
    def __init__(self, parent=None, src_prefs=None):
        super().__init__(parent)
        self.src_prefs = src_prefs
        legacy = src_prefs.value("src/reference_pdf", "", type=str) if src_prefs is not None else ""
        saved = src_prefs.value("src/reference_pdfs", []) if src_prefs is not None else []
        self.src_library = src.ReferenceLibrary(src.document_paths(saved, legacy))
        self.vm = None
        self.signature = None
        self.all_files = []
        layout = QVBoxLayout(self)
        self.exit_status = QLabel()
        self.exit_status.setWordWrap(True)
        layout.addWidget(self.exit_status)
        self.status = QLabel("Select a VM")
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.files = QComboBox()
        layout.addWidget(self.files)
        self.path_label = QLabel()
        self.path_label.setWordWrap(True)
        self.path_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(self.path_label)
        row = QHBoxLayout()
        layout.addLayout(row)
        self.follow = checked("Live refresh", True)
        self.scroll = checked("Follow end", True)
        row.addWidget(self.follow)
        row.addWidget(self.scroll)
        refresh = QPushButton("Refresh")
        refresh.clicked.connect(lambda: self.tick(force=True))
        row.addWidget(refresh)
        copy_path = QPushButton("Copy path")
        copy_path.clicked.connect(self.copy_path)
        row.addWidget(copy_path)
        folder = QPushButton("Open folder")
        folder.clicked.connect(self.open_folder)
        row.addWidget(folder)
        row = QHBoxLayout()
        layout.addLayout(row)
        self.search = QLineEdit()
        self.search.setPlaceholderText("Find in displayed log")
        row.addWidget(self.search)
        find = QPushButton("Find next")
        find.clicked.connect(self.find_next)
        self.search.returnPressed.connect(self.find_next)
        row.addWidget(find)
        lookup = QPushButton("SRC lookup…")
        lookup.setToolTip("Double-click an underlined SRC, or enter any SRC here.")
        lookup.clicked.connect(self.lookup_selected)
        row.addWidget(lookup)
        self.view = SrcLogView()
        self.view.setReadOnly(True)
        self.view.setFont(appearance.fixed_font())
        self.view.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self.view.setToolTip("Double-click an underlined SRC to look up its meaning.")
        self.view.src_requested.connect(self.lookup_src)
        self.highlighter = appearance.LogHighlighter(self.view.document())
        layout.addWidget(self.view, 1)
        self.files.currentIndexChanged.connect(self.changed)
        self.timer = QTimer(self)
        self.timer.setInterval(1500)
        self.timer.timeout.connect(self.auto_tick)
        self.timer.start()

    def src_context(self):
        if self.vm is None:
            return src.Context()
        model = release = ""
        try:
            model = core.read_chassis(self.vm).get("machine", {}).get("model", "")
        except (OSError, ValueError, TypeError):
            pass
        try:
            release = (lineage.read(self.vm) or {}).get("target_os400_release") or ""
        except (OSError, ValueError, TypeError):
            pass
        # Model labels are the launcher hardware profiles, not a detected
        # historical physical serial or proof of what LIC was running.
        machine_type = {"B10": "9404", "200": "9404", "A02": "9402", "D02": "9402",
                        "F02": "9402", "F04": "9402", "150": "9401", "400": "9402", "810": "9406", "820": "9406"}.get(model, "")
        platform = "CISC" if model in hw.MODELS else "RISC" if hw.is_risc(model) else ""
        return src.Context(release, model, machine_type, platform)

    def lookup_selected(self):
        cursor = self.view.textCursor()
        selected = cursor.selectedText()
        try:
            code = src.normalize(selected) if selected else self.view.code_at(cursor)
        except ValueError:
            code = ""
        self.lookup_src(code)

    def lookup_src(self, code=""):
        dialog = SrcLookupDialog(self, code)
        dialog.exec()
        dialog.deleteLater()

    def auto_tick(self):
        if self.follow.isChecked() and self.isVisible():
            self.tick()

    def set_vm(self, vm, preferred=None):
        if vm != self.vm:
            self.vm = vm
            self.signature = None
            self.all_files = []
            self.files.clear()
            self.view.clear()
            self.path_label.clear()
            self.exit_status.clear()
        self.tick(force=True, preferred=preferred)

    def path(self):
        value = self.files.currentData()
        return Path(value) if value else None

    def copy_path(self):
        if self.path():
            QApplication.clipboard().setText(str(self.path()))

    def open_folder(self):
        if self.path():
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.path().parent)))

    def find_next(self):
        term = self.search.text()
        if term and not self.view.find(term):
            self.view.moveCursor(QTextCursor.MoveOperation.Start)
            self.view.find(term)

    def changed(self, *_):
        self.signature = None
        self.render(force=True)

    def tick(self, force=False, preferred=None):
        if self.vm is None:
            self.status.setText("Select a VM")
            return
        try:
            paths = logs.discover_logs(self.vm)
            current = Path(preferred).resolve() if preferred else self.path()
            if paths != self.all_files or preferred:
                self.all_files = paths
                self.files.blockSignals(True)
                self.files.clear()
                for p in paths:
                    self.files.addItem(logs.log_label(self.vm, p), str(p))
                if current not in paths:
                    current = next((p for p in paths if p.name.startswith("boot-") and p.parent.name == "launcher-logs"), paths[0] if paths else None)
                if current is not None:
                    self.files.setCurrentIndex(paths.index(current))
                self.files.blockSignals(False)
            self.render(force)
        except OSError as exc:
            self.status.setText(str(exc))

    def render(self, force=False):
        path = self.path()
        if path is None:
            self.path_label.clear()
            self.view.clear()
            self.status.setText("No logs found for this VM yet")
            return
        self.path_label.setText(str(path))
        try:
            stat = path.stat()
            signature = (path, stat.st_size, stat.st_mtime_ns)
            if not force and signature == self.signature:
                return
            self.signature = signature
            text, start, size = logs.read_tail(path)
            scrollbar = self.view.verticalScrollBar()
            old_scroll = scrollbar.value()
            cursor = self.view.textCursor()
            old_position = cursor.position()
            self.view.setPlainText(text)
            if self.scroll.isChecked():
                scrollbar.setValue(scrollbar.maximum())
            else:
                cursor = self.view.textCursor()
                cursor.setPosition(min(old_position, max(0, self.view.document().characterCount() - 1)))
                self.view.setTextCursor(cursor)
                scrollbar.setValue(min(old_scroll, scrollbar.maximum()))
            self.status.setText(f"{media.machine_state(self.vm).capitalize()} · {size:,} bytes · showing " +
                                (f"last {size-start:,} bytes" if start else "entire file"))
        except OSError as exc:
            self.signature = None
            self.status.setText(f"Cannot read log: {exc}")


class TapeContentsDialog(QDialog):
    """Inspect a cartridge offline, without accepting/closing the tape selector."""
    def __init__(self, parent, path):
        super().__init__(parent)
        self.setWindowTitle("Tape contents — " + Path(path).name)
        self.resize(940, 680)
        layout = QVBoxLayout(self)
        self.status = QLabel("Scanning IBM tape labels (read-only)…")
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.report = viewer()
        layout.addWidget(self.report, 1)
        self.close_button = QPushButton("Close")
        self.close_button.setEnabled(False)
        self.close_button.clicked.connect(self.reject)
        layout.addWidget(self.close_button)
        self.worker = Worker(lambda: tape_scan.format_report(tape_scan.scan_tape(path)), self)
        self.worker.finished.connect(self.scan_finished)
        self.worker.start()

    def scan_finished(self):
        # finished is emitted just before thread teardown; join before releasing it.
        self.worker.wait()
        if self.worker.failure:
            self.status.setText("Scan failed")
            self.report.setPlainText(self.worker.failure)
        else:
            self.status.setText("Scan complete — label evidence only; not a restore test")
            self.report.setPlainText(self.worker.result)
        self.worker.deleteLater()
        self.worker = None
        self.close_button.setEnabled(True)

    def reject(self):
        if self.worker is None:
            super().reject()

    def closeEvent(self, event):
        if self.worker is not None:
            event.ignore()
        else:
            super().closeEvent(event)


class TapeDialog(QDialog):
    """Separate live drive controls from the reusable tape-image library."""
    def __init__(self, parent, target, executable, root, tapes):
        super().__init__(parent)
        self.setWindowTitle("Tape media — " + target.path.name)
        self.resize(780, 530)
        self.action = ""
        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 18, 18, 18)
        layout.setSpacing(10)
        title = QLabel("Tape drive · " + target.path.name)
        title.setTextFormat(Qt.TextFormat.PlainText)
        title.setObjectName("sectionTitle")
        layout.addWidget(title)
        ready = target.state == "running" and bool(executable) and target.tape_device and not target.issue
        if target.state == "stopped":
            message = "VM is stopped. Start the VM to mount or eject live tapes. You can still browse or create tape images below."
        elif target.state != "running":
            message = "VM state cannot be verified. Live tape controls are unavailable."
        elif not executable:
            message = "Running emulator executable could not be verified. Live tape controls are unavailable."
        elif target.issue:
            message = "Tape status unavailable: " + target.issue
        elif not target.tape_device:
            message = "No tape drive is configured for this VM."
        elif target.mounted:
            message = f"Mounted: {target.mounted}\nVolume: {target.volume or 'Unknown'}"
        else:
            message = "Tape drive is empty. Select a cartridge below to mount it."
        status = QLabel(message)
        status.setTextFormat(Qt.TextFormat.PlainText)
        status.setWordWrap(True)
        status.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(status)
        drive = QHBoxLayout()
        self.eject = QPushButton("Eject mounted tape")
        self.eject.setEnabled(bool(ready and target.mounted))
        self.eject.clicked.connect(lambda: self.choose("Eject"))
        refresh = QPushButton("Refresh status")
        refresh.clicked.connect(lambda: self.choose("Inspect / refresh"))
        drive.addWidget(self.eject)
        drive.addWidget(refresh)
        drive.addStretch(1)
        layout.addLayout(drive)
        library = QLabel("Tape image library")
        library.setObjectName("sectionTitle")
        layout.addWidget(library)
        location = QLabel(str(root))
        location.setTextFormat(Qt.TextFormat.PlainText)
        location.setWordWrap(True)
        layout.addWidget(location)
        self.search = QLineEdit()
        self.search.setPlaceholderText("Search filename or volume…")
        layout.addWidget(self.search)
        self.cartridges = QListWidget()
        for t in tapes:
            item = QListWidgetItem(f"{t.path.name}  |  VOL {t.volume}  |  {t.size / 1048576:.1f} MiB")
            item.setData(Qt.ItemDataRole.UserRole, str(t.path))
            item.setToolTip(str(t.path))
            self.cartridges.addItem(item)
        layout.addWidget(self.cartridges, 1)
        self.selection = QLabel("Select a tape image." if tapes else "No tape images found.")
        self.selection.setTextFormat(Qt.TextFormat.PlainText)
        self.selection.setWordWrap(True)
        layout.addWidget(self.selection)
        buttons = QHBoxLayout()
        create = QPushButton("Create blank tape…")
        create.clicked.connect(lambda: self.choose("Create blank tape"))
        buttons.addWidget(create)
        self.mount = QPushButton("Mount selected tape")
        self.mount.setEnabled(False)
        self.mount.clicked.connect(lambda: self.choose("Mount"))
        buttons.addWidget(self.mount)
        self.contents = QPushButton("View tape contents…")
        self.contents.setEnabled(False)
        self.contents.clicked.connect(self.view_contents)
        buttons.addWidget(self.contents)
        buttons.addStretch(1)
        close = QPushButton("Close")
        close.clicked.connect(self.reject)
        close.setDefault(True)
        buttons.addWidget(close)
        layout.addLayout(buttons)
        self.can_mount = bool(ready and not target.mounted)
        self.cartridges.itemSelectionChanged.connect(self.update_selection)
        self.search.textChanged.connect(self.filter_tapes)

    def selected_path(self):
        items = self.cartridges.selectedItems()
        return items[0].data(Qt.ItemDataRole.UserRole) if items and not items[0].isHidden() else ""

    def update_selection(self):
        path = self.selected_path()
        self.selection.setText(path or "Select a tape image.")
        self.mount.setEnabled(bool(self.can_mount and path))
        self.contents.setEnabled(bool(path))

    def view_contents(self):
        path = self.selected_path()
        if path:
            TapeContentsDialog(self, path).exec()

    def filter_tapes(self, text):
        for i in range(self.cartridges.count()):
            item = self.cartridges.item(i)
            item.setHidden(text.casefold() not in item.text().casefold())
        self.update_selection()

    def choose(self, action):
        self.action = action
        self.accept()


class MediaPanel(QWidget):
    """One workspace for both drives, with an explicitly ordered set per VM/drive."""
    def __init__(self, owner):
        super().__init__()
        self.owner = owner
        self.vm = None
        self.cfg = {}
        self.status = None
        self.library_key = None
        self.pending = False
        self.root = Path(owner.settings["media_root"]).expanduser()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 8, 8, 8)
        header = QHBoxLayout()
        self.heading = QLabel("Removable media")
        self.heading.setObjectName("sectionTitle")
        header.addWidget(self.heading, 1)
        self.refresh_button = QPushButton("Refresh")
        self.refresh_button.clicked.connect(self.refresh_all)
        header.addWidget(self.refresh_button)
        self.popout = QPushButton("Larger window…")
        self.popout.clicked.connect(owner.popout_media)
        header.addWidget(self.popout)
        layout.addLayout(header)
        drives = QHBoxLayout()
        self.drive_buttons = {}
        self.drive_status = {}
        for kind in ("Tape", "Optical"):
            card = QFrame()
            card.setObjectName("summaryCard")
            box = QVBoxLayout(card)
            button = QPushButton("Tape drive" if kind == "Tape" else "Optical drive (CD-ROM)")
            button.setCheckable(True)
            button.clicked.connect(lambda _, k=kind: self.choose_drive(k))
            status = QLabel()
            status.setTextFormat(Qt.TextFormat.PlainText)
            status.setWordWrap(True)
            status.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            box.addWidget(button)
            box.addWidget(status)
            drives.addWidget(card, 1)
            self.drive_buttons[kind] = button
            self.drive_status[kind] = status
        layout.addLayout(drives)
        self.kind = "Tape"
        self.browser = ImageLibrary(self.root, self.kind)
        layout.addWidget(self.browser, 2)
        self.browser.images.itemSelectionChanged.connect(self.update_controls)
        self.browser.images.itemDoubleClicked.connect(lambda _: self.operate("load"))
        row = QHBoxLayout()
        self.mount = QPushButton("Mount selected")
        self.mount.clicked.connect(lambda: self.operate("load"))
        self.eject = QPushButton("Eject")
        self.eject.clicked.connect(lambda: self.operate("eject"))
        self.browse = QPushButton("Browse…")
        self.browse.clicked.connect(self.browse_image)
        self.blank = QPushButton("Create blank…")
        self.blank.clicked.connect(self.create_blank)
        self.contents = QPushButton("Contents…")
        self.contents.clicked.connect(self.view_contents)
        for button in (self.mount, self.eject, self.browse, self.blank, self.contents):
            row.addWidget(button)
        layout.addLayout(row)
        layout.addWidget(QLabel("Ordered media set — add images in installation order"))
        self.queue = QListWidget()
        self.queue.setMinimumHeight(65)
        layout.addWidget(self.queue, 1)
        self.queue.itemSelectionChanged.connect(self.update_controls)
        self.queue.itemDoubleClicked.connect(lambda _: self.operate("load", self.queue_path()))
        row = QHBoxLayout()
        self.add = QPushButton("Add selected")
        self.add.clicked.connect(self.add_volume)
        self.remove = QPushButton("Remove")
        self.remove.clicked.connect(self.remove_volume)
        self.up = QPushButton("↑")
        self.up.clicked.connect(lambda: self.move_volume(-1))
        self.down = QPushButton("↓")
        self.down.clicked.connect(lambda: self.move_volume(1))
        self.prev = QPushButton("Previous")
        self.prev.clicked.connect(lambda: self.advance(-1))
        self.next = QPushButton("Next")
        self.next.clicked.connect(lambda: self.advance(1))
        for button in (self.add, self.remove, self.up, self.down, self.prev, self.next):
            row.addWidget(button)
        layout.addLayout(row)
        self.notice = QLabel()
        self.notice.setTextFormat(Qt.TextFormat.PlainText)
        self.notice.setWordWrap(True)
        layout.addWidget(self.notice)
        self.update_controls()

    def stored(self, name):
        try:
            value = json.loads(self.owner.appearance_prefs.value("media/" + name, "[]"))
            return [v for v in value if isinstance(v, str)] if isinstance(value, list) else []
        except (TypeError, ValueError):
            return []

    def save(self, name, paths):
        self.owner.appearance_prefs.setValue("media/" + name, json.dumps(paths))
        self.owner.appearance_prefs.sync()

    def set_key(self):
        return "sets/" + str(self.vm) + "/" + self.kind

    def queue_paths(self):
        return [self.queue.item(i).data(Qt.ItemDataRole.UserRole) for i in range(self.queue.count())]

    def queue_path(self):
        item = self.queue.currentItem()
        return item.data(Qt.ItemDataRole.UserRole) if item else ""

    def fill_queue(self, paths, selected=""):
        self.queue.clear()
        for path in paths:
            item = QListWidgetItem(Path(path).name)
            item.setData(Qt.ItemDataRole.UserRole, path)
            item.setToolTip(path)
            self.queue.addItem(item)
            if path == selected:
                self.queue.setCurrentItem(item)
        self.update_controls()

    def update_set(self, paths, selected=""):
        if self.vm:
            self.save(self.set_key(), paths)
            self.fill_queue(paths, selected)

    def add_volume(self):
        path = self.browser.selected_path()
        paths = self.queue_paths()
        if path and path not in paths:
            self.update_set(paths + [path], path)

    def remove_volume(self):
        path = self.queue_path()
        if path:
            self.update_set([p for p in self.queue_paths() if p != path])

    def move_volume(self, direction):
        paths = self.queue_paths()
        index = self.queue.currentRow()
        other = index + direction
        if 0 <= index < len(paths) and 0 <= other < len(paths):
            selected = paths[index]
            paths[index], paths[other] = paths[other], paths[index]
            self.update_set(paths, selected)

    def configured(self, kind):
        return bool(self.cfg.get(kind.lower(), {}).get("type"))

    def set_vm(self, vm, cfg):
        changed = vm != self.vm or cfg.get("tape") != self.cfg.get("tape") or cfg.get("optical") != self.cfg.get("optical")
        self.vm, self.cfg = vm, cfg
        self.root = Path(self.owner.settings["media_root"]).expanduser()
        if changed:
            self.status = None
            self.owner.media_generation += 1
            self.notice.clear()
            self.library_key = None
        self.heading.setText("Removable media — " + vm.name if vm else "Removable media")
        if not self.configured(self.kind):
            self.kind = "Optical" if self.configured("Optical") else "Tape"
        if changed:
            self.fill_queue(self.stored(self.set_key()) if vm else [])
        self.show_status()
        if self.owner.media_visible():
            self.ensure_library()

    def choose_drive(self, kind):
        if not self.configured(kind):
            return
        self.kind = kind
        self.fill_queue(self.stored(self.set_key()) if self.vm else [])
        self.ensure_library()
        self.show_status()

    def ensure_library(self, force=False):
        key = (self.vm, str(self.root), self.kind)
        if force or self.library_key != key:
            self.library_key = key
            self.browser.reload(self.root, self.kind, self.stored("recent/" + self.kind))

    def refresh_all(self):
        self.ensure_library(True)
        self.owner.poll_media()

    def mounted(self, kind=None):
        kind = kind or self.kind
        if not self.status:
            return None
        if self.status.state == "stopped":
            defaults = self.owner.settings.get("boot", {}).get(str(self.vm.resolve()), {})
            return defaults.get("tape" if kind == "Tape" else "cdrom") or None
        if kind == "Tape":
            return str(self.status.tape.mounted) if self.status.tape and self.status.tape.mounted else None
        return self.status.optical.path if self.status.optical else None

    def ready(self):
        s = self.status
        if self.pending or not self.vm or not s or not self.configured(self.kind):
            return False
        if self.owner.shutdown_pending(self.vm):
            return False
        if core.is_template(self.vm):
            return False
        if s.state == "stopped":
            return True
        if s.state != "running" or not s.executable or not s.session:
            return False
        return bool(s.tape and not s.tape.issue and s.tape.tape_device) if self.kind == "Tape" else s.optical is not None

    def show_status(self):
        for kind, button in self.drive_buttons.items():
            available = self.configured(kind)
            button.setEnabled(available)
            button.setChecked(available and kind == self.kind)
            if not available:
                message = "Not configured"
            else:
                model = self.cfg[kind.lower()]["type"]
                if not self.status:
                    state = "Checking drive status…"
                elif self.status.state == "stopped":
                    path = self.mounted(kind)
                    state = f"At next IPL: {Path(path).name}" if path else "Empty — ready for next IPL"
                    self.drive_status[kind].setToolTip(path or "")
                elif self.status.state != "running":
                    state = "VM state unavailable"
                elif not self.status.executable or not self.status.session:
                    state = "Running executable or session not verified"
                elif kind == "Tape" and (not self.status.tape or self.status.tape.issue):
                    state = "Unavailable: " + (self.status.tape.issue if self.status.tape else "No status")
                elif kind == "Optical" and self.status.optical is None:
                    state = "Unavailable: " + self.status.optical_issue
                elif self.mounted(kind):
                    path = self.mounted(kind)
                    volume = self.status.tape.volume if kind == "Tape" else self.status.optical.volume
                    state = f"Mounted: {Path(path).name}\nVolume: {volume or 'Unknown'}"
                    self.drive_status[kind].setToolTip(path)
                else:
                    state = "Empty"
                message = model + "\n" + state
            self.drive_status[kind].setText(message)
        self.update_controls()

    def update_controls(self, *_):
        path = self.browser.selected_path()
        ready = self.ready()
        mounted = self.mounted()
        paths = self.queue_paths()
        row = self.queue.currentRow()
        available = bool(self.vm and self.configured(self.kind) and not self.pending)
        stopped = bool(self.status and self.status.state == "stopped")
        if stopped:
            self.mount.setText("Change for IPL" if mounted else "Mount for IPL")
            self.eject.setText("Clear IPL media")
        else:
            self.mount.setText(("Change tape" if self.kind == "Tape" else "Change disc") if mounted else "Mount selected")
            self.eject.setText("Eject")
        self.mount.setEnabled(bool(ready and path and path != mounted))
        self.eject.setEnabled(bool(ready and mounted))
        self.browse.setEnabled(available)
        self.blank.setVisible(self.kind == "Tape")
        self.blank.setEnabled(available)
        self.contents.setVisible(self.kind == "Tape")
        self.contents.setEnabled(bool(path and not self.pending))
        self.add.setEnabled(bool(available and path and path not in paths))
        self.remove.setEnabled(available and row >= 0)
        self.up.setEnabled(available and row > 0)
        self.down.setEnabled(available and 0 <= row < len(paths) - 1)
        self.prev.setEnabled(bool(ready and media.adjacent_volume(paths, mounted, -1)))
        self.next.setEnabled(bool(ready and media.adjacent_volume(paths, mounted, 1)))

    def browse_image(self):
        filters = ("Tape images (*.tap *.TAP)" if self.kind == "Tape" else
                   "Optical images (*.iso *.ISO *.iso.gz *.iso.bz2 *.udf *.UDF *.udf.gz *.udf.bz2)")
        path, _ = QFileDialog.getOpenFileName(self, "Select media image", str(self.root), filters)
        if not path:
            return
        path = str(Path(path).resolve())
        if self.kind == "Tape" and not Path(path).is_relative_to(self.root.resolve()):
            error(self, "Tape must be inside the configured shared media directory.")
            return
        if path not in dict(self.browser.entries):
            self.browser.entries.append((path, "Browsed image"))
        self.browser.folder.setCurrentText("All folders")
        self.browser.search.clear()
        self.browser.render()
        self.browser.select_path(path)
        self.update_controls()

    def view_contents(self):
        path = self.browser.selected_path()
        if path:
            TapeContentsDialog(self, path).exec()

    def create_blank(self):
        filename, ok = QInputDialog.getText(self, "Create blank tape", "New .tap filename",
                                            text="blank-" + time.strftime("%Y%m%d-%H%M%S") + ".tap")
        filename = filename.strip()
        if not ok:
            return
        if not media.NAME.fullmatch(filename):
            error(self, "Use a plain .tap filename.")
            return
        if not optional_confirm(self, "blank_tape", f"Create empty tape at:\n{self.root / filename}\nExisting files will not be replaced."):
            return
        try:
            result = media.create_blank(self.root, filename)
            self.ensure_library(True)
            self.browser.select_path(str(result.path))
            self.notice.setText("Created " + str(result.path))
        except Exception as exc:
            error(self, exc)

    def advance(self, direction):
        path = media.adjacent_volume(self.queue_paths(), self.mounted(), direction)
        if path:
            self.operate("load", path, exchange=True)

    def operate(self, op, path="", exchange=True):
        if not self.ready() or self.owner.worker:
            return
        vm, kind, expected = self.vm, self.kind, self.status
        mounted = self.mounted()
        path = path or self.browser.selected_path()
        if op == "load" and (not path or path == mounted or (kind == "Tape" and mounted and not exchange)):
            return
        if op == "eject" and not mounted:
            return
        if expected.state == "stopped":
            try:
                self.owner.settings = media.stage_startup_media(self.owner.path, vm, kind, op,
                                                               path if op == "load" else None)
                self.owner.media_generation += 1
                self.notice.setText(f"Selected for next IPL: {path}" if op == "load" else "Startup media cleared.")
                self.show_status()
            except Exception as exc:
                self.status = None
                self.show_status()
                error(self, exc)
                self.owner.poll_media()
            return
        prompt = (f"Mount {path} on {vm.name}?" if op == "load" else f"Eject {mounted} from {vm.name}?")
        if op == "load" and mounted:
            prompt += f"\n\nReplace {mounted}."
        if kind == "Tape" and op == "load":
            prompt += "\nGuest may write to the tape. If a volume exchange fails after eject, the drive may remain empty."
        if not yes(self, prompt + "\n\nConfirm guest media I/O has finished."):
            return
        self.pending = True
        self.status = None
        self.show_status()
        def perform():
            settings = core.load_settings(self.owner.path)
            core.require_mutable(vm)
            fresh = media.live_drives(settings, vm)
            if (fresh.state != "running" or not fresh.executable or
                    fresh.executable != expected.executable or fresh.session != expected.session):
                raise ValueError("Running session changed; refresh before changing media.")
            if kind == "Tape":
                if not fresh.tape or fresh.tape.issue or fresh.tape.mounted != expected.tape.mounted:
                    raise ValueError("Tape status changed; refresh before changing media.")
                if op == "load":
                    candidate = Path(path).resolve(strict=True)
                    root = Path(settings["media_root"]).expanduser().resolve()
                    if not candidate.is_file() or candidate.suffix.lower() != ".tap" or not candidate.is_relative_to(root):
                        raise ValueError("Select a .tap image inside the configured media directory")
                    all_vms = media.list_vms(settings)
                    executable_for = lambda p: media.running_executable(settings, p)
                    if fresh.tape.mounted:
                        media.check_tape_sharing(fresh.tape, candidate, all_vms, fresh.executable, executable_for)
                        media.eject_tape(fresh.tape, fresh.executable)
                        fresh = media.live_drives(settings, vm)
                    if (not fresh.tape or fresh.session != expected.session or
                            fresh.executable != expected.executable):
                        raise ValueError("Tape drive or session changed before mounting")
                    response = media.mount_tape(fresh.tape, candidate, all_vms, root, fresh.executable,
                                                executable_for=executable_for)
                else:
                    response = media.eject_tape(fresh.tape, fresh.executable)
            else:
                if fresh.optical is None or fresh.optical.line != expected.optical.line:
                    raise ValueError("Optical status changed; refresh before changing media.")
                response = media.run_optical(fresh.executable, vm, op, Path(path) if op == "load" else None)
            actual = media.live_drives(settings, vm)
            if (not expected.session or actual.session != expected.session or
                    actual.executable != expected.executable or actual.state != "running"):
                raise RuntimeError("Session changed before media operation could be confirmed.")
            if kind == "Optical":
                media.verify_optical_change(actual.optical, op, path)
            return response, actual
        def completed(result):
            response, fresh = result
            if op == "load":
                old = self.stored("recent/" + kind)
                self.save("recent/" + kind, [path] + [p for p in old if p != path][:19])
            if self.vm == vm:
                self.status = fresh
                self.notice.setText(response)
                self.ensure_library(True)
                self.show_status()
        self.owner.job("Change removable media", perform, completed)


INVENTORY_COLUMNS = (
    ("vm", "Virtual machine"), ("state", "State"), ("target_os", "Target OS"),
    ("model", "Model"), ("ram", "RAM MB"), ("console", "Console"),
    ("date_source", "Date / source"), ("last_ipl", "Last IPL"),
    ("host_cpu", "Host CPU %"),
)
LAST_IPL_COLUMN = 7
HOST_CPU_COLUMN = 8


class LastIPLItem(QTableWidgetItem):
    """Sort actual instants, not formatted text or missing-value labels."""
    def __init__(self, entry):
        super().__init__(entry[1].astimezone().strftime("%Y-%m-%d %H:%M:%S") if entry else "—")
        self.setData(Qt.ItemDataRole.UserRole, entry[0] if entry else float("-inf"))
        self.setToolTip("Last launcher-recorded IPL start, not confirmed guest completion"
                        if entry else "No launcher-recorded IPL start")

    def __lt__(self, other):
        return self.data(Qt.ItemDataRole.UserRole) < other.data(Qt.ItemDataRole.UserRole)


class CpuItem(QTableWidgetItem):
    def __init__(self, value=None, status="—"):
        super().__init__()
        self.update_value(value, status)

    def update_value(self, value, status="—"):
        self.setData(Qt.ItemDataRole.UserRole, value if value is not None else float("-inf"))
        self.setText(status if value is None else f"{value:.1f}%")
        self.setToolTip("Host process CPU: 100% = one logical core; not OS/400 CPU utilization")

    def __lt__(self, other):
        return self.data(Qt.ItemDataRole.UserRole) < other.data(Qt.ItemDataRole.UserRole)


class ActivityGraph(QWidget):
    """Time-based, palette-aware CPU history with gaps for unknown samples."""
    def __init__(self):
        super().__init__()
        self.points = []
        self.seconds = 300
        self.setMinimumHeight(180)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setToolTip("Host CPU history; 100% = one logical core. Scale expands for multicore use.")

    def set_history(self, history, seconds):
        self.points = list(history)
        self.seconds = seconds
        self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        palette = self.palette()
        painter.fillRect(self.rect(), palette.base())
        width, height = self.width(), self.height()
        left, right, top, bottom = 48, max(49, width - 8), 8, max(9, height - 22)
        values = [r.cpu for r in self.points if r.cpu is not None]
        scale = max(100, int((max(values, default=0) + 99.999) // 100) * 100)
        painter.setPen(palette.mid().color())
        for y in (top, bottom):
            painter.drawLine(left, y, right, y)
        painter.setPen(palette.text().color())
        painter.drawText(2, top + 10, f"{scale}%")
        painter.drawText(2, bottom, "0%")
        painter.drawText(left, height - 4, f"{self.seconds}s ago")
        painter.drawText(max(left, right - 30), height - 4, "Now")
        if not self.points:
            return
        end = self.points[-1].at
        previous = None
        painter.setPen(palette.highlight().color())
        for reading in self.points:
            if reading.cpu is None:
                previous = None
                continue
            x = left + (right - left) * max(0, 1 - (end - reading.at) / self.seconds)
            y = bottom - (bottom - top) * reading.cpu / scale
            point = (int(x), int(y))
            if previous:
                painter.drawLine(*previous, *point)
            painter.drawPoint(*point)
            previous = point


def scrollable_detail(widget):
    """Keep a large detail page usable without imposing its minimum on the main window."""
    scroll = QScrollArea()
    scroll.setWidgetResizable(True)
    scroll.setFrameShape(QFrame.Shape.NoFrame)
    scroll.setWidget(widget)
    return scroll


class CompactInventory(QTableWidget):
    """Reserve name space first; scroll rather than hiding the VM name."""
    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.fit_columns()

    def fit_columns(self):
        if self.columnCount() < 3 or any(not self.isColumnHidden(i)
                                         for i in range(3, self.columnCount())):
            return
        header = self.horizontalHeader()
        metrics = QFontMetricsF(self.font())
        minimum = max(180, int(metrics.horizontalAdvance("Virtual machine name")) + 24)
        state = max(100, int(metrics.horizontalAdvance("Stopped")) + 35)
        release = max(76, int(metrics.horizontalAdvance("Target OS")) + 20)
        name = max(minimum, self.viewport().width() - state - release)
        for index, width in enumerate((name, state, release)):
            header.setSectionResizeMode(index, QHeaderView.ResizeMode.Interactive)
            if self.columnWidth(index) != width:
                self.setColumnWidth(index, width)


class OverviewSummary(QWidget):
    """Readable VM facts; preserve the original report for on-demand inspection."""
    FIELDS = ("Target OS", "Machine model", "Main memory", "Processor feature",
              "Hardware model", "Environment", "Console", "Template",
              "IPL build", "Last IPL start", "Date / source")

    def __init__(self, manager, raw):
        super().__init__()
        self.manager = manager
        self.raw = raw
        raw.setParent(self)
        raw.hide()
        self.vm = None
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 8, 10, 8)
        heading = QLabel("Machine information")
        heading.setObjectName("sectionTitle")
        layout.addWidget(heading)
        self.notice = QLabel("Select a virtual machine.")
        self.notice.setTextFormat(Qt.TextFormat.PlainText)
        self.notice.setWordWrap(True)
        layout.addWidget(self.notice)
        form = QFormLayout()
        form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        self.values = {}
        for key in self.FIELDS:
            label = QLabel(key)
            label.setObjectName("summaryLabel")
            value = QLabel("—")
            value.setTextFormat(Qt.TextFormat.PlainText)
            value.setWordWrap(True)
            value.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            form.addRow(label, value)
            self.values[key] = value
        layout.addLayout(form)
        self.folder = QPushButton("Open VM folder")
        self.folder.clicked.connect(self.open_folder)
        self.configure = QPushButton("Configure hardware…")
        self.configure.clicked.connect(lambda: manager.trigger_toolbar_action("Hardware"))
        self.advanced = QPushButton("Advanced details and provenance…")
        self.advanced.clicked.connect(self.show_details)
        for button in (self.folder, self.configure, self.advanced):
            layout.addWidget(button)
        layout.addStretch()
        self.clear()

    def clear(self):
        self.vm = None
        self.notice.setText("Select a virtual machine.")
        for value in self.values.values():
            value.setText("—")
        for button in (self.folder, self.configure, self.advanced):
            button.setEnabled(False)

    def display(self, vm, facts):
        self.clear()
        self.vm = vm
        self.notice.setText("Target OS is catalog metadata, not a verified installed release.")
        for key, value in self.values.items():
            item = facts.get(key)
            value.setText(str(item) if item is not None and item != "" else "—")
        self.folder.setEnabled(True)
        self.configure.setEnabled(self.manager.actions["Hardware"].isEnabled())
        self.advanced.setEnabled(True)

    def failure(self, message):
        self.clear()
        self.notice.setText("Machine information unavailable: " + str(message))
        self.advanced.setEnabled(True)

    def open_folder(self):
        if not self.manager.worker and self.vm == self.manager.selected() and self.vm:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.vm)))

    def show_details(self):
        dialog = QDialog(self)
        dialog.setWindowTitle("Advanced VM details and provenance")
        layout = QVBoxLayout(dialog)
        report = viewer()
        report.setPlainText(self.raw.toPlainText())
        layout.addWidget(report)
        close = QPushButton("Close")
        close.clicked.connect(dialog.accept)
        layout.addWidget(close)
        dialog.resize(760, 500)
        dialog.exec()


class Manager(QMainWindow):
    def open_hardware_reference(self):
        try:
            HardwareReferenceDialog(self).exec()
        except (OSError, ValueError) as exc:
            error(self, exc)

    def __init__(self, path):
        super().__init__()
        # Retain the v2 preference keys so existing layouts are preserved.
        self.column_pref_key = "inventory/v2_hidden_columns"
        self.cpu_pref_key = "inventory/v2_host_cpu_initialized"
        self.window_pref_prefix = "window/v2/"
        self.path = path
        self.settings = core.load_settings(path)
        self.update_worker = None
        self.update_started = None
        self.update_log_path = None
        self.update_log_dialog = None
        self.update_failure = None
        self._create_after_build = False
        self.worker = None
        # Independent workers, keyed by canonical local VM directory. The
        # general management worker remains serialized for settings/media writes.
        self.shutdown_workers = {}
        self.shutdown_indicator = QLabel()
        self.shutdown_indicator.setTextFormat(Qt.TextFormat.PlainText)
        self.statusBar().addPermanentWidget(self.shutdown_indicator)
        self.shutdown_indicator.hide()
        self.preview_worker = None
        self.preview_vm = None
        self.preview_generation = 0
        self.preview_closing = False
        self.boot_processes = {}
        self.appearance_prefs = appearance.preferences(path)
        self.activity = activity.Monitor()
        self.activity_attempted = set()
        self.qa_workspace = None
        self.setWindowTitle("Solstice VM Manager")
        self.resize(1320, 820)
        outer = QWidget()
        self.setCentralWidget(outer)
        outer_layout = QVBoxLayout(outer)
        outer_layout.setContentsMargins(0, 0, 0, 0)
        outer_layout.setSpacing(0)
        self.busy_banner = QFrame()
        self.busy_banner.setObjectName("busyBanner")
        busy_layout = QVBoxLayout(self.busy_banner)
        busy_layout.setContentsMargins(16, 8, 16, 8)
        busy_layout.setSpacing(4)
        self.busy_title = QLabel()
        self.busy_title.setObjectName("busyTitle")
        self.busy_detail = QLabel()
        self.busy_detail.setTextFormat(Qt.TextFormat.PlainText)
        self.busy_detail.setWordWrap(True)
        self.busy_indicator = QProgressBar()
        self.busy_indicator.setRange(0, 0)
        self.busy_indicator.setTextVisible(False)
        self.busy_indicator.setFixedHeight(7)
        busy_layout.addWidget(self.busy_title)
        busy_layout.addWidget(self.busy_detail)
        busy_layout.addWidget(self.busy_indicator)
        outer_layout.addWidget(self.busy_banner)
        self.busy_banner.hide()
        container = QWidget()
        self.controls = container
        outer_layout.addWidget(container, 1)
        main = QVBoxLayout(container)
        main.setContentsMargins(16, 12, 16, 12)
        main.setSpacing(10)

        self.theme_name = appearance.selected_theme(self.appearance_prefs)
        self.search = QLineEdit()
        self.search.setPlaceholderText("Search VM name, model, target release…")
        self.filter = combo(["Active", "All", "Running", "Templates", "Archive"])
        self.builds = combo(["Default"])
        self.search.setPlaceholderText("Search machines…")
        self.search.setToolTip("Search name, model or target release")
        self.refresh_button = QPushButton("Refresh")
        self.columns_button = QPushButton("Columns")
        self.refresh_button.clicked.connect(self.refresh)
        self.search.textChanged.connect(self.render)
        self.filter.currentTextChanged.connect(self.render)
        self.update_status = QLabel("Solstice: ready")
        self.update_status.setTextFormat(Qt.TextFormat.PlainText)
        self.update_status.setWordWrap(True)
        font = self.update_status.font()
        font.setBold(True)
        self.update_status.setFont(font)
        self.update_button = QPushButton("Check for updates")
        self.update_button.clicked.connect(self.request_upstream_update)
        self.update_button.setEnabled(updater.supported())
        self.rollback_button = QPushButton("Rollback")
        self.rollback_button.clicked.connect(self.rollback_upstream)
        self.rollback_button.setEnabled(updater.supported())
        self.update_logs_button = QPushButton("View Live Build Log")
        self.update_logs_button.clicked.connect(self.open_update_logs)
        header = QHBoxLayout()
        self.view_menu = self.menuBar().addMenu("&View")
        self.help_menu = self.menuBar().addMenu("&Help")
        self.hardware_reference_action = self.help_menu.addAction("AS/400 Hardware Reference…")
        self.hardware_reference_action.triggered.connect(self.open_hardware_reference)
        self.build_panel_toggle = self.view_menu.addAction("Build information…")
        self.build_panel_toggle.triggered.connect(self.show_build_panel)
        self.appearance_menu = self.view_menu.addMenu("Appearance")
        self.theme_group = QActionGroup(self.appearance_menu)
        self.theme_group.setExclusive(True)
        self.theme_actions = {}
        for name in appearance.THEMES:
            action = self.appearance_menu.addAction(name)
            action.setCheckable(True)
            self.theme_group.addAction(action)
            action.setChecked(name == self.theme_name)
            self.theme_actions[name] = action
        self.update_status.setWordWrap(False)
        self.update_status.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        header.addWidget(self.update_status, 1)
        self.quick_build_log = QPushButton("View log")
        self.quick_build_log.clicked.connect(self.open_update_logs)
        self.quick_build_log.hide()
        self.build_panel = QDialog(self, Qt.WindowType.Tool)
        self.build_panel.setWindowTitle("Build information")
        panel_layout = QVBoxLayout(self.build_panel)
        panel_layout.setSpacing(10)
        options = QFormLayout()
        options.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        options.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        self.builds.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.builds.setMinimumContentsLength(16)
        options.addRow("Selected build", self.builds)
        self.build_identity = QLabel()
        self.build_identity.setTextFormat(Qt.TextFormat.PlainText)
        self.build_identity.setWordWrap(True)
        options.addRow("Source / revision", self.build_identity)
        self.default_identity = QLabel()
        self.default_identity.setTextFormat(Qt.TextFormat.PlainText)
        self.default_identity.setWordWrap(True)
        options.addRow("Global default", self.default_identity)
        panel_layout.addLayout(options)
        self.build_paths_toggle = QPushButton("Executable details…")
        self.build_paths_toggle.setCheckable(True)
        panel_layout.addWidget(self.build_paths_toggle)
        self.build_paths = QWidget()
        paths_layout = QVBoxLayout(self.build_paths)
        paths_layout.setContentsMargins(0, 0, 0, 0)
        self.build_path_report = viewer()
        self.build_path_report.setLineWrapMode(QPlainTextEdit.LineWrapMode.WidgetWidth)
        self.build_path_report.setFixedHeight(112)
        paths_layout.addWidget(self.build_path_report)
        self.build_path_actions = {}
        for label, is_default in (("Selected", False), ("Global default", True)):
            row = QHBoxLayout()
            copy = QPushButton("Copy " + label.lower() + " path")
            folder = QPushButton("Open folder")
            copy.clicked.connect(lambda _=False, default=is_default: self.copy_build_path(default))
            folder.clicked.connect(lambda _=False, default=is_default: self.open_build_folder(default))
            row.addWidget(copy)
            row.addWidget(folder)
            paths_layout.addLayout(row)
            self.build_path_actions[is_default] = (copy, folder)
        panel_layout.addWidget(self.build_paths)
        self.build_paths.hide()
        self.build_paths_toggle.toggled.connect(self.toggle_build_paths)
        # Use a vertical button stack rather than squeezing wide labels.
        for button in (self.update_button, self.rollback_button, self.update_logs_button):
            panel_layout.addWidget(button)
        close = QPushButton("Close")
        close.clicked.connect(self.build_panel.hide)
        panel_layout.addWidget(close)
        self.build_panel.hide()
        self.update_progress = QProgressBar()
        self.update_progress.setRange(0, 0)
        self.update_progress.setTextVisible(False)
        self.update_progress.setAccessibleName("Solstice update in progress")
        self.update_progress.hide()
        self.update_elapsed = QLabel()
        self.update_elapsed.hide()
        self.update_progress.setFixedSize(86, 6)
        header.addWidget(self.update_progress)
        header.addWidget(self.update_elapsed)
        header.addWidget(self.quick_build_log)
        main.addLayout(header)
        self.update_timer = QTimer(self)
        self.update_timer.setInterval(500)
        self.update_timer.timeout.connect(self.update_tick)
        self.builds.currentTextChanged.connect(self.update_build_label)
        self.split = QSplitter(Qt.Orientation.Horizontal)
        main.addWidget(self.split, 1)
        self.inventory = CompactInventory(0, len(INVENTORY_COLUMNS))
        self.inventory.setHorizontalHeaderLabels([label for _, label in INVENTORY_COLUMNS])
        self.setup_columns()
        self.inventory.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.inventory.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.inventory.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.inventory.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.inventory.horizontalHeader().setStretchLastSection(True)
        self.inventory.itemSelectionChanged.connect(self.details)
        self.inventory.cellDoubleClicked.connect(self.edit_inventory_cell)
        self.inventory.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.inventory.customContextMenuRequested.connect(self.inventory_context_menu)
        self.inventory.setSortingEnabled(True)
        self.inventory.setAlternatingRowColors(True)
        self.inventory.setShowGrid(False)
        self.inventory.verticalHeader().hide()
        self.inventory.verticalHeader().setDefaultSectionSize(32)
        sidebar = QWidget()
        sidebar_layout = QVBoxLayout(sidebar)
        sidebar_layout.setContentsMargins(0, 0, 4, 0)
        sidebar_layout.setSpacing(6)
        heading = QLabel("Machines")
        heading.setObjectName("sectionTitle")
        self.tasks_button = QPushButton("Common VM tasks…")
        self.tasks_button.setToolTip("Guided entry points for creation, import, IPL, cloning, media and troubleshooting")
        self.tasks_button.clicked.connect(self.choose_task)
        sidebar_layout.addWidget(self.tasks_button)
        sidebar_layout.addSpacing(4)
        sidebar_layout.addWidget(heading)
        sidebar_layout.addWidget(self.search)
        filters = QHBoxLayout()
        filters.addWidget(self.filter, 1)
        filters.addWidget(self.columns_button)
        filters.addWidget(self.refresh_button)
        self.refresh_button.setText("")
        self.refresh_button.setAccessibleName("Refresh inventory")
        self.refresh_button.setToolTip("Refresh inventory")
        sidebar_layout.addLayout(filters)
        sidebar_layout.addWidget(self.inventory, 1)
        self.compact_summary = QLabel()
        self.compact_summary.setWordWrap(True)
        sidebar_layout.addWidget(self.compact_summary)
        self.cpu_summary = QLabel()
        self.cpu_summary.setWordWrap(True)
        self.cpu_summary.hide()
        sidebar_layout.addWidget(self.cpu_summary)
        self.inventory.horizontalHeader().setStretchLastSection(False)
        self.inventory.fit_columns()
        self.split.addWidget(sidebar)
        details_panel = QWidget()
        details_layout = QVBoxLayout(details_panel)
        details_layout.setContentsMargins(4, 0, 0, 0)
        details_layout.setSpacing(6)
        self.detail_heading = QLabel("Select a virtual machine")
        self.detail_heading.setTextFormat(Qt.TextFormat.PlainText)
        self.detail_heading.setObjectName("sectionTitle")
        self.detail_heading.setWordWrap(True)
        self.detail_subtitle = QLabel()
        self.detail_subtitle.setTextFormat(Qt.TextFormat.PlainText)
        self.detail_subtitle.setObjectName("secondaryText")
        self.detail_subtitle.setWordWrap(True)
        details_layout.addWidget(self.detail_heading)
        details_layout.addWidget(self.detail_subtitle)
        self.preview_panel = QFrame()
        self.preview_panel.setObjectName("summaryCard")
        preview_layout = QVBoxLayout(self.preview_panel)
        preview_layout.setContentsMargins(8, 6, 8, 6)
        preview_header = QHBoxLayout()
        preview_header.addWidget(QLabel("Live console — read only"), 1)
        self.preview_enlarge = QPushButton("Enlarge")
        self.preview_enlarge.setEnabled(False)
        self.preview_enlarge.clicked.connect(self.enlarge_preview)
        preview_header.addWidget(self.preview_enlarge)
        self.preview_focus = QPushButton("Focus console")
        self.preview_focus.setToolTip("Raise the selected VM's existing terminal window, if identifiable")
        self.preview_focus.clicked.connect(self.focus_console)
        preview_header.addWidget(self.preview_focus)
        preview_layout.addLayout(preview_header)
        self.thumbnail = ConsoleThumbnail()
        preview_layout.addWidget(self.thumbnail, 1)
        self.preview_status = QLabel()
        self.preview_status.setTextFormat(Qt.TextFormat.PlainText)
        self.preview_status.setWordWrap(True)
        preview_layout.addWidget(self.preview_status)
        self.preview_panel.hide()
        self.preview_timer = QTimer(self)
        self.preview_timer.setInterval(self.preview_interval() * 1000)
        self.preview_timer.timeout.connect(self.poll_preview)
        self.preview_timer.start()
        self.tabs = QTabWidget()
        self.tabs.setDocumentMode(False)
        self.tabs.setUsesScrollButtons(True)
        details_layout.addWidget(self.tabs, 1)
        self.split.addWidget(details_panel)
        self.split.setStretchFactor(0, 0)
        self.split.setStretchFactor(1, 1)
        self.split.setSizes([300, 1000])
        self.pages = {}
        for name in ["Overview", "Hardware", "Storage", "Lineage", "Notes", "Sessions"]:
            self.pages[name] = viewer()
            if name == "Overview":
                self.overview_page = QSplitter(Qt.Orientation.Horizontal)
                self.overview_summary = OverviewSummary(self, self.pages[name])
                self.overview_page.addWidget(scrollable_detail(self.overview_summary))
                self.overview_page.addWidget(self.preview_panel)
                self.overview_page.setChildrenCollapsible(False)
                self.overview_page.setStretchFactor(0, 1)
                self.overview_page.setStretchFactor(1, 2)
                self.overview_page.setSizes([360, 640])
                self.tabs.addTab(self.overview_page, name)
            else:
                self.tabs.addTab(self.pages[name], name)
        self.native_panel = NativePanel(self.panel_executable, self.appearance_prefs, self)
        self.tabs.addTab(self.native_panel, "Control Panel")
        self.tabs.currentChanged.connect(self.sync_native_panel)
        self.tabs.currentChanged.connect(lambda _: self.sync_preview(self.selected()))
        self.activity_panel = QWidget()
        panel_layout = QVBoxLayout(self.activity_panel)
        panel_layout.addWidget(QLabel("Host process activity — 100% = one logical host CPU core"))
        self.activity_text = QLabel()
        self.activity_text.setTextFormat(Qt.TextFormat.PlainText)
        self.activity_text.setWordWrap(True)
        panel_layout.addWidget(self.activity_text)
        self.activity_graph = ActivityGraph()
        panel_layout.addWidget(self.activity_graph, 1)
        self.activity_hint = QLabel("Host measurements, not OS/400 CPU utilization. Storage rates exclude cached reads and may include logging.")
        self.activity_hint.setWordWrap(True)
        panel_layout.addWidget(self.activity_hint)
        self.activity_settings = QPushButton("Monitoring settings…")
        self.activity_settings.clicked.connect(self.configure)
        panel_layout.addWidget(self.activity_settings)
        self.activity_page = scrollable_detail(self.activity_panel)
        self.tabs.addTab(self.activity_page, "Performance")
        self.media_holder = QWidget()
        self.media_layout = QVBoxLayout(self.media_holder)
        self.media_layout.setContentsMargins(0, 0, 0, 0)
        self.media_panel = MediaPanel(self)
        self.media_layout.addWidget(self.media_panel)
        self.media_window = None
        self.media_worker = None
        self.media_generation = 0
        self.media_closing = False
        self.media_page = scrollable_detail(self.media_holder)
        self.tabs.addTab(self.media_page, "Media")
        self.tabs.currentChanged.connect(self.media_tab_changed)
        self.media_timer = QTimer(self)
        self.media_timer.setInterval(5000)
        self.media_timer.timeout.connect(self.poll_media)
        self.media_timer.start()
        self.detail_highlighters = {
            name: appearance.DetailHighlighter(page.document())
            for name, page in self.pages.items() if name != "Notes"
        }
        self.live_logs = LiveLogs(self, self.appearance_prefs)
        self.logs_page = scrollable_detail(self.live_logs)
        self.tabs.addTab(self.logs_page, "Live Logs")
        self.printer_output = PrinterOutput(self)
        self.printer_page = scrollable_detail(self.printer_output)
        self.tabs.addTab(self.printer_page, "Printer Output")
        self.setup_workspace_navigation(details_layout)
        self.monitor = QTimer(self)
        self.monitor.setInterval(1000)
        self.monitor.timeout.connect(self.poll_boots)
        self.monitor.start()
        self.activity_timer = QTimer(self)
        self.activity_timer.timeout.connect(self.poll_activity)
        self.toolbar = QToolBar("VM actions")
        self.toolbar.setObjectName("mainActionToolbar")
        self.toolbar.setMovable(False)
        self.toolbar.setIconSize(QSize(18, 18))
        self.toolbar.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextUnderIcon)
        self.addToolBar(self.toolbar)
        self.actions = {}
        for label, handler in [("New", self.create), ("Import VM", self.import_vm), ("IPL", self.boot), ("Repeat last IPL", self.repeat_ipl), ("Resume snapshot", self.resume_snapshot), ("Console", self.console), ("Shutdown", self.shutdown_guest), ("B10 Panel", self.b10_panel), ("Force Stop", self.force_stop),
                               ("Hardware", self.hardware), ("LAN cable…", self.lan_cable), ("Clone", self.clone), ("Publish to Host", self.publish_vm), ("Rename VM", self.rename_vm), ("Template", self.template),
                               ("Archive / Restore", self.archive), ("Delete VM", self.delete_vm), ("Tape", self.removable_media), ("Target OS", self.target_os), ("Notes", self.notes),
                               ("Log", self.log), ("Health", self.health), ("Host Network", self.host_network), ("Remote Hosts", self.manage_remote_hosts), ("Remote VMs", self.manage_remote_vms), ("Builds", self.manage_builds), ("QA Packs", self.show_qa_packs), ("Settings", self.configure)]:
            action = QAction("Media" if label == "Tape" else label, self)
            action.setToolTip({"Tape": "Mount, eject or inspect tape and optical media", "Force Stop": "Emergency only: forcibly terminate a hung VM (risk of data loss)",
                               "Shutdown": "Inspect the signed-on console and request OS/400 power-down",
                               "Delete VM": "Permanently delete a stopped, unprotected VM and its files"}.get(label, label))
            action.triggered.connect(handler)
            groups = {
                "New": "launch", "Import VM": "launch", "IPL": "launch", "Console": "launch", "Shutdown": "launch",
                "Clone": "media", "Publish to Host": "host", "Template": "template", "Archive / Restore": "media",
                "Tape": "media", "Optical": "media", "Log": "diagnostic", "Health": "diagnostic",
                "Builds": "host", "QA Packs": "host", "Settings": "host", "Host Network": "host", "Remote Hosts": "host", "Remote VMs": "host",
                "Force Stop": "danger", "Delete VM": "danger",
            }
            action.setProperty("solsticeActionGroup", groups.get(label, "general"))
            self.actions[label] = action
        self.toolbar_groups = {}
        self.toolbar_buttons = {}
        self.build_action_toolbar()
        self.rows = []
        self.latest_ipls = {}
        self.apply_appearance()
        self.theme_group.triggered.connect(lambda action: self.change_appearance(action.text()))
        QApplication.styleHints().colorSchemeChanged.connect(self.system_appearance_changed)
        geometry = self.appearance_prefs.value(self.window_pref_prefix + "geometry")
        splitter = self.appearance_prefs.value(self.window_pref_prefix + "splitter")
        if isinstance(geometry, QByteArray):
            self.restoreGeometry(geometry)
        if isinstance(splitter, QByteArray):
            self.split.restoreState(splitter)
        # Migrate the prototype's initially oversized sidebar once, then
        # respect subsequent user resizing.
        if not self.appearance_prefs.value("window/v2/name_priority_initialized", False, type=bool):
            self.reset_sidebar_on_show = True
        else:
            self.reset_sidebar_on_show = False
        overview_splitter = self.appearance_prefs.value(self.window_pref_prefix + "overview_splitter")
        if isinstance(overview_splitter, QByteArray):
            self.overview_page.restoreState(overview_splitter)
        self.refresh()
        self.configure_activity_timer()

    def showEvent(self, event):
        super().showEvent(event)
        # Restored geometry may have been saved on a larger display.
        QTimer.singleShot(0, self.fit_to_screen)
        if self.reset_sidebar_on_show:
            self.reset_sidebar_on_show = False
            QTimer.singleShot(0, self.fit_compact_sidebar)

    def fit_compact_sidebar(self):
        width = self.split.width()
        desired = max(365, min(430, width // 3))
        self.split.setSizes([desired, max(1, width - desired)])
        self.appearance_prefs.setValue("window/v2/name_priority_initialized", True)

    def fit_to_screen(self, available=None):
        """Clamp the normal window to its current screen, including decorations."""
        if not self.isVisible() or self.isMaximized() or self.isFullScreen():
            return
        screen = self.screen()
        if available is None:
            if screen is None:
                return
            available = screen.availableGeometry()
        frame = self.frameGeometry()
        extra_w = max(0, frame.width() - self.width())
        extra_h = max(0, frame.height() - self.height())
        width = min(self.width(), max(1, available.width() - extra_w))
        height = min(self.height(), max(1, available.height() - extra_h))
        if (width, height) != (self.width(), self.height()):
            self.resize(width, height)
        frame = self.frameGeometry()
        x = max(available.left(), min(frame.left(), available.right() - frame.width() + 1))
        y = max(available.top(), min(frame.top(), available.bottom() - frame.height() + 1))
        if (x, y) != (frame.left(), frame.top()):
            self.move(x, y)

    def request_upstream_update(self):
        if updater.active_executable(self.path) is None:
            self.start_setup_build()
        else:
            self.update_upstream(force=True)

    def check_build_prerequisites(self):
        return BuildPrerequisiteDialog(self, self.path).exec() == QDialog.DialogCode.Accepted

    def start_setup_build(self):
        """Check prerequisites before a user-requested first managed build."""
        if not updater.supported():
            return
        if self.update_worker is None:
            if not self.check_build_prerequisites():
                self._create_after_build = False
                self.set_update_status("Build deferred — check prerequisites and try again")
                return
            settings = core.load_settings(self.path)
            if not core.is_executable(settings["solstice"]) and not settings["follow_upstream"]:
                settings["follow_upstream"] = True
                core.save_settings(self.path, settings)
            self.update_upstream(force=True)
        self.open_update_logs()

    def update_upstream(self, force=False):
        if self.update_worker is not None or not updater.supported():
            return
        settings = core.load_settings(self.path)
        if not force and not (settings["auto_update"] and settings["follow_upstream"]):
            self.set_update_status("Automatic updates disabled or custom default selected")
            return
        if not force and not core.is_executable(settings["solstice"]):
            self.set_update_status("Emulator not configured — choose Create or Check for updates to build it")
            return
        self.update_started = time.monotonic()
        self.update_log_path = None
        self.update_failure = None
        if self.update_log_dialog is not None:
            self.update_log_dialog.set_log(None)
            self.update_log_dialog.output.clear()
        self.update_progress.show()
        self.update_elapsed.show()
        self.quick_build_log.show()
        self.set_update_status("Checking upstream…")
        self.update_button.setEnabled(False)
        self.rollback_button.setEnabled(False)
        self.update_worker = UpstreamWorker(self.path, self, force)
        self.update_worker.progress.connect(self.set_update_status)
        self.update_worker.log_opened.connect(self.set_update_log)
        self.update_worker.finished.connect(self.upstream_finished)
        self.update_timer.start()
        self.update_tick()
        self.update_worker.start()

    def set_update_status(self, message):
        self.update_status.setText("Solstice: " + message)
        self.update_status.setToolTip(message)
        if self.update_log_dialog is not None:
            self.update_log_dialog.status.setText(self.update_status.text() + " · " + self.update_elapsed.text())

    def set_update_log(self, filename):
        self.update_log_path = Path(filename)
        if self.update_log_dialog is not None:
            self.update_log_dialog.set_log(self.update_log_path)

    def update_tick(self):
        if self.update_started is not None:
            seconds = max(0, int(time.monotonic() - self.update_started))
            hours, remainder = divmod(seconds, 3600)
            minutes, seconds = divmod(remainder, 60)
            self.update_elapsed.setText(f"Elapsed {hours:02d}:{minutes:02d}:{seconds:02d}")
        if self.update_log_dialog is not None and self.update_log_dialog.isVisible():
            self.update_log_dialog.status.setText(self.update_status.text() + " · " + self.update_elapsed.text())
            self.update_log_dialog.refresh_log()

    def upstream_finished(self):
        worker = self.update_worker
        self.update_tick()
        self.update_timer.stop()
        self.update_started = None
        self.update_worker = None
        self.update_progress.hide()
        self.update_elapsed.hide()
        self.update_button.setEnabled(True)
        self.rollback_button.setEnabled(True)
        self.update_failure = worker.failure
        self.quick_build_log.setVisible(bool(worker.failure))
        if worker.failure:
            self.set_update_status("Update failed — see build log. Existing build unchanged.")
            self.update_status.setToolTip(worker.failure)
        else:
            self.set_update_status(worker.result)
        if self.update_log_dialog is not None:
            self.update_log_dialog.refresh_log()
            if worker.failure and self.update_log_path is None:
                self.update_log_dialog.output.setPlainText(worker.failure)
        worker.deleteLater()
        self.refresh()
        if self._create_after_build:
            self._create_after_build = False
            if self.update_failure:
                self.statusBar().showMessage("Solstice build failed. Review the build log, then try Create again.")
            else:
                self.resume_creation_after_build()

    def resume_creation_after_build(self):
        # Do not interrupt another management operation or silently change a
        # selected custom build while the managed compiler was running.
        if (self.worker is None and QApplication.activeModalWidget() is None
                and self.build()[0] == "Default" and core.is_executable(self.build()[1])):
            self.create()
        else:
            self.statusBar().showMessage("Solstice build finished. Select an available build and choose Create again.")

    def rollback_upstream(self):
        try:
            self.update_elapsed.hide()
            self.update_elapsed.clear()
            self.set_update_status(updater.rollback(self.path))
            self.refresh()
        except (OSError, RuntimeError) as exc:
            error(self, exc)

    def open_update_logs(self):
        if self.update_log_dialog is None:
            self.update_log_dialog = UpdateLogDialog(self)
        if self.update_worker is None and self.update_log_path is None and not self.update_failure:
            self.update_log_path = updater.latest_log(self.path)
        self.update_log_dialog.set_log(self.update_log_path)
        if self.update_failure and self.update_log_path is None:
            self.update_log_dialog.output.setPlainText(self.update_failure)
        self.update_log_dialog.status.setText(self.update_status.text() + (
            " · " + self.update_elapsed.text() if self.update_elapsed.text() else ""))
        self.update_log_dialog.show()
        self.update_log_dialog.raise_()
        self.update_log_dialog.activateWindow()

    def open_update_log_folder(self):
        directory = updater.root_for(self.path) / "logs"
        if directory.is_dir():
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(directory)))

    def show_build_panel(self):
        if self.worker:
            return
        if self.build_panel.isVisible():
            self.build_panel.hide()
            return
        area = self.screen().availableGeometry()
        self.build_panel.setMaximumWidth(min(460, area.width()))
        self.build_panel.adjustSize()
        self.build_panel.resize(min(420, area.width()), self.build_panel.sizeHint().height())
        anchor = self.mapToGlobal(self.rect().topRight())
        self.build_panel.move(max(area.left(), min(anchor.x() - self.build_panel.width(),
                                                    area.right() - self.build_panel.width() + 1)),
                              max(area.top(), min(anchor.y(), area.bottom() - self.build_panel.height() + 1)))
        self.build_panel.show()
        self.build_panel.raise_()
        self.build_panel.activateWindow()

    def toggle_build_paths(self, checked):
        self.build_paths.setVisible(checked)
        width = self.build_panel.width()
        self.build_panel.adjustSize()
        self.build_panel.resize(width, self.build_panel.sizeHint().height())
        if self.build_panel.isVisible():
            area = self.screen().availableGeometry()
            self.build_panel.move(max(area.left(), min(self.build_panel.x(), area.right() - self.build_panel.width() + 1)),
                                  max(area.top(), min(self.build_panel.y(), area.bottom() - self.build_panel.height() + 1)))

    def build_executable(self, default=False):
        return core.build_path(self.settings, "Default") if default else self.build()[1]

    def copy_build_path(self, default=False):
        path = self.build_executable(default)
        if path:
            QApplication.clipboard().setText(str(path))

    def open_build_folder(self, default=False):
        path = self.build_executable(default)
        if path:
            folder = Path(shutil.which(str(path)) or path).expanduser().absolute().parent
            if folder.is_dir():
                QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder)))

    def compact_build_identity(self, name, executable):
        if not executable:
            return "Not configured"
        # Managed directory revision is not proof of embedded binary provenance.
        try:
            relative = Path(executable).expanduser().resolve().relative_to(
                (updater.root_for(self.path) / "revisions").resolve())
            revision = relative.parts[0]
            if updater.REVISION.fullmatch(revision):
                return "Managed upstream · " + revision[:8] + (
                    "" if core.is_executable(executable) else " (unavailable)")
        except (OSError, ValueError, RuntimeError, IndexError):
            pass
        return ("Configured default" if name in ("Default", "Global default") else name) + (
            "" if core.is_executable(executable) else " (unavailable)")

    def setup_workspace_navigation(self, details_layout):
        self.workspace_groups = (
            ("Overview", (("Overview", self.overview_page),)),
            ("Control Panel", (("Control Panel", self.native_panel),)),
            ("Hardware", (("Hardware", self.pages["Hardware"]),)),
            ("Media", (("Media", self.media_page),)),
            ("Storage", (("Storage", self.pages["Storage"]),)),
            ("Printer Output", (("Printer Output", self.printer_page),)),
            ("Diagnostics", (("Live Logs", self.logs_page), ("Performance", self.activity_page))),
            ("History", (("Sessions", self.pages["Sessions"]), ("Lineage", self.pages["Lineage"]),
                         ("Notes", self.pages["Notes"]))),
        )
        self.workspace_bar = QTabBar()
        self.workspace_bar.setUsesScrollButtons(True)
        self.workspace_bar.setExpanding(False)
        self.workspace_bar.setAccessibleName("VM workspace")
        self.workspace_view = QComboBox()
        self.workspace_view.setAccessibleName("Workspace view")
        for title, _ in self.workspace_groups:
            self.workspace_bar.addTab(title)
        index = details_layout.indexOf(self.tabs)
        details_layout.insertWidget(index, self.workspace_bar)
        details_layout.insertWidget(index + 1, self.workspace_view)
        self.tabs.tabBar().hide()
        self.workspace_bar.currentChanged.connect(self.select_workspace)
        self.workspace_view.currentIndexChanged.connect(self.select_workspace_view)
        self.tabs.currentChanged.connect(self.sync_workspace_navigation)
        self.sync_workspace_navigation()

    def select_workspace(self, index):
        if 0 <= index < len(self.workspace_groups):
            self.tabs.setCurrentWidget(self.workspace_groups[index][1][0][1])

    def select_workspace_view(self, index):
        group = self.workspace_bar.currentIndex()
        if 0 <= group < len(self.workspace_groups):
            pages = self.workspace_groups[group][1]
            if 0 <= index < len(pages):
                self.tabs.setCurrentWidget(pages[index][1])

    def sync_workspace_navigation(self, *_):
        current = self.tabs.currentWidget()
        for group, (_, pages) in enumerate(self.workspace_groups):
            for index, (_, page) in enumerate(pages):
                if page is current:
                    self.workspace_bar.blockSignals(True)
                    self.workspace_bar.setCurrentIndex(group)
                    self.workspace_bar.blockSignals(False)
                    self.workspace_view.blockSignals(True)
                    self.workspace_view.clear()
                    self.workspace_view.addItems([label for label, _ in pages])
                    self.workspace_view.setCurrentIndex(index)
                    self.workspace_view.blockSignals(False)
                    self.workspace_view.setVisible(len(pages) > 1)
                    return

    def setup_columns(self):
        """Persist stable column IDs independently of shared VM settings."""
        self.columns_menu = QMenu(self)
        self.columns_button.setMenu(self.columns_menu)
        self.column_actions = {}
        default_hidden = "model,ram,console,date_source,last_ipl,host_cpu"
        raw = self.appearance_prefs.value(self.column_pref_key, default_hidden)
        hidden = set(raw.split(",")) if isinstance(raw, str) else set()
        if not self.appearance_prefs.contains(self.cpu_pref_key):
            hidden.add("host_cpu")
        for index, (key, label) in enumerate(INVENTORY_COLUMNS):
            action = QAction(label, self.columns_menu)
            self.columns_menu.addAction(action)
            action.setData(index)
            action.setCheckable(True)
            action.setChecked(index == 0 or key not in hidden)
            action.setEnabled(index != 0)
            self.inventory.setColumnHidden(index, not action.isChecked())
            action.toggled.connect(self.column_toggled)
            self.column_actions[key] = action
        self.columns_menu.addSeparator()
        self.show_all_columns = QAction("Show all columns", self.columns_menu)
        self.show_all_columns.triggered.connect(self.reset_columns)
        self.columns_menu.addAction(self.show_all_columns)
        compact = self.columns_menu.addAction("Compact columns")
        compact.triggered.connect(self.compact_columns)

    def compact_columns(self):
        for key, action in self.column_actions.items():
            action.setChecked(key in {"vm", "state", "target_os"})

    def column_toggled(self, visible):
        self.set_column_visible(self.sender().data(), visible)

    def set_column_visible(self, index, visible):
        if index == 0:
            return
        header = self.inventory.horizontalHeader()
        if not visible and header.sortIndicatorSection() == index:
            self.inventory.sortItems(0, Qt.SortOrder.AscendingOrder)
        self.inventory.setColumnHidden(index, not visible)
        self.inventory.fit_columns()
        hidden = [key for i, (key, _) in enumerate(INVENTORY_COLUMNS)
                  if i != 0 and self.inventory.isColumnHidden(i)]
        self.appearance_prefs.setValue(self.column_pref_key, ",".join(hidden))
        self.appearance_prefs.setValue(self.cpu_pref_key, True)
        self.appearance_prefs.sync()

    def reset_columns(self):
        for action in self.column_actions.values():
            action.setChecked(True)

    def build_action_toolbar(self):
        """Keep one QAction per operation; menus and toolbar share its state."""
        specs = (
            ("Create", "New", "launch", None, ("New", "Import VM")),
            ("IPL", "IPL", "launch", "IPL", ("IPL", "Repeat last IPL", "Resume snapshot")),
            ("Console", "Console", "launch", None, ()),
            ("Power", "Shutdown", "danger", None, ("Shutdown", "B10 Panel", None, "Force Stop")),
            ("VM", "Hardware", "general", None,
             ("Hardware", "LAN cable…", "Clone", "Rename VM", "Template", "Archive / Restore",
              "Target OS", "Notes", None, "Delete VM")),
            ("Media", "Tape", "media", None, ()),
            ("Diagnostics", "Health", "diagnostic", None, ("Log", "Health")),
            ("Remote", "Remote VMs", "host", "Remote VMs", ("Remote VMs", "Publish to Host", "Remote Hosts")),
            ("Tools", "Builds", "host", None, ("Host Network", "Builds", "QA Packs")),
            ("Settings", "Settings", "host", None, ()),
        )
        for label, glyph, role, primary, items in specs:
            if not items:
                action = self.actions[glyph]
                self.toolbar.addAction(action)
                button = self.toolbar.widgetForAction(action)
                button.setProperty("solsticeActionGroup", role)
                button.setProperty("solsticeToolbarPart", "face")
                button.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
                self.toolbar_buttons[label] = (button, None, None)
                continue
            menu = QMenu(self.toolbar)
            self.style_action_menu(menu)
            for name in items:
                if name is None:
                    menu.addSeparator()
                else:
                    menu.addAction(self.actions[name])
            action = QAction(label, self)
            action.setToolTip(label + (" — click for " + primary + "; arrow for more" if primary else " actions"))
            # Explicit chevron button: the native split-button subcontrol was
            # too narrow and reduced the visible space for the main glyph.
            # Both controls share the original menu and group enable state.
            container = QWidget(self.toolbar)
            layout = QHBoxLayout(container)
            layout.setContentsMargins(0, 0, 0, 0)
            layout.setSpacing(0)
            button = QToolButton(container)
            button.setDefaultAction(action)
            button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextUnderIcon)
            button.setProperty("solsticeActionGroup", role)
            button.setProperty("solsticeToolbarPart", "joinedFace")
            button.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
            arrow = QToolButton(container)
            arrow.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonIconOnly)
            arrow.setProperty("solsticeToolbarPart", "arrow")
            arrow.setAccessibleName(label + " menu")
            arrow.setToolTip("Open " + label + " menu")
            arrow.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
            arrow.setMenu(menu)
            arrow.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
            if primary:
                action.triggered.connect(lambda _checked=False, key=primary: self.trigger_toolbar_action(key))
            else:
                button.setMenu(menu)
                button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
            layout.addWidget(button)
            layout.addWidget(arrow)
            self.toolbar.addWidget(container)
            self.toolbar_buttons[label] = (button, arrow, container)
            self.toolbar_groups[label] = (action, glyph, menu, primary)
            action.changed.connect(lambda a=action, b=arrow: b.setEnabled(a.isEnabled()))
            for name in items:
                if name:
                    self.actions[name].changed.connect(self.update_toolbar_groups)
        self.size_toolbar_buttons()
        self.update_toolbar_groups()

    def size_toolbar_buttons(self):
        """Equal group footprints, scaled for the current UI font."""
        metrics = QFontMetricsF(self.font())
        face_width = max(64, int(max(metrics.horizontalAdvance(label)
                                    for label in self.toolbar_buttons)) + 14)
        height = max(44, int(metrics.height()) + 24)
        arrow_width = 18
        for button, arrow, container in self.toolbar_buttons.values():
            button.setIconSize(QSize(18, 18))
            button.setFixedSize(face_width if arrow else face_width + arrow_width, height)
            if arrow:
                arrow.setIconSize(QSize(16, 16))
                arrow.setFixedSize(arrow_width, height)
                container.setFixedSize(face_width + arrow_width, height)

    @staticmethod
    def style_action_menu(menu):
        """Enlarge action menus relative to the active application font."""
        menu.setProperty("solsticeActionMenu", True)
        font = QApplication.font()
        if font.pointSizeF() > 0:
            font.setPointSizeF(font.pointSizeF() + 5)
        elif font.pixelSize() > 0:
            font.setPixelSize(font.pixelSize() + round(5 * menu.logicalDpiY() / 72))
        menu.setFont(font)

    def task_entries(self):
        """Intent labels for existing reviewed actions, not automated guest installs."""
        return (
            ("Create a blank machine", "Choose a model, memory, disks and console.", "New"),
            ("Import an existing VM", "Inspect and import an offline VM directory.", "Import VM"),
            ("Start or install on a machine", "Review IPL type, build and installation media.", "IPL"),
            ("Experiment on a copy", "Clone a stopped VM and preserve its original.", "Clone"),
            ("Mount or inspect media", "Manage tapes and optical installation media.", "Tape"),
            ("Troubleshoot a machine", "Run configuration and host health checks.", "Health"),
            ("Publish to another host", "Review an offline transfer to a configured host.", "Publish to Host"),
        )

    def choose_task(self):
        if self.worker:
            return
        dialog = QDialog(self)
        dialog.setWindowTitle("What would you like to do?")
        layout = QVBoxLayout()
        vm = self.selected()
        context = QLabel("Selected machine: " + (vm.name if vm else "None"))
        context.setTextFormat(Qt.TextFormat.PlainText)
        context.setWordWrap(True)
        layout.addWidget(context)
        selected = []
        for label, description, key in self.task_entries():
            button = QPushButton(label)
            button.setEnabled(self.actions[key].isEnabled())
            button.setToolTip(description if button.isEnabled() else
                              description + " This action is unavailable for the current selection or host.")
            layout.addWidget(button)
            note = QLabel(description)
            note.setWordWrap(True)
            layout.addWidget(note)
            def choose(_checked=False, action_key=key):
                selected.append(action_key)
                dialog.accept()
            button.clicked.connect(choose)
        cancel = QPushButton("Cancel")
        cancel.clicked.connect(dialog.reject)
        layout.addWidget(cancel)
        scroll = QScrollArea()
        # Keep task choices reachable on a laptop or a high-DPI display.
        content = QWidget()
        content.setLayout(layout)
        scroll.setWidget(content)
        scroll.setWidgetResizable(True)
        outer = QVBoxLayout(dialog)
        outer.addWidget(scroll)
        dialog.resize(500, 550)
        if dialog.exec() == QDialog.DialogCode.Accepted and selected:
            self.trigger_toolbar_action(selected[0])

    def trigger_toolbar_action(self, key):
        if not self.worker and self.actions[key].isEnabled():
            self.actions[key].trigger()

    def update_toolbar_groups(self):
        for action, glyph, menu, primary in self.toolbar_groups.values():
            action.setEnabled(any(a.isEnabled() for a in menu.actions() if not a.isSeparator()))

    def vm_context_actions(self):
        """Same QAction objects as the toolbar, including the safety checks."""
        return ("IPL", "Repeat last IPL", "Resume snapshot", "Console", None, "Shutdown", "B10 Panel", "Force Stop",
                None, "Hardware", "Tape", "Clone", "Rename VM", "Template",
                "Archive / Restore", "Target OS", "Notes", "Publish to Host",
                None, "Log", "Health", None, "Delete VM")

    def inventory_context_menu(self, position):
        if self.worker:
            return
        index = self.inventory.indexAt(position)
        if not index.isValid():
            return
        self.inventory.selectRow(index.row())
        menu = QMenu(self.inventory)
        self.style_action_menu(menu)
        try:
            for name in self.vm_context_actions():
                if name is None:
                    menu.addSeparator()
                else:
                    menu.addAction(self.actions[name])
            menu.exec(self.inventory.viewport().mapToGlobal(position))
        finally:
            menu.deleteLater()

    def apply_appearance(self):
        app = QApplication.instance()
        # Capture the desktop palette before applying our own.
        appearance.resolve_theme("System", app)
        self.theme = appearance.Theme(appearance.resolve_theme(self.theme_name, app))
        self.theme.apply(app)
        if self.qa_workspace is not None:
            self.qa_workspace.set_theme(self.theme)
        for name, action in self.actions.items():
            glyph = {"B10 Panel": "Hardware", "Resume snapshot": "IPL", "LAN cable…": "Host Network"}.get(name, name)
            action.setIcon(self.theme.icon(glyph, self.theme.action_color(glyph)))
        for action, glyph, menu, primary in self.toolbar_groups.values():
            action.setIcon(self.theme.icon(glyph, self.theme.action_color(glyph)))
            self.style_action_menu(menu)
        for button, arrow, container in self.toolbar_buttons.values():
            if arrow:
                arrow.setIcon(self.theme.icon("Toolbar dropdown", self.theme.text))
        self.size_toolbar_buttons()
        self.refresh_button.setIcon(self.theme.icon("Refresh"))
        self.live_logs.highlighter.set_theme(self.theme)
        for highlighter in self.detail_highlighters.values():
            highlighter.set_theme(self.theme)
        self.update_summary()
        # Recolor existing cells without resetting selection, tabs or filters.
        for row in range(self.inventory.rowCount()):
            item = self.inventory.item(row, 1)
            if item:
                state = item.text().split(" / ")[0].lower()
                for column in range(self.inventory.columnCount()):
                    cell = self.inventory.item(row, column)
                    if cell:
                        self.style_inventory_cell(cell, column, state)

    def style_inventory_cell(self, item, column, state):
        if column == 0:
            is_template = bool(item.data(int(Qt.ItemDataRole.UserRole) + 1))
            font = item.font()
            font.setItalic(is_template)
            item.setFont(font)
            if is_template:
                item.setIcon(self.theme.icon("Template", self.theme.action_color("Template")))
            else:
                item.setIcon(QIcon())
        if column == 1:
            item.setIcon(self.theme.state_icon(state))
        color = self.theme.inventory_color(column, state)
        item.setForeground(QBrush(QColor(color)) if color else QBrush())

    def change_appearance(self, name):
        if name not in self.theme_actions:
            return
        self.theme_name = name
        self.theme_actions[name].setChecked(True)
        self.apply_appearance()
        self.appearance_prefs.setValue("appearance/theme", name)
        self.appearance_prefs.sync()
        if self.appearance_prefs.status() != self.appearance_prefs.Status.NoError:
            self.statusBar().showMessage("Could not save appearance preference")

    def system_appearance_changed(self, *_):
        if self.theme_name == "System":
            self.apply_appearance()

    def update_summary(self):
        counts = {"Active VMs": sum(not r[3] for r in self.rows),
                  "Running": sum(r[1] == "running" for r in self.rows),
                  "Templates": sum(bool(r[2]) for r in self.rows),
                  "Archived": sum(bool(r[3]) for r in self.rows)}
        self.compact_summary.setText(
            f"{counts['Active VMs']} active · {counts['Running']} running\n"
            f"{counts['Templates']} templates · {counts['Archived']} archived")

    def root(self):
        return Path(self.settings["vm_root"]).expanduser().resolve()

    def selected(self):
        selected = self.inventory.selectedItems()
        if not selected:
            return None
        item = self.inventory.item(self.inventory.currentRow(), 0)
        return Path(item.data(Qt.ItemDataRole.UserRole)) if item else None

    def build(self):
        name = self.builds.currentText() or "Default"
        return name, core.build_path(self.settings, name)

    def update_build_label(self, *_):
        name, executable = self.build()
        default = self.settings.get("solstice") or "Not configured"
        self.build_identity.setText(self.compact_build_identity(name, executable))
        self.default_identity.setText("Same as selected" if executable and executable == default else
                                      self.compact_build_identity("Default", self.build_executable(True)))
        # Directory revision identifies a managed location, not compiled provenance.
        self.build_identity.setToolTip("Managed revision comes from the build directory, not embedded binary metadata.")
        report = (f"Selected / global default:\n{executable}" if executable and executable == default
                  else f"Selected:\n{executable or 'Not configured'}\n\nGlobal default:\n{default}")
        self.build_path_report.setPlainText(report)
        for is_default, (copy, folder) in self.build_path_actions.items():
            path = self.build_executable(is_default)
            copy.setEnabled(bool(path))
            folder.setEnabled(bool(path and Path(shutil.which(str(path)) or path).expanduser().absolute().parent.is_dir()))
        self.build_panel_toggle.setToolTip(self.build_identity.text())
        self.builds.setToolTip("Default follows managed upstream main when enabled; choose a named build for an override.")

    def refresh(self, *_):
        if self.worker:
            return
        try:
            self.settings = core.load_settings(self.path)
            if self.qa_workspace is not None and self.qa_workspace.isVisible() and not self.qa_workspace.closing:
                self.qa_workspace.reload_builds()
            self.latest_ipls = logs.latest_ipl_sessions(self.settings)
            current = self.builds.currentText()
            self.builds.clear()
            self.builds.addItems(["Default", *sorted(self.settings.get("builds", {}))])
            if self.builds.findText(current) >= 0:
                self.builds.setCurrentText(current)
            self.update_build_label()
            active, archived = core.partition_vms(self.root(), self.settings)
            self.rows = []
            for vm in active + archived:
                try:
                    cfg = core.read_chassis(vm)
                    meta = lineage.read(vm) or {}
                    machine = cfg.get("machine", {})
                    self.rows.append((vm, media.machine_state(vm), core.is_template(vm), vm in archived,
                                      meta.get("target_os400_release") or "Unknown", machine.get("model", "?"),
                                      machine.get("main_store", "?"), core.console_port(cfg), lineage.menu_date(vm)))
                except (OSError, ValueError, KeyError) as exc:
                    self.rows.append((vm, "unknown", core.is_template(vm), vm in archived, "Unknown", "?", "?", None, str(exc)))
            self.update_summary()
            self.render()
            self.statusBar().showMessage(f"{len(active)} active · {len(archived)} archived · {self.root()}")
        except Exception as exc:
            error(self, exc)

    def render(self, *_):
        previous = self.selected()
        query = self.search.text().lower()
        mode = self.filter.currentText()
        rows = []
        for vm, state, template, archived, rel, model, ram, port, date in self.rows:
            if mode == "Active" and archived or mode == "Archive" and not archived:
                continue
            if (mode == "Running" and state != "running" and not self.shutdown_pending(vm)
                    or mode == "Templates" and not template):
                continue
            if query and query not in f"{vm.name} {model} {rel}".lower():
                continue
            rows.append((vm, state, template, archived, rel, model, ram, port, date))
        self.inventory.blockSignals(True)
        self.inventory.setSortingEnabled(False)
        self.inventory.setRowCount(len(rows))
        for i, (vm, state, template, archived, rel, model, ram, port, date) in enumerate(rows):
            display_state = "Shutting down" if self.shutdown_pending(vm) else state.capitalize()
            status = display_state + (" / Archived" if archived else "")
            values = [vm.name, status, rel, model, ram, port or "—", date]
            for j, v in enumerate(values):
                item = QTableWidgetItem()
                item.setData(Qt.ItemDataRole.DisplayRole, v)
                item.setToolTip(str(v))
                if j == 0:
                    item.setData(Qt.ItemDataRole.UserRole, str(vm))
                    item.setData(int(Qt.ItemDataRole.UserRole) + 1, bool(template))
                    if template:
                        item.setToolTip(f"{vm.name} — Protected template")
                if j == 1 and self.shutdown_pending(vm):
                    item.setToolTip(self.shutdown_workers[vm.resolve()].shutdown_message)
                self.style_inventory_cell(item, j, display_state.lower() if j == 1 else state)
                self.inventory.setItem(i, j, item)
            last_ipl_item = LastIPLItem(self.latest_ipls.get(str(vm.resolve())))
            self.style_inventory_cell(last_ipl_item, LAST_IPL_COLUMN, state)
            self.inventory.setItem(i, LAST_IPL_COLUMN, last_ipl_item)
            cpu_item = CpuItem(*self.activity_cell_value(vm, state == "running" and not archived))
            self.style_inventory_cell(cpu_item, HOST_CPU_COLUMN, state)
            self.inventory.setItem(i, HOST_CPU_COLUMN, cpu_item)
        self.inventory.setSortingEnabled(True)
        for i in range(self.inventory.rowCount()):
            if self.inventory.item(i, 0).data(Qt.ItemDataRole.UserRole) == str(previous):
                self.inventory.selectRow(i)
                break
        else:
            if rows:
                self.inventory.selectRow(0)
        self.inventory.blockSignals(False)
        self.inventory.fit_columns()
        self.details()

    def panel_executable(self, vm):
        running = media.running_executable(self.settings, vm, panel=True)
        associated = core.remembered_vm_build(self.settings, vm)
        return running or (associated or self.build())[1]

    def sync_native_panel(self, *_):
        vm = self.selected()
        self.native_panel.set_context(
            vm, self.tabs.currentWidget() is self.native_panel, self.shutdown_pending(vm),
            auto_attach=core.control_panel_settings(self.settings)["auto_attach"],
        )

    def details(self, *_):
        vm = self.selected()
        pending = self.shutdown_pending(vm)
        self.sync_native_panel()
        self.sync_preview(vm)
        self.update_activity_detail(vm)
        for page in self.pages.values():
            page.clear()
        self.overview_summary.clear()
        self.live_logs.set_vm(vm)
        self.printer_output.set_target(vm)
        self.actions["Shutdown"].setEnabled(bool(vm and not core.is_template(vm) and
                                                    any(r[0] == vm and r[1] == "running" for r in self.rows)))
        cfg = {}
        try:
            cfg = core.read_chassis(vm) if vm else {}
            conventional = hw.console_protocol(cfg) == "TN5250"
            panel = bool(vm and not pending and not core.is_template(vm)
                         and media.machine_state(vm) == "running" and not hw.supports_resume(cfg, vm))
            if not conventional:
                self.actions["Shutdown"].setEnabled(False)
        except (OSError, ValueError):
            panel = False
        self.actions["B10 Panel"].setEnabled(panel)
        if not media.emergency_stop_supported():
            self.actions["Force Stop"].setToolTip(media.emergency_stop_unavailable())
        self.actions["Force Stop"].setEnabled(bool(vm and media.emergency_stop_supported() and
                                                   any(r[0] == vm and r[1] == "running" for r in self.rows)))
        self.actions["Delete VM"].setEnabled(bool(vm and core.deletion_supported()
            and not core.is_template(vm) and media.machine_state(vm) == "stopped"
            and not any(entry[0] == vm for entry in self.boot_processes.values())))
        self.actions["Publish to Host"].setEnabled(bool(vm and sys.platform.startswith("linux")
            and self.settings.get("remote_hosts") and media.machine_state(vm) == "stopped"
            and not any(entry[0] == vm for entry in self.boot_processes.values())))
        self.actions["Rename VM"].setEnabled(bool(vm and vm_rename.supported()
            and media.machine_state(vm) == "stopped"
            and not any(entry[0] == vm for entry in self.boot_processes.values())))
        self.actions["Tape"].setEnabled(False)
        stopped = bool(vm and media.machine_state(vm) == "stopped")
        can_ipl = bool(stopped and not core.is_template(vm)
                       and not any(entry[0] == vm for entry in self.boot_processes.values()))
        self.actions["IPL"].setEnabled(can_ipl)
        self.actions["Repeat last IPL"].setEnabled(can_ipl and bool(self.last_boot_session(vm)))
        self.actions["Resume snapshot"].setEnabled(
            can_ipl and bool(cfg) and core.snapshot_resume_available(vm, cfg))
        self.actions["Clone"].setEnabled(stopped)
        tracked = any(entry[0] == vm for entry in self.boot_processes.values())
        self.actions["LAN cable…"].setEnabled(bool(
            vm and not pending and not core.is_template(vm) and net.has_live_wire(cfg)
            and media.machine_state(vm) == "running" and (sys.platform.startswith("linux") or sys.platform == "darwin" or tracked)))
        for name in ("Console", "Hardware", "Template", "Archive / Restore", "Target OS", "Notes", "Log", "Health"):
            self.actions[name].setEnabled(bool(vm))
        if pending:
            for name in ("Shutdown", "Delete VM", "Publish to Host", "Rename VM", "IPL",
                         "Repeat last IPL", "Resume snapshot", "Clone", "Hardware", "Template", "Archive / Restore",
                         "Target OS", "Health"):
                self.actions[name].setEnabled(False)
            # Emergency stop and console are available after command submission,
            # never while the shutdown worker is still writing to the console.
            self.actions["Console"].setEnabled(self.shutdown_submitted(vm) and
                                               media.machine_state(vm) == "running")
            self.actions["Force Stop"].setEnabled(self.actions["Force Stop"].isEnabled()
                                                  and self.shutdown_submitted(vm))
        self.media_panel.setEnabled(not pending and not self.worker)
        if not vm:
            self.detail_heading.setText("Select a virtual machine")
            self.detail_subtitle.clear()
            self.detail_subtitle.setToolTip("")
            self.live_logs.exit_status.clear()
            self.media_panel.set_vm(None, {})
            return
        self.detail_heading.setText(vm.name)
        row = next((r for r in self.rows if r[0] == vm), None)
        state_label = "Shutting down" if pending else row[1].capitalize() if row else ""
        self.detail_subtitle.setText(f"{state_label} · {row[5]} · Target {row[4]}" if row else str(vm))
        self.detail_subtitle.setToolTip(str(vm))
        sessions = [s for s in self.settings.get("sessions", []) if s.get("vm") == str(vm.resolve())]
        last = sessions[-1] if sessions else {}
        if last.get("returncode") is not None:
            self.live_logs.exit_status.setText(f"Last IPL exit: status {last['returncode']} · {last.get('exited', 'unknown time')}")
        else:
            self.live_logs.exit_status.clear()
        try:
            cfg = core.read_chassis(vm)
            self.actions["Tape"].setEnabled(not pending and bool(cfg.get("tape", {}).get("type") or cfg.get("optical", {}).get("type")))
            self.media_panel.set_vm(vm, cfg)
            meta = lineage.read(vm) or {}
            remembered = core.remembered_vm_build(self.settings, vm)
            build_name, build_exe = remembered or ("Global default", core.build_path(self.settings, "Default"))
            build_status = "" if core.is_executable(build_exe) else " (unavailable)"
            build_summary = f"IPL build: {build_name} · {build_exe or 'Not configured'}{build_status}"
            entry = self.latest_ipls.get(str(vm.resolve()))
            last_ipl = entry[1].astimezone().strftime("%Y-%m-%d %H:%M:%S %Z") if entry else "Never recorded"
            build_summary += f"\nLast IPL start: {last_ipl} (launcher history)"
            if entry:
                stamp = entry[2].get("build_metadata", {})
                build_summary += "\nLast IPL compiled revision: " + str(stamp.get("commit", "Not recorded"))
                build_summary += " · Built: " + str(stamp.get("built_utc", "Not recorded"))
            self.pages["Overview"].setPlainText(build_summary + "\n\n" + f"{vm.name}\n{vm}\n\nState: {media.machine_state(vm)}\nTemplate: {core.is_template(vm)}\nTarget release: {meta.get('target_os400_release') or 'Unknown'} (not verified installed)\n{lineage.menu_date(vm)}\n\n" + pretty(cfg.get("machine", {})))
            machine = cfg.get("machine", {})
            memory = machine.get("main_store")
            self.overview_summary.display(vm, {
                "Target OS": meta.get("target_os400_release") or "Unknown",
                "Machine model": machine.get("model"),
                "Main memory": f"{memory} MB" if memory is not None else None,
                "Processor feature": machine.get("feature"),
                "Hardware model": machine.get("hardware_model"),
                "Environment": machine.get("environment"),
                "Console": f"{hw.console_protocol(cfg)} · {core.console_port(cfg)}" if core.console_port(cfg) else None,
                "Template": "Protected" if core.is_template(vm) else "No",
                "IPL build": self.compact_build_identity(build_name, build_exe),
                "Last IPL start": last_ipl,
                "Date / source": lineage.menu_date(vm),
            })
            self.pages["Hardware"].setPlainText((vm / "chassis.toml").read_text())
            self.pages["Storage"].setPlainText(pretty(cfg.get("disk_unit", {})))
            active, archived = core.partition_vms(self.root(), self.settings)
            self.pages["Lineage"].setPlainText(pretty(meta) + "\n\nFamily tree\n" + lineage.tree(active + archived, archived))
            self.pages["Notes"].setPlainText(meta.get("notes", ""))
            self.pages["Sessions"].setPlainText(pretty([x for x in self.settings.get("sessions", []) if x.get("vm") == str(vm.resolve())]))
            if self.media_visible():
                self.poll_media()
        except Exception as exc:
            self.media_panel.set_vm(None, {})
            self.pages["Overview"].setPlainText(str(exc))
            self.overview_summary.failure(exc)

    def activity_enabled(self):
        return activity.supported() and self.appearance_prefs.value("activity/enabled", False, type=bool)

    def activity_metric(self, name):
        return self.appearance_prefs.value("activity/" + name, True, type=bool)

    def activity_int(self, name, default, low, high):
        try:
            return max(low, min(high, int(self.appearance_prefs.value("activity/" + name, default))))
        except (TypeError, ValueError):
            return default

    def configure_activity_timer(self):
        self.activity_timer.stop()
        self.activity.clear()
        self.activity_attempted.clear()
        enabled = self.activity_enabled()
        self.cpu_summary.setVisible(enabled and self.activity_metric("cpu"))
        if enabled:
            self.activity_timer.start(self.activity_int("interval", 2, 1, 30) * 1000)
        self.update_activity_cells()

    def poll_activity(self):
        if not self.activity_enabled() or self.worker:
            return
        # Discover lifecycle changes without rebuilding the table on every sample.
        if any(not r[3] and media.machine_state(r[0]) != r[1]
               for r in self.rows if r[1] in ("running", "stopped")):
            self.refresh()
        running = [r[0] for r in self.rows if r[1] == "running" and not r[3]]
        self.activity.sample(self.settings, running,
                             self.activity_int("history", 300, 60, 3600),
                             self.activity_metric("io"))
        self.activity_attempted = set(running)
        self.update_activity_cells()

    def activity_cell_value(self, vm, running):
        if not running:
            return None, "—"
        if not activity.supported():
            return None, "Unavailable"
        if not self.activity_enabled() or not self.activity_metric("cpu"):
            return None, "Disabled"
        reading = self.activity.latest(vm)
        if reading is not None:
            return reading.cpu, "Sampling…"
        return None, "Unavailable" if vm in self.activity_attempted else "Sampling…"

    def update_activity_cells(self):
        selected = self.selected()
        enabled = self.activity_enabled()
        cpu_on = enabled and self.activity_metric("cpu")
        running_set = {r[0] for r in self.rows if r[1] == "running" and not r[3]}
        sorting = self.inventory.isSortingEnabled()
        self.inventory.blockSignals(True)
        try:
            self.inventory.setSortingEnabled(False)
            for row in range(self.inventory.rowCount()):
                vm = Path(self.inventory.item(row, 0).data(Qt.ItemDataRole.UserRole))
                cell = self.inventory.item(row, HOST_CPU_COLUMN)
                if cell is not None:
                    cell.update_value(*self.activity_cell_value(vm, vm in running_set))
            self.inventory.setSortingEnabled(sorting)
            if selected:
                for row in range(self.inventory.rowCount()):
                    if self.inventory.item(row, 0).data(Qt.ItemDataRole.UserRole) == str(selected):
                        if self.inventory.currentRow() != row:
                            self.inventory.selectRow(row)
                        break
        finally:
            self.inventory.blockSignals(False)
        running = [r[0] for r in self.rows if r[1] == "running" and not r[3]]
        readings = [self.activity.latest(vm) for vm in running] if cpu_on else []
        cpus = [r.cpu for r in readings if r is not None and r.cpu is not None]
        total = f"{sum(cpus):.1f}%" if cpus else ("0.0%" if not running and cpu_on else "—")
        self.cpu_summary.setText("VM host CPU: " + total)
        self.cpu_summary.setToolTip(f"{len(cpus)}/{len(running)} running VMs sampled; 100% = one logical host core")
        self.update_activity_detail(selected)

    def update_activity_detail(self, vm):
        running = bool(vm and any(r[0] == vm and r[1] == "running" and not r[3] for r in self.rows))
        if not activity.supported():
            status = "Host process monitoring is available on Linux and macOS."
        elif not self.activity_enabled():
            status = "Monitoring is disabled. Enable live VM process monitoring in Settings."
        elif not vm:
            status = "Select a virtual machine."
        elif not running:
            status = "This VM is not running."
        else:
            status = ""
        if status:
            self.activity_text.setText(status)
            self.activity_graph.set_history([], 300)
            self.activity_graph.hide()
            return
        reading = self.activity.latest(vm)
        cpu_on = self.activity_metric("cpu")
        self.activity_graph.setVisible(cpu_on)
        self.activity_graph.set_history(self.activity.history.get(vm, []) if cpu_on else [],
                                        self.activity_int("history", 300, 60, 3600))
        if reading is None:
            self.activity_text.setText("Unable to verify the running Solstice process; retrying…" if vm in self.activity_attempted
                                       else "Waiting for the first process sample…")
            return
        def number(v, suffix):
            return "—" if v is None else f"{v:.1f}{suffix}"
        lines = []
        if cpu_on:
            lines.append(f"CPU: {number(reading.cpu, '%')}  ·  60s average: {number(self.activity.average(vm), '%')}")
            if reading.cpu is None:
                lines.append("Sampling… waiting for a second CPU reading.")
        if self.activity_metric("memory"):
            lines.append(f"Host resident memory: {reading.rss / 1048576:.1f} MiB")
        if self.activity_metric("io"):
            lines.append("Storage I/O: read " + number(None if reading.read_rate is None else reading.read_rate / 1024, " KiB/s")
                         + "  ·  write " + number(None if reading.write_rate is None else reading.write_rate / 1024, " KiB/s"))
        lines.append("Process uptime: " + number(None if reading.uptime is None else reading.uptime / 60, " min"))
        self.activity_text.setText("\n".join(lines))

    def preview_interval(self):
        try:
            return max(5, min(120, int(self.appearance_prefs.value("preview/seconds", 10))))
        except (TypeError, ValueError):
            return 10

    def preview_enabled(self):
        return self.appearance_prefs.value("preview/enabled", True, type=bool)

    def clear_preview(self):
        self.preview_generation += 1
        self.thumbnail.set_capture(None)
        self.preview_enlarge.setEnabled(False)
        self.preview_panel.hide()

    def preview_eligible(self, vm):
        try:
            if vm and hw.console_protocol(core.read_chassis(vm)) != "TN5250":
                return False
        except (OSError, ValueError):
            return False
        return bool(vm and self.preview_enabled()
                    and (not self.shutdown_pending(vm) or self.shutdown_submitted(vm))
                    and self.tabs.currentWidget() is self.overview_page
                    and media.machine_state(vm) == "running")

    def sync_preview(self, vm):
        eligible = self.preview_eligible(vm)
        wanted = vm if eligible else None
        if wanted != self.preview_vm:
            self.clear_preview()
            self.preview_vm = wanted
            if wanted is not None:
                self.preview_panel.show()
                self.preview_status.setText("Capturing console…")
                self.poll_preview()

    def poll_preview(self):
        if self.preview_closing or self.worker:
            return
        vm = self.selected()
        eligible = self.preview_eligible(vm)
        wanted = vm if eligible else None
        if wanted != self.preview_vm:
            self.sync_preview(vm)
            return
        if wanted is None or self.preview_worker is not None:
            return
        self.preview_panel.show()
        self.preview_request = (vm, self.preview_generation)
        self.preview_worker = Worker(lambda: guest.capture_preview(vm), self)
        self.preview_worker.finished.connect(self.preview_finished)
        self.preview_worker.start()

    def preview_finished(self):
        worker = self.preview_worker
        worker.wait()
        capture, failure = worker.result, worker.failure
        worker.deleteLater()
        self.preview_worker = None
        if self.preview_closing:
            self.close()
            return
        vm, generation = self.preview_request
        if self.worker:
            return
        if generation != self.preview_generation or self.selected() != vm:
            self.poll_preview()
            return
        if not self.preview_eligible(vm):
            self.sync_preview(self.selected())
            return
        if failure:
            self.thumbnail.set_capture(None)
            self.preview_enlarge.setEnabled(False)
            self.preview_status.setText("Console unavailable — " + failure)
            return
        try:
            if (vm / "sessions/current").resolve(strict=True) != capture[0]:
                self.thumbnail.set_capture(None)
                self.preview_enlarge.setEnabled(False)
                self.preview_status.setText("Session changed — refreshing on next poll.")
                return
        except OSError:
            self.sync_preview(self.selected())
            return
        self.thumbnail.set_capture(capture)
        self.preview_enlarge.setEnabled(True)
        self.preview_status.setText(f"Captured {time.strftime('%H:%M:%S')} · {capture[1]} × {capture[2]} · every {self.preview_interval()} s")

    def focus_console(self):
        try:
            vm = self.need_vm(after_submission=True)
            if vm != self.preview_vm or media.machine_state(vm) != "running":
                raise ValueError("Select a running VM with a console preview.")
            settings = core.load_settings(self.path)
            def complete(result):
                focused, message = result
                self.statusBar().showMessage(message)
                if not focused and yes(self, message + "\n\nOpen a new console window for " + vm.name + "?"):
                    self.job("Console", lambda: "Terminal PID " + str(core.launch_terminal(vm, core.load_settings(self.path)).pid),
                             lambda text: self.statusBar().showMessage(text))
            self.job("Focus console", lambda: console_focus.focus(vm, settings), complete)
        except Exception as exc:
            error(self, exc)

    def enlarge_preview(self):
        capture = self.thumbnail.capture
        if capture is None:
            return
        d = QDialog(self)
        d.setWindowTitle("Console snapshot — " + self.preview_vm.name)
        d.resize(960, 620)
        layout = QVBoxLayout(d)
        image = ConsoleThumbnail(d)
        image.set_capture(capture)
        layout.addWidget(image, 1)
        label = QLabel("Read-only snapshot · " + self.preview_status.text())
        label.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(label)
        close = QPushButton("Close")
        close.clicked.connect(d.accept)
        layout.addWidget(close)
        d.exec()

    def shutdown_pending(self, vm):
        return vm is not None and Path(vm).resolve() in self.shutdown_workers

    def shutdown_submitted(self, vm):
        worker = self.shutdown_workers.get(Path(vm).resolve()) if vm is not None else None
        return bool(worker and worker.shutdown_submitted)

    def need_vm(self, *, allow_shutdown=False, after_submission=False):
        vm = self.selected()
        if vm is None:
            raise ValueError("Select a virtual machine")
        if self.shutdown_pending(vm) and not (allow_shutdown or
                (after_submission and self.shutdown_submitted(vm))):
            raise ValueError(f"{vm.name} is shutting down; wait for its shutdown result.")
        return vm

    def update_shutdown_indicator(self):
        count = len(self.shutdown_workers)
        self.shutdown_indicator.setText(f"{count} VM{'s' if count != 1 else ''} shutting down" if count else "")
        self.shutdown_indicator.setToolTip("\n".join(
            f"{vm.name}: {worker.shutdown_message}" for vm, worker in self.shutdown_workers.items()))
        self.shutdown_indicator.setVisible(bool(count))
        self.sync_native_panel()

    def start_shutdown(self, preview):
        vm = preview.target.vm.resolve()
        if self.worker or self.shutdown_pending(vm):
            raise ValueError("A conflicting management operation is already active.")
        core.require_mutable(vm)
        worker = Worker(lambda progress: guest.shutdown(preview, progress), self, report_progress=True)
        worker.shutdown_vm = vm
        worker.shutdown_message = "Rechecking guest console before shutdown…"
        worker.shutdown_submitted = False
        self.shutdown_workers[vm] = worker
        worker.progress.connect(self.shutdown_progress)
        worker.finished.connect(self.poll_boots)
        if self.media_panel.vm == vm:
            self.media_generation += 1
            self.media_panel.status = None
        self.update_shutdown_indicator()
        worker.start()
        self.render()

    def shutdown_progress(self, message):
        # Bound QObject slot: Qt delivers the worker signal on the GUI thread.
        worker = self.sender()
        vm = getattr(worker, "shutdown_vm", None)
        if worker is None or self.shutdown_workers.get(vm) is not worker:
            return
        worker.shutdown_message = message
        if message == guest.SHUTDOWN_SUBMITTED:
            worker.shutdown_submitted = True
        self.update_shutdown_indicator()
        for row in range(self.inventory.rowCount()):
            if self.inventory.item(row, 0).data(Qt.ItemDataRole.UserRole) == str(vm):
                self.inventory.item(row, 1).setToolTip(message)
                break
        if not self.worker and self.selected() == vm and not QApplication.activeModalWidget():
            self.details()

    def drain_shutdowns(self):
        # Do not refresh or open result windows inside a different operation's
        # modal review or settings edit. The monitor timer retries this drain.
        if self.worker or QApplication.activeModalWidget():
            return
        completed = []
        for vm, worker in list(self.shutdown_workers.items()):
            if not worker.isFinished():
                continue
            worker.wait()
            completed.append((vm, worker.result, worker.failure))
            del self.shutdown_workers[vm]
            worker.deleteLater()
        if completed:
            if any(vm == self.media_panel.vm for vm, _, _ in completed):
                self.media_generation += 1
                self.media_panel.status = None
            self.update_shutdown_indicator()
            self.refresh()
            for vm, result, failure in completed:
                guest_shutdown_result(self, vm, failure or result, failed=failure is not None)

    def show_shutdown_notice(self, vm, result, success, failed):
        # Modeless, VM-qualified notices do not take over another VM's workflow.
        dialog = QMessageBox(self)
        dialog.setWindowTitle("Guest shutdown result — " + vm.name)
        dialog.setTextFormat(Qt.TextFormat.PlainText)
        dialog.setText(str(result))
        dialog.setIcon(QMessageBox.Icon.Critical if failed else
                       QMessageBox.Icon.Information if success else QMessageBox.Icon.Warning)
        dialog.setStandardButtons(QMessageBox.StandardButton.Ok)
        dialog.setWindowModality(Qt.WindowModality.NonModal)
        dialog.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        dialog.show()

    def job(self, label, fn, callback=None, report_progress=False):
        if self.worker:
            return
        self.toolbar.setEnabled(False)
        self.build_panel.hide()
        self.controls.setEnabled(False)
        self.media_generation += 1
        self.media_panel.setEnabled(False)
        self.busy_title.setText("BUSY — " + label)
        self.busy_detail.setText("Operation in progress. VM controls are temporarily unavailable.")
        self.busy_banner.show()
        if self.preview_vm is not None:
            self.preview_status.setText("Preview paused during management operation.")
        self.statusBar().showMessage(label + "…")
        self.worker = Worker(fn, self, report_progress=report_progress)
        self.worker.progress.connect(self.job_progress)
        self.callback = callback or (lambda result: self.default_job_result(label, result))
        self.worker.finished.connect(self.finished)
        self.worker.start()

    def default_job_result(self, label, result):
        message = str(result) if result is not None else "Completed"
        if label == "Rename VM":
            routine_result(self, label, message, key="rename_vm")
        elif label in ("Create VM", "Clone", "Console"):
            routine_result(self, label, message)
        else:
            QMessageBox.information(self, label, message)

    def job_progress(self, message):
        self.statusBar().showMessage(message)
        if self.worker is not None:
            self.busy_detail.setText(message)

    def finished(self):
        self.worker.wait()
        result, failure = self.worker.result, self.worker.failure
        self.worker.deleteLater()
        self.worker = None
        self.busy_banner.hide()
        self.toolbar.setEnabled(True)
        self.controls.setEnabled(True)
        self.media_panel.setEnabled(True)
        self.media_panel.pending = False
        self.refresh()
        self.poll_preview()
        if failure is not None:
            error(self, failure)
        else:
            self.callback(result)

    def request_creation_build(self, build):
        name, executable = build
        managed = name == "Default" and updater.supported()
        running = managed and self.update_worker is not None
        dialog = QMessageBox(self)
        dialog.setWindowTitle("Solstice emulator required")
        dialog.setIcon(QMessageBox.Icon.Information)
        dialog.setTextFormat(Qt.TextFormat.PlainText)
        dialog.setText("A working Solstice emulator is needed to create a blank VM.")
        details = (f"Selected build: {name}\nExecutable: {executable or 'Not configured'}\n\n"
                   "Solstice validates and initializes VM files. No VM has been created.")
        if running:
            details += "\n\nA managed build is already running. Continue when it is ready, or choose an existing executable."
        elif managed:
            details += ("\n\nBuild upstream Solstice from source and use it as the managed default, "
                        "or choose an existing executable. Building requires Git, Rust/Cargo, "
                        "upstream build prerequisites and network access.")
        else:
            details += "\n\nChoose an available registered build or configure an existing Solstice executable."
        dialog.setInformativeText(details)
        build_button = None
        if managed:
            build_button = dialog.addButton("Continue when ready" if running else "Build Solstice and continue",
                                            QMessageBox.ButtonRole.ActionRole)
        existing = dialog.addButton("Choose existing build…", QMessageBox.ButtonRole.ActionRole)
        cancel = dialog.addButton("Cancel", QMessageBox.ButtonRole.RejectRole)
        dialog.setDefaultButton(cancel)
        dialog.exec()
        if build_button is not None and dialog.clickedButton() == build_button:
            return "managed"
        if dialog.clickedButton() == existing:
            return "existing"
        return "cancel"

    def create(self):
        try:
            if self.worker is not None:
                return
            self._create_after_build = False
            self.settings = core.load_settings(self.path)
            build = self.build()
            if not core.is_executable(build[1]):
                action = self.request_creation_build(build)
                if action == "existing":
                    self.manage_builds()
                    self.settings = core.load_settings(self.path)
                    build = self.build()
                    if not core.is_executable(build[1]):
                        self.statusBar().showMessage("Select an available Solstice build, then choose Create again.")
                        return
                elif action == "managed":
                    # The initial build may have finished while the prompt was open.
                    self.settings = core.load_settings(self.path)
                    build = self.build()
                    if build[0] != "Default":
                        return
                    if not core.is_executable(build[1]):
                        if not updater.supported():
                            return
                        # Choosing managed Solstice explicitly authorizes following
                        # upstream. Keep any fallback path and all other settings.
                        if not self.settings["follow_upstream"]:
                            self.settings["follow_upstream"] = True
                            core.save_settings(self.path, self.settings)
                            self.settings = core.load_settings(self.path)
                        build = self.build()
                        if not core.is_executable(build[1]):
                            self._create_after_build = True
                            self.start_setup_build()
                            return
                else:
                    return
            self._create_after_build = False
            d = NativeDialog(self, self.settings, build)
            if not d.run():
                return
            v = d.values()
            if not core.is_executable(v["executable"]):
                raise ValueError("The selected Solstice executable became unavailable. Choose Create again to configure a build; no VM was created.")
            declaration = hw.chassis(v["model"], v["memory"], v["disks"], v["tape_type"], v["console"], v["port"], v["printer"], v["lan"], v["environment"], own_code=v["own_code"],
                                     controller_position=v["controller_position"], cable_device=v["cable_device"],
                                     cable_port=v["cable_port"], lan_adapter=v["lan_adapter"])
            if v["lan_rom_tape"]:
                declaration += "\nNative 2617 code: extract ROM from selected V3R2 tape; resource names may differ.\n"
            if optional_confirm(self, "create_vm", "Create blank VM " + v["name"] + " using this configuration?\n\n" + declaration):
                self.job("Create VM", lambda: core.create_native_vm(core.load_settings(self.path), self.path, **v))
        except Exception as exc:
            error(self, exc)

    def import_vm(self):
        try:
            mode, ok = QInputDialog.getItem(self, "Import VM", "Source type",
                                            ["Local directory", "Remote SSH"], 0, False)
            if not ok:
                return
            if mode == "Remote SSH":
                d = RemoteBrowseDialog(self, self.appearance_prefs)
                if not d.run():
                    return
                connection = d.connection()
                row = d.vms.currentData()
                if not row or row[2] != "stopped":
                    return
                self.appearance_prefs.setValue("import/ssh_host", connection.host)
                self.appearance_prefs.setValue("import/ssh_port", connection.port)
                self.appearance_prefs.setValue("import/ssh_root", d.directory.text().strip())
                self.appearance_prefs.sync()
                self.job("Inspect remote VM", lambda: remote_import.inspect(connection, row[1]),
                         lambda snapshot: self.review_import(Path(snapshot["path"]), snapshot, connection))
                return
            selected = QFileDialog.getExistingDirectory(self, "Select an offline Solstice VM directory",
                                                        str(Path.home()))
            if selected:
                self.review_import(Path(selected).expanduser().resolve())
        except Exception as exc:
            error(self, exc)

    def review_import(self, source, snapshot=None, connection=None, *, qa_provenance=None):
        try:
            d = ImportDialog(self, self.root(), source, snapshot, connection)
            if not d.run():
                return
            plan = d.plan()
            ports = "\n".join(f"{p.section}.{p.key}: {p.old} → {p.new}" if p.old != p.new
                              else f"{p.section}.{p.key}: {p.new} (unchanged)" for p in plan.ports)
            source_label = f"{connection.host}:{plan.source}" if connection else str(plan.source)
            message = f"Copy existing VM?\n\nSource: {source_label}\nDestination: {plan.target}\n\n"
            message += "TCP listeners:\n" + (ports or "No known listener fields") + "\n\n"
            if qa_provenance:
                message += (f"QA pack: {qa_provenance['pack']}\nRun: {qa_provenance['run_id']}\n"
                            f"QA outcome: {qa_provenance['outcome'].capitalize()}\n\n")
            if plan.tap:
                message += f"Host TAP {plan.tap} will remain configured. Review it before IPL.\n\n"
            message += "Keep the source offline until the copy completes. The source is not removed."
            if yes(self, message):
                if connection:
                    self.job("SSH import", lambda progress: remote_import.import_remote(connection, snapshot, plan, progress),
                             self.import_finished, report_progress=True)
                elif qa_provenance:
                    self.job("Import QA VM", lambda: vm_import.import_vm(plan, qa_provenance=qa_provenance),
                             self.import_finished)
                else:
                    self.job("Import VM", lambda: vm_import.import_vm(plan), self.import_finished)
        except Exception as exc:
            error(self, exc)

    def import_finished(self, target):
        self.search.clear()
        self.filter.setCurrentText("Active")
        self.refresh()
        for row in range(self.inventory.rowCount()):
            item = self.inventory.item(row, 0)
            if item and item.data(Qt.ItemDataRole.UserRole) == str(target):
                self.inventory.selectRow(row)
                break
        routine_result(self, "Import complete", f"Copied {target}. Review hardware and select a compatible build before IPL.")

    def host_network(self, *_):
        try:
            vm = self.selected()
            required = net.required_tap(core.read_chassis(vm)) if vm else ""
            self.provision_tap(required)
        except Exception as exc:
            error(self, exc)

    def provision_tap(self, required=""):
        plan = tap_creation_plan(self, required, tap_reserved_names(self.root()))
        if plan is None:
            return
        self.job("Prepare host TAP", lambda: execute_tap_plan(plan),
                 lambda result: QMessageBox.information(self, "Host TAP ready", str(result)
                 + "\n\nYou can now retry the IPL. VM hardware settings have not changed."))

    def health(self, *_):
        try:
            vm = self.need_vm()
            _, executable = self.build()
            self.show_preflight(vm, executable)
        except Exception as exc:
            error(self, exc)

    def show_preflight(self, vm, executable, tape=None, ipl=None, *, cdrom="", skip_native=False, resume=False):
        options = {"cdrom": cdrom} if cdrom else {}
        if skip_native:
            options["skip_native"] = True
        checks = net.preflight(vm, executable, tape, ipl, **options)
        launching = ipl is not None or resume
        if launching and all(c.status == "OK" for c in checks):
            return True
        blocked = any(c.status == "ERROR" for c in checks)
        warning = any(c.status == "WARN" for c in checks)
        message = QMessageBox(self)
        message.setWindowTitle("Pre-IPL health check — " + vm.name)
        message.setIcon(QMessageBox.Icon.Warning if blocked or warning else QMessageBox.Icon.Information)
        message.setText("IPL cannot proceed until errors are resolved." if blocked else
                        "Review warnings before IPL." if warning else "Host and native configuration checks passed.")
        report = "\n".join(f"[{c.status}] {c.name}: {c.detail}" for c in checks)
        message.setTextFormat(Qt.TextFormat.PlainText)
        message.setInformativeText(report)
        name = net.required_tap(core.read_chassis(vm)) if any(c.name == "Chassis" and c.status == "OK" for c in checks) else ""
        create = None
        if name and sys.platform.startswith("linux") and name not in net.links():
            create = message.addButton("Create required TAP…", QMessageBox.ButtonRole.ActionRole)
        proceed = None
        if launching and not blocked:
            proceed = message.addButton("Continue resume" if resume else "Continue IPL", QMessageBox.ButtonRole.AcceptRole)
        message.addButton("Cancel" if launching else "Close", QMessageBox.ButtonRole.RejectRole)
        message.exec()
        if create is not None and message.clickedButton() == create:
            self.provision_tap(name)
            return False
        return proceed is not None and message.clickedButton() == proceed

    def last_boot_session(self, vm, settings=None):
        if vm is None:
            return None
        settings = self.settings if settings is None else settings
        return next((s for s in reversed(settings.get("sessions", []))
                     if s.get("vm") == str(vm.resolve()) and isinstance(s.get("command"), list)
                     and s["command"][3:4] != ["--resume"]), None)

    def repeat_ipl(self):
        try:
            vm = self.need_vm()
            core.require_mutable(vm)
            if media.machine_state(vm) != "stopped":
                raise ValueError("VM must be stopped")
            settings = core.load_settings(self.path)
            session = self.last_boot_session(vm, settings)
            if not session:
                raise ValueError("No recorded IPL command for this VM; use IPL instead")
            executable, build, i, k, t, cd = self.repeat_boot_options(vm, session)
            if not core.is_executable(executable):
                raise ValueError("Recorded IPL executable unavailable; use IPL to select a build")
            self.launch_reviewed_ipl(vm, build, executable, i, k, t, cd, force_review=True)
        except Exception as exc:
            error(self, exc)

    def resume_snapshot(self):
        try:
            vm = self.need_vm()
            core.require_mutable(vm)
            if media.machine_state(vm) != "stopped" or not core.snapshot_resume_available(vm, core.read_chassis(vm)):
                raise ValueError("Snapshot resume requires a stopped, compatible machine prepared by Solstice init --from")
            settings = core.load_settings(self.path)
            build, executable = core.remembered_vm_build(settings, vm) or self.build()
            self.launch_reviewed_ipl(vm, build, executable, None, None, "", "", force_review=True, resume=True)
        except Exception as exc:
            error(self, exc)

    @staticmethod
    def repeat_boot_options(vm, session):
        command = session.get("command")
        if not isinstance(command, list) or len(command) < 5 or not all(isinstance(a, str) for a in command):
            raise ValueError("Recorded IPL command is incomplete")
        executable = session.get("executable")
        if not isinstance(executable, str) or command[:3] != [executable, "boot", str(vm)]:
            raise ValueError("Recorded IPL command does not match this VM and build")
        options = {}
        positional = command[:3]
        no_panel = False
        flags = iter(command[3:])
        for flag in flags:
            if flag == "--no-panel" and not no_panel:
                no_panel = True
                continue
            if flag in options or flag not in {"--ipl", "--keyswitch", "--tape", "--cdrom"}:
                raise ValueError("Recorded custom IPL options require manual review")
            value = next(flags, None)
            if value is None:
                raise ValueError("Recorded IPL options require manual review")
            options[flag] = value
            positional.extend([flag, value])
        i, k = options.get("--ipl"), options.get("--keyswitch")
        t, cd = options.get("--tape", ""), options.get("--cdrom", "")
        if core.boot_command(executable, vm, i, k, t, cdrom=cd) != positional:
            raise ValueError("Recorded IPL options require manual review")
        return executable, session.get("build") or "Recorded", i, k, t, cd

    def launch_reviewed_ipl(self, vm, build, executable, i, k, t, cd, *,
                            force_review=False, skip_native=False, resume=False):
        media_options = {"cdrom": cd} if cd else {}
        check_options = dict(media_options)
        if skip_native:
            check_options["skip_native"] = True
        resume_options = {"resume": True} if resume else {}
        command = core.configured_boot_command(self.settings, executable, vm, i, k, t,
                                               **media_options, **resume_options)
        if not self.show_preflight(vm, executable, t, i, **check_options, **resume_options):
            return
        if (force_review or self.settings.get("confirm_ipl", True)) and not yes(
                self, core.display_command(command) + "\n\nStart detached emulator? Shut down OS/400 normally."):
            return
        def boot_job():
            settings = core.load_settings(self.path)
            failures = [c.detail for c in net.preflight(vm, executable, t, i, **check_options) if c.status == "ERROR"]
            if failures:
                raise ValueError("Pre-IPL checks failed: " + "; ".join(failures))
            process, log = core.boot_background(vm, settings, self.path, build, executable, i, k, t,
                                                remember_default=True, **media_options, **resume_options)
            started = time.monotonic()
            core.maybe_launch_terminal(vm, settings, process)
            return vm, process, log, started
        self.job("Resume snapshot" if resume else "IPL", boot_job, self.boot_started)

    def boot(self):
        try:
            vm = self.need_vm()
            selected_build, _ = self.build()
            core.require_mutable(vm)
            if media.machine_state(vm) != "stopped":
                raise ValueError("VM must be stopped")
            defaults = self.settings.get("boot", {}).get(str(vm.resolve()), {})
            d = Form(self, "IPL — " + vm.name)
            cfg = core.read_chassis(vm)
            if core.is_system38(cfg):
                ipl = d.row("System/38 rotary setting", combo(list(core.SYSTEM38_IPL_SETTINGS), defaults.get("ipl", "50")))
                key = None
            else:
                ipl = d.row("IPL type", combo(["A", "B", "C", "D"], defaults.get("ipl", "A")))
                key = d.row("Keyswitch", combo(["N", "M"], defaults.get("keyswitch", "N")))
            has_tape = bool(cfg.get("tape", {}).get("type"))
            has_optical = bool(cfg.get("optical", {}).get("type"))
            tape = optical = tape_row = optical_row = source = None
            if has_tape and has_optical:
                default_source = defaults.get("d_source")
                if default_source not in ("Tape", "Optical") or not defaults.get("cdrom" if default_source == "Optical" else "tape"):
                    default_source = "Optical" if defaults.get("cdrom") and not defaults.get("tape") else "Tape"
                source = d.row("D IPL source", combo(["Tape", "Optical"], default_source))
            if has_tape:
                tape_row, tape = library_field(d, self.settings, "Tape", defaults.get("tape", ""))
                d.row("Tape image", tape_row)
            if has_optical:
                optical_row, optical = library_field(d, self.settings, "Optical", defaults.get("cdrom", ""))
                d.row("Optical disc image", optical_row)
            if source is not None:
                def update_source(*_):
                    is_d = ipl.currentText() == "D"
                    d.form.setRowVisible(source, is_d)
                    tape_row.setEnabled(not is_d or source.currentText() == "Tape")
                    optical_row.setEnabled(not is_d or source.currentText() == "Optical")
                ipl.currentTextChanged.connect(update_source)
                source.currentTextChanged.connect(update_source)
                update_source()
                media_hint = QLabel("D IPL loads only the selected installation source. A/B/C IPLs can attach both media.")
                media_hint.setWordWrap(True)
                d.row("", media_hint)
            build_choice = QComboBox()
            for name in ["Default", *sorted(self.settings.get("builds", {}))]:
                build_choice.addItem(name, (name, core.build_path(self.settings, name)))
            build_choice.setCurrentText(selected_build)
            remembered = core.remembered_vm_build(self.settings, vm)
            if remembered:
                name, path = remembered
                label = f"Last used for this VM ({name})"
                if not core.is_executable(path):
                    label += " — unavailable"
                build_choice.addItem(label, remembered)
                build_choice.setCurrentIndex(build_choice.count() - 1)
            d.row("Build", build_choice)
            executable_label = QLabel()
            executable_label.setWordWrap(True)
            executable_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            d.row("Executable", executable_label)
            def show_executable(*_):
                _, path = build_choice.currentData()
                executable_label.setText((path or "Not configured") + (" — unavailable" if path and not core.is_executable(path) else ""))
            build_choice.currentTextChanged.connect(show_executable)
            show_executable()
            hint = QLabel("Default follows the latest managed upstream build when enabled. A custom build is remembered only for this VM. Choose Default to return to upstream.")
            hint.setWordWrap(True)
            d.row("", hint)
            bypass = QCheckBox("Expert: skip native Solstice configuration validation for this IPL")
            bypass.setChecked(defaults.get("skip_native_validation") is True)
            bypass.setToolTip("Remembered for this VM when you accept the IPL dialog. Host checks remain mandatory. Solstice may still reject the configuration when booting.")
            d.row("", bypass)
            if not d.run():
                return
            build, executable = build_choice.currentData()
            latest = core.load_settings(self.path)
            # Save the operator's explicit preference even if preflight blocks
            # this attempt. Canceling the IPL dialog never changes it.
            vm_key = str(vm.resolve())
            boot_defaults = latest.setdefault("boot", {}).setdefault(vm_key, {})
            if (boot_defaults.get("skip_native_validation") is True) != bypass.isChecked():
                boot_defaults["skip_native_validation"] = bypass.isChecked()
                core.save_settings(self.path, latest)
            self.settings.setdefault("boot", {})[vm_key] = dict(boot_defaults)
            if build == "Default" and latest.get("follow_upstream", False):
                executable = core.build_path(latest, "Default")
            if not core.is_executable(executable):
                raise ValueError(f"Selected build is unavailable: {build} ({executable})")
            i, k = ipl.currentText(), key.currentText() if key is not None else None
            t = tape.text().strip() if tape is not None else ""
            cd = optical.text().strip() if optical is not None else ""
            if i == "D" and source is not None:
                if source.currentText() == "Optical":
                    t = ""
                else:
                    cd = ""
            if bypass.isChecked():
                self.launch_reviewed_ipl(vm, build, executable, i, k, t, cd, skip_native=True)
            else:
                self.launch_reviewed_ipl(vm, build, executable, i, k, t, cd)
        except Exception as exc:
            error(self, exc)

    def boot_started(self, result):
        vm, process, log, started = result
        self.builds.setCurrentText("Default")
        self.boot_processes[process.pid] = (vm, process, log, started)
        active = process.poll() is None
        switch = core.control_panel_settings(self.settings)["switch_after_ipl"]
        self.tabs.setCurrentWidget(self.native_panel if active and switch and self.selected() == vm else self.logs_page)
        self.live_logs.set_vm(vm, preferred=log)
        self.live_logs.exit_status.clear()
        self.statusBar().showMessage(f"IPL launched: {vm.name} · PID {process.pid} · {log}")
        self.poll_boots()

    def poll_boots(self):
        if self.worker or QApplication.activeModalWidget():
            return
        for pid, (vm, process, log, started) in list(self.boot_processes.items()):
            rc = process.poll()
            if rc is None:
                continue
            del self.boot_processes[pid]
            elapsed = time.monotonic() - started
            try:
                settings = core.load_settings(self.path)
                if logs.record_exit(settings, vm, pid, log, rc, elapsed):
                    core.save_settings(self.path, settings)
            except (OSError, ValueError) as exc:
                self.statusBar().showMessage(f"Could not save exit metadata: {exc}")
            self.refresh()
            message = f"{vm.name}: Solstice exited with status {rc} after {elapsed:.1f}s"
            self.statusBar().showMessage(message)
            if self.selected() == vm and not self.shutdown_pending(vm):
                self.tabs.setCurrentWidget(self.logs_page)
                self.live_logs.set_vm(vm, preferred=log)
                self.live_logs.exit_status.setText(message)
            if (rc != 0 or elapsed < 10) and not guest.reported_guest_poweroff(log, rc):
                if self.shutdown_pending(vm):
                    self.show_exit_diagnostic(vm, pid, log, rc, elapsed, modeless=True)
                else:
                    self.show_exit_diagnostic(vm, pid, log, rc, elapsed)
        self.drain_shutdowns()

    def show_exit_diagnostic(self, vm, pid, log, rc, elapsed, *, modeless=False):
        report = logs.exit_diagnostic(self.settings, vm, pid, log, rc, elapsed)
        d = Form(self, "Solstice exited — " + vm.name)
        d.resize(800, 420)
        view = viewer()
        view.setLineWrapMode(QPlainTextEdit.LineWrapMode.WidgetWidth)
        view.setPlainText(report)
        d.form.addRow(view)
        copy = d.buttons.addButton("Copy diagnostics", QDialogButtonBox.ButtonRole.ActionRole)
        copy.clicked.connect(lambda: QApplication.clipboard().setText(report))
        d.buttons.button(QDialogButtonBox.StandardButton.Cancel).hide()
        if modeless:
            d.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
            d.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
            d.show()
        else:
            d.run()

    def b10_panel(self):
        try:
            vm = self.need_vm()
            core.require_mutable(vm)
            self.job("Read B10 panel", lambda: guest.target_for(vm, panel=True), self.show_b10_panel)
        except Exception as exc:
            error(self, exc)

    def show_b10_panel(self, target):
        try:
            state = guest.panel_status(target)
            d = Form(self, "B10 control panel — " + target.vm.name)
            label = QLabel(f"{state.get('panel_display') or 'Panel display unavailable'}\n"
                           f"Keylock {state.get('keylock', '?')} · IPL type {state.get('ipl_type', '?')}")
            label.setTextFormat(Qt.TextFormat.PlainText)
            d.row("", label)
            operations = {"Refresh": ("", ""), "Select Up": ("key", "select-up"),
                          "Select Down": ("key", "select-down"), "Enter": ("key", "enter"),
                          "Delayed Off": ("key", "delayed-off"), "Keylock Normal": ("keylock", "N"),
                          "Keylock Manual": ("keylock", "M"), "Set IPL type": ("ipl-type", None),
                          "Select panel function": ("cpfunction", None)}
            action = d.row("Operation", combo(operations))
            if not d.run():
                return
            command, value = operations[action.currentText()]
            if command == "ipl-type":
                value, ok = QInputDialog.getItem(self, "IPL type", "Next IPL type", list("ABCD"), 0, False)
                if not ok:
                    return
            if command == "cpfunction":
                value, ok = QInputDialog.getInt(self, "Panel function", "Decimal function number", 11, 0, 255)
                if not ok:
                    return
            if value == "delayed-off" and not yes(self, "Press the panel’s Delayed Off key? This requests a guest power-down."):
                return
            if not command:
                QTimer.singleShot(0, lambda: self.show_b10_panel(target))
            else:
                self.need_vm()
                def after(result):
                    self.statusBar().showMessage(" ".join(map(str, result.get("said", []))), 4000)
                    if value != "delayed-off":
                        QTimer.singleShot(200, lambda: self.show_b10_panel(target))
                self.job("B10 panel operation", lambda: guest.panel_operation(target, command, value), after)
        except Exception as exc:
            error(self, exc)

    def shutdown_guest(self):
        try:
            vm = self.need_vm()
            core.require_mutable(vm)
            self.job("Inspect guest console", lambda: guest.inspect(vm), self.review_shutdown)
        except Exception as exc:
            error(self, exc)

    def review_shutdown(self, preview):
        d = Form(self, "Guest shutdown — " + preview.target.vm.name)
        d.resize(810, 560)
        view = viewer()
        view.setPlainText("\n".join(preview.screen.lines()))
        d.form.addRow(view)
        try:
            field = preview.screen.command_field()
            row, col = divmod(field.start, preview.screen.cols)
            reason = (f"Command field: row {row + 1}, column {col + 1}, {field.length} characters.\n"
                      f"Command: {guest.COMMAND}")
            ready = True
        except guest.Refused as exc:
            reason = str(exc)
            ready = False
        if preview.clients:
            reason += (f"\nOther console clients at inspection: {preview.clients}. "
                       "They may remain connected; avoid typing during submission.")
        note = QLabel(reason)
        note.setTextFormat(Qt.TextFormat.PlainText)
        note.setWordWrap(True)
        d.form.addRow(note)
        warning = QLabel("Experimental: only supported English command screens. "
                         "Sign on with sufficient authority first. Other clients may stay connected; "
                         "avoid typing during submission. No process signal or forced power-off is used.")
        warning.setWordWrap(True)
        d.form.addRow(warning)
        submit = d.buttons.button(QDialogButtonBox.StandardButton.Ok)
        submit.setText("Send shutdown")
        submit.setEnabled(ready)
        if not d.run() or not ready:
            return
        try:
            vm = preview.target.vm
            core.require_mutable(vm)
            if yes(self, f"Submit {guest.COMMAND} to {vm.name}?\n\n"
                         "*IMMED ends guest jobs immediately and powers off OS/400 through its normal shutdown processing. "
                         "The command is sent once only if the console and session still match."):
                self.start_shutdown(preview)
        except Exception as exc:
            error(self, exc)

    def force_stop(self):
        try:
            vm = self.need_vm(after_submission=True)
            target = media.emergency_stop_target(core.load_settings(self.path), vm)
            if not yes(self, f"FORCE STOP {vm.name}?\n\nPID: {target.pid}\nExecutable: {target.executable}\n\n"
                       "This immediately kills the emulator, like removing power. OS/400 data may be lost or corrupted. "
                       "Use only if normal guest shutdown is impossible. Continue?"):
                return
            self.job("Force stop VM", lambda: media.emergency_stop(core.load_settings(self.path), vm, target))
        except Exception as exc:
            error(self, exc)

    def console(self):
        try:
            vm = self.need_vm(after_submission=True)
            displays = hw.console_displays(core.read_chassis(vm))
            display = select_console_display(self, displays)
            if display is not None and display.protocol == "TWX1":
                host = core.console_host(core.read_chassis(vm))
                model, ok = QInputDialog.getItem(self, "Connect TWX1 workstation",
                    f"After IPL only: choose the em34xx terminal model for {display.address}.\n"
                    f"Listener: {host}, TCP port {display.port}.\n"
                    "Requires a TWX1-capable em34xx build and your terminal ROMs.\n"
                    "Set the station address in the terminal firmware; no listener probe is performed.",
                    list(core.EM34XX_TWX1_MODELS), 0, False)
                if ok:
                    self.job("TWX1 console", lambda: "Terminal PID " + str(
                        core.launch_terminal(vm, core.load_settings(self.path), display=display,
                                             twx1_model=model).pid))
                return
            if display is not None or len(displays) <= 1:
                options = {"display": display} if display is not None and (len(displays) > 1 or not display.primary) else {}
                self.job("Console", lambda: "Terminal PID " + str(
                    core.launch_terminal(vm, core.load_settings(self.path), **options).pid))
        except Exception as exc:
            error(self, exc)

    def lan_cable(self):
        try:
            vm = self.need_vm()
            session = media.current_media_session(vm)
            process = next((entry[1] for entry in self.boot_processes.values() if entry[0] == vm), None)
            choice, accepted = QInputDialog.getItem(
                self, "LAN cable", f"Change the guest Ethernet link for {vm.name}",
                ["Connect cable", "Disconnect cable"], 0, False)
            if accepted:
                self.job("LAN cable", lambda: net.change_lan_cable(
                    core.load_settings(self.path), vm, choice == "Connect cable", session, process=process))
        except Exception as exc:
            error(self, exc)

    def hardware(self):
        try:
            vm = self.need_vm()
            remembered = core.remembered_vm_build(self.settings, vm)
            _, executable = remembered or self.build()
            d = HardwareDialog(self, vm, executable, self.root())
            d.exec()
            self.refresh()
        except Exception as exc:
            error(self, exc)

    def clone(self):
        try:
            vm = self.need_vm()
            name, ok = QInputDialog.getText(self, "Clone VM", "New name", text=vm.name + "-test")
            if not ok:
                return
            if not core.NAME_PATTERN.fullmatch(name) or name.startswith("."):
                raise ValueError("Invalid VM name")
            root = self.root()
            target = root / name
            if not optional_confirm(self, "clone_vm", f"Clone {vm.name} to {name}? Source must be offline."):
                return
            def clone_job():
                if media.machine_state(vm) != "stopped":
                    raise ValueError("Source VM must be stopped")
                port = core.console_port(core.read_chassis(vm))
                return core.clone_vm(vm, target, core.suggest_port(root, port + 1) if port else None)
            self.job("Clone", clone_job)
        except Exception as exc:
            error(self, exc)

    def publish_vm(self):
        try:
            vm = self.need_vm()
            if media.machine_state(vm) != "stopped" or any(entry[0] == vm for entry in self.boot_processes.values()):
                raise ValueError("Shut down the source and wait for the launcher to record its exit")
            profiles = core.load_settings(self.path).get("remote_hosts", {})
            if not profiles:
                raise ValueError("Add and inspect a destination under Remote Hosts first")
            name, ok = QInputDialog.getItem(self, "Publish to Host", "Remote host", sorted(profiles), 0, False)
            if not ok:
                return
            profile = remote_hosts.HostProfile.from_record(name, profiles[name])
            entry = logs.latest_ipl_sessions(core.load_settings(self.path)).get(str(vm.resolve()))
            # Do not substitute a current executable for historical provenance.
            metadata = entry[2].get("build_metadata", {}) if entry else {}
            self.job("Inspect deployment host", lambda: remote_hosts.probe(profile),
                     lambda report: self.review_publish(vm, profile, report, metadata))
        except Exception as exc:
            error(self, exc)

    def review_publish(self, vm, profile, report, metadata):
        try:
            emulator = report.get("emulator", {})
            if not emulator.get("available") or not emulator.get("version", {}).get("ok"):
                raise ValueError("Remote emulator unavailable. Edit the saved host profile and inspect the executable before publishing.")
            if not report.get("candidate_console_ports"):
                raise ValueError("No candidate console ports. Review Remote Hosts discovery.")
            d = Form(self, "Publish stopped VM to " + profile.host)
            d.resize(760, 500)
            proposed = vm.name.lower()[:64]
            name = d.row("Remote VM name", QLineEdit(proposed))
            first = d.row("Console port", spin(profile.port_start, profile.port_end, report["candidate_console_ports"][0]))
            cfg = core.read_chassis(vm)
            tap = d.row("New dedicated TAP (blank disconnects LAN)", QLineEdit(
                publisher.suggest_tap(report, proposed) if profile.bridge and cfg.get("lan", {}).get("type") else ""))
            lan_info = QLabel("Source LAN: " + str(cfg.get("lan", {}).get("type") or "None") +
                              " · Remote bridge: " + (profile.bridge or "None configured"))
            lan_info.setTextFormat(Qt.TextFormat.PlainText)
            d.row("", lan_info)
            tap.setEnabled(bool(profile.bridge and cfg.get("lan", {}).get("type")))
            direct = d.row("", checked("Expose all configured listeners on remote network (otherwise SSH tunnel)", profile.direct_lan))
            remote_version = report.get("emulator", {}).get("version", {}).get("output", "Unavailable")
            summary = QLabel("Remote emulator: " + remote_version + "\n"
                             "Source last recorded IPL: " + metadata.get("version_output", "Unknown") + "\n"
                             "A new remote VM is created; the original is retained. Disk and guest identity are copied. "
                             "Never run both copies on the same network with duplicate guest identities. "
                             "Service files will be drafted, not installed or started. Runtime logs/cache are omitted.")
            summary.setWordWrap(True)
            summary.setTextFormat(Qt.TextFormat.PlainText)
            d.row("", summary)
            if not d.run():
                return
            plan = publisher.make_plan(vm, profile, report, name.text().strip(), first.value(),
                                       tap.text().strip(), direct.isChecked(), metadata)
            details = [f"Target: {plan.target}", f"Remote executable: {plan.executable}",
                       f"Remote SHA-256: {plan.remote_sha256}",
                       "Ports: " + ", ".join(f"{p.old} → {p.new}" for p in plan.ports),
                       "TAP: " + (plan.tap + " on " + plan.bridge if plan.tap else "Disconnected"),
                       "Listen: " + ("0.0.0.0 (network exposed)" if plan.listen_all else "127.0.0.1 (SSH tunnel)"),
                       "Draft services: " + ", ".join(publisher.units(plan))]
            if metadata.get("sha256") != plan.remote_sha256:
                details.append("WARNING: remote build differs from or cannot be matched to the last recorded source IPL. Native config validation is not a guest IPL test.")
            details.append("Confirm that the source and remote copy will not be run concurrently with conflicting guest identities.")
            if yes(self, "Publish a verified copy? No existing VM or service is overwritten.\n\n" + "\n".join(details)):
                self.job("Publish VM", lambda progress: publisher.publish(plan, progress),
                         lambda result: QMessageBox.information(self, "VM published — service not installed",
                             json.dumps(result, indent=2) + "\n\nReview the unit drafts before privileged installation. Do not start a duplicate guest on the same network."),
                         report_progress=True)
        except Exception as exc:
            error(self, exc)

    def rename_vm(self):
        try:
            vm = self.need_vm()
            if any(entry[0] == vm for entry in self.boot_processes.values()):
                raise ValueError("Wait for the launcher to record the VM process exit")
            name, ok = QInputDialog.getText(self, "Rename VM", "New name", text=vm.name)
            if ok and name != vm.name and optional_confirm(
                    self, "rename_vm", f"Rename {vm.name} to {name}? Template protection and history are retained."):
                self.job("Rename VM", lambda: vm_rename.rename_vm(vm, name, self.path))
        except Exception as exc:
            error(self, exc)

    def template(self):
        try:
            vm = self.need_vm()
            protect = not core.is_template(vm)
            message = ("Protect " if protect else "Unprotect ") + vm.name + "?"
            if (optional_confirm(self, "protect_vm", message) if protect else yes(self, message)):
                core.set_template(vm, protect)
                self.refresh()
        except Exception as exc:
            error(self, exc)

    def archive(self):
        try:
            vm = self.need_vm()
            settings = core.load_settings(self.path)
            archived = str(vm.resolve()) in settings.get("archived_vms", {})
            if optional_confirm(self, "archive_vm", ("Restore " if archived else "Archive ") + vm.name + "? Files are not moved or deleted."):
                core.set_vm_archived(vm, settings, self.path, not archived)
                self.refresh()
        except Exception as exc:
            error(self, exc)

    def delete_vm(self):
        try:
            vm = self.need_vm()
            if any(entry[0] == vm for entry in self.boot_processes.values()):
                raise ValueError("Wait for the launcher to record the VM process exit before deleting")
            target, identity = core.deletion_target(vm, self.path)
            if yes(self, f"Permanently delete VM {target.name}?\n\nVM directory: {target}\n\n"
                   "This permanently deletes the entire VM directory, including its disk images, "
                   "configuration, notes, and logs. Launcher history and saved preferences for this VM "
                   "will also be removed. Files outside the directory are not removed; do not delete "
                   "a VM whose files are needed by another VM. This cannot be undone.\n\n"
                   "Continue with permanent deletion?"):
                self.job("Delete VM", lambda: core.delete_vm(target, self.path, identity))
        except Exception as exc:
            error(self, exc)

    def edit_inventory_cell(self, row, column):
        if column == 2:
            self.target_os()

    def target_os(self):
        try:
            vm = self.need_vm()
            current = (lineage.read(vm) or {}).get("target_os400_release") or "Unknown"
            choices = ["Unknown", "V1R1", "V1R2", "V1R3", "V2R1", "V2R2", "V2R3",
                       "V3R1", "V3R2", "V3R6", "V3R7", "V4R1", "V4R2", "V4R3", "V4R4", "V4R5",
                       "V5R1", "V5R2", "V5R3", "V5R4"]
            if current not in choices:
                choices.append(current)
            value, ok = QInputDialog.getItem(self, "Target OS/400 — " + vm.name,
                "Target release (metadata only; not verified installed). Select or type a release:",
                choices, choices.index(current), True)
            if ok:
                lineage.set_target_release(vm, value)
                self.refresh()
        except Exception as exc:
            error(self, exc)

    def notes(self):
        try:
            vm = self.need_vm(allow_shutdown=True)
            record = lineage.read(vm) or {}
            dialog = Form(self, "VM notes")
            dialog.resize(800, 600)
            editor = viewer()
            editor.setReadOnly(False)
            editor.setPlainText(record.get("notes", ""))
            dialog.form.addRow(QLabel("Preservation / experiment notes"))
            dialog.form.addRow(editor)
            editor.setFocus()
            if dialog.run():
                data = lineage.ensure(vm)
                data["notes"] = editor.toPlainText()
                lineage.write(vm, data)
                self.details()
        except Exception as exc:
            error(self, exc)

    def log(self):
        try:
            vm = self.need_vm(allow_shutdown=True)
            self.tabs.setCurrentWidget(self.logs_page)
            self.live_logs.set_vm(vm)
        except Exception as exc:
            error(self, exc)

    def media_visible(self):
        return self.media_window is not None or self.tabs.currentWidget() == self.media_page

    def removable_media(self):
        self.tabs.setCurrentWidget(self.media_page)
        if self.media_window is not None:
            self.media_window.raise_()
            self.media_window.activateWindow()
        self.media_tab_changed()

    def media_tab_changed(self, *_):
        if self.media_visible() and self.media_panel.vm:
            self.media_panel.ensure_library()
            self.poll_media()

    def popout_media(self):
        if self.media_window is not None:
            self.media_window.close()
            return
        window = QDialog(self)
        window.setWindowTitle("Solstice Media Manager")
        window.resize(940, 690)
        layout = QVBoxLayout(window)
        self.media_window = window
        self.media_panel.popout.setText("Return to Media tab")
        layout.addWidget(self.media_panel)
        window.finished.connect(self.restore_media)
        window.show()
        self.media_tab_changed()

    def restore_media(self, *_):
        window = self.media_window
        if window is None:
            return
        self.media_window = None
        self.media_layout.addWidget(self.media_panel)
        self.media_panel.popout.setText("Larger window…")
        self.media_panel.show()
        window.deleteLater()

    def poll_media(self):
        vm = self.media_panel.vm
        if (self.media_closing or not self.media_visible() or not vm or self.worker or self.media_worker
                or self.shutdown_pending(vm)):
            return
        settings_path = self.path
        self.media_request = (vm, self.media_generation)
        self.media_worker = Worker(lambda: media.live_drives(core.load_settings(settings_path), vm), self)
        self.media_worker.finished.connect(self.media_finished)
        self.media_worker.start()

    def media_finished(self):
        worker = self.media_worker
        worker.wait()
        result, failure = worker.result, worker.failure
        worker.deleteLater()
        self.media_worker = None
        if self.media_closing:
            self.close()
            return
        if (self.worker or self.shutdown_pending(self.media_panel.vm)
                or self.media_request != (self.media_panel.vm, self.media_generation)):
            return
        self.media_panel.status = result
        if failure:
            self.media_panel.notice.setText("Status unavailable: " + failure)
        self.media_panel.show_status()

    def show_qa_packs(self):
        if self.qa_workspace is None:
            self.qa_workspace = QAWorkspace(self, sys.modules[__name__])
        self.qa_workspace.show_workspace()

    def manage_remote_vms(self):
        try:
            settings = core.load_settings(self.path)
            profiles = settings.get("remote_hosts", {})
            if not profiles:
                raise ValueError("Add a destination under Remote Hosts first")
            names = sorted(profiles)
            name = names[0]
            if len(names) > 1:
                name, ok = QInputDialog.getItem(self, "Remote VMs", "Remote host", names, 0, False)
                if not ok:
                    return
            profile = remote_hosts.HostProfile.from_record(name, profiles[name])
            RemoteVMDialog(self, profile, settings).exec()
        except Exception as exc:
            error(self, exc)

    def manage_remote_hosts(self):
        try:
            d = RemoteHostsDialog(self, core.load_settings(self.path))
            if d.exec() != QDialog.DialogCode.Accepted or not d.changed():
                return
            settings = core.load_settings(self.path)
            d.apply_to(settings)
            core.save_settings(self.path, settings)
            self.refresh()
        except Exception as exc:
            error(self, exc)

    def manage_builds(self):
        try:
            d = BuildsDialog(self, core.load_settings(self.path))
            if d.exec() != QDialog.DialogCode.Accepted or not d.changed():
                return
            settings = core.load_settings(self.path)
            d.apply_to(settings)
            core.save_settings(self.path, settings)
            self.refresh()
        except Exception as exc:
            error(self, exc)

    def configure(self):
        try:
            settings = core.load_settings(self.path)
            d = Form(self, "Application settings")
            d.resize(780, 560)
            tabs = QTabWidget(d)
            d.form.addRow(tabs)

            def tab(label):
                page = QWidget()
                form = QFormLayout(page)
                form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
                form.setVerticalSpacing(12)
                scroll = QScrollArea(d)
                scroll.setWidgetResizable(True)
                scroll.setWidget(page)
                tabs.addTab(scroll, label)
                return form

            general = tab("General")
            emulator = tab("Emulator")
            console_form = tab("Console / Terminal")
            monitoring = tab("Monitoring")
            preferences = tab("Preferences")

            def row(form, label, widget):
                form.addRow(label, widget)
                return widget

            guided = QPushButton("Run setup wizard…")
            guided.clicked.connect(lambda: d.done(2))
            guided.setEnabled(not self.shutdown_workers)
            general.addRow(guided)
            field, vmroot = file_field(d, settings["vm_root"], True)
            general.addRow("VM root", field)
            field, mediaroot = file_field(d, settings["media_root"], True)
            general.addRow("Media root", field)
            field, exe = file_field(d, settings["solstice"])
            emulator.addRow("Default / fallback executable", field)
            follow = row(emulator, "", checked("Use managed upstream main as default", updater.supported() and settings["follow_upstream"]))
            follow.setEnabled(updater.supported())
            update_on = row(emulator, "", checked("Automatically update Solstice at startup", settings["auto_update"]))
            update_on.setEnabled(updater.supported())
            console = ConsoleSettings(settings, d)
            console_form.addRow(console)
            confirm_ipl = row(preferences, "", checked("Confirm before starting IPL", settings.get("confirm_ipl", True)))
            confirm_ipl.setToolTip("Show the final command confirmation. Health checks and warnings are always retained.")
            prompt_values = dict(settings.get("dialog_prompts", {}))
            prompts = QPushButton("Dialog preferences…")
            def edit_prompts():
                dialog = DialogPreferences(d, prompt_values)
                if dialog.run():
                    prompt_values.update(dialog.values())
            prompts.clicked.connect(edit_prompts)
            preferences.addRow(prompts)
            panel_values = core.control_panel_settings(settings)
            panel_controls = {}
            preferences.addRow(QLabel("<b>Control Panel</b>"))
            for key, label in (
                ("launch_graphical", "Launch external graphical control panel at IPL"),
                ("auto_attach", "Automatically attach embedded control panel"),
                ("switch_after_ipl", "Switch to Control Panel tab after IPL"),
            ):
                panel_controls[key] = row(preferences, "", checked(label, panel_values[key]))
            panel_controls["launch_graphical"].setToolTip("Older builds may keep their native default.")
            panel_controls["auto_attach"].setToolTip("Attach when the Control Panel tab is open and the VM is running.")
            preview_on = row(monitoring, "", checked("Show live console preview for running VMs", self.preview_enabled()))
            preview_seconds = row(monitoring, "Preview interval (seconds)", spin(5, 120, self.preview_interval()))
            activity_on = row(monitoring, "", checked("Enable live VM process monitoring", self.activity_enabled()))
            activity_on.setEnabled(activity.supported())
            activity_interval = row(monitoring, "Process sample interval (seconds)", spin(1, 30, self.activity_int("interval", 2, 1, 30)))
            activity_history = row(monitoring, "Activity history (minutes)", spin(1, 60, self.activity_int("history", 300, 60, 3600) // 60))
            metric_row = QWidget()
            metric_layout = QHBoxLayout(metric_row)
            metric_layout.setContentsMargins(0, 0, 0, 0)
            metric_options = {}
            for key, label in (("cpu", "CPU"), ("memory", "Memory"), ("io", "Disk I/O")):
                metric_options[key] = checked(label, self.activity_metric(key))
                metric_layout.addWidget(metric_options[key])
            monitoring.addRow("Host metrics", metric_row)
            def update_activity_controls(enabled):
                for control in (activity_interval, activity_history, metric_row):
                    control.setEnabled(enabled and activity.supported())
            activity_on.toggled.connect(update_activity_controls)
            update_activity_controls(activity_on.isChecked())
            result = d.exec()
            if result == 2:
                wizard = SetupWizard(self.path, self)
                if wizard.exec() == QDialog.DialogCode.Accepted:
                    self.refresh()
                    if wizard.build_requested():
                        self.start_setup_build()
                return
            if result != QDialog.DialogCode.Accepted:
                return
            if self.shutdown_workers and any(
                    Path(widget.text()).expanduser().resolve() != Path(settings[key]).expanduser().resolve()
                    for widget, key in ((vmroot, "vm_root"), (mediaroot, "media_root"))):
                raise ValueError("VM and media roots cannot change during an active guest shutdown.")
            for field in (vmroot, mediaroot):
                if not Path(field.text()).expanduser().is_dir():
                    raise ValueError("Directory not found: " + field.text())
            if not follow.isChecked() and not core.is_executable(exe.text()):
                raise ValueError("Default executable not found")
            if exe.text() and not core.is_executable(exe.text()):
                raise ValueError("Fallback executable not found")
            terminal_values, tterm_values, profiles = console.configuration()
            settings["tterm"] = tterm_values
            settings["terminal_profiles"] = profiles
            settings["plain_telnet"] = console.plain_configuration()
            settings["control_panel"] = {key: field.isChecked() for key, field in panel_controls.items()}
            settings.update(vm_root=str(Path(vmroot.text()).expanduser().resolve()),
                            media_root=str(Path(mediaroot.text()).expanduser().resolve()),
                            solstice=exe.text(), follow_upstream=follow.isChecked(), auto_update=update_on.isChecked(), confirm_ipl=confirm_ipl.isChecked(), dialog_prompts=prompt_values, terminal=terminal_values)
            core.save_settings(self.path, settings)
            self.appearance_prefs.setValue("preview/enabled", preview_on.isChecked())
            self.appearance_prefs.setValue("preview/seconds", preview_seconds.value())
            self.appearance_prefs.setValue("activity/enabled", activity_on.isChecked())
            self.appearance_prefs.setValue("activity/interval", activity_interval.value())
            self.appearance_prefs.setValue("activity/history", activity_history.value() * 60)
            for key, option in metric_options.items():
                self.appearance_prefs.setValue("activity/" + key, option.isChecked())
            self.appearance_prefs.sync()
            self.configure_activity_timer()
            self.preview_timer.setInterval(self.preview_interval() * 1000)
            self.refresh()
        except Exception as exc:
            error(self, exc)

    def closeEvent(self, event):
        if self.update_worker is not None:
            event.ignore()
            self.update_status.setToolTip("Update active; close after it completes.")
            return
        if self.worker:
            event.ignore()
            QMessageBox.information(self, "Operation active", "Wait for the active management operation to finish before closing. Running guests are independent.")
        elif self.shutdown_workers:
            event.ignore()
            self.statusBar().showMessage("Guest shutdown monitoring is active; close after its result is known.")
        elif not self.printer_output.can_close():
            event.ignore()
            self.statusBar().showMessage("Printer refresh active; close after it finishes.")
        elif self.qa_workspace is not None and not self.qa_workspace.close_manager():
            event.ignore()
        else:
            if self.media_worker is not None:
                self.media_closing = True
                self.media_timer.stop()
                event.ignore()
                return
            self.media_timer.stop()
            if self.media_window is not None:
                self.media_window.close()
            if self.preview_worker is not None:
                self.preview_closing = True
                self.preview_timer.stop()
                event.ignore()
                return
            self.preview_timer.stop()
            self.native_panel.close()
            self.activity_timer.stop()
            self.update_timer.stop()
            if self.update_log_dialog is not None:
                self.update_log_dialog.close()
            self.build_panel.close()
            self.activity.clear()
            self.appearance_prefs.setValue(self.window_pref_prefix + "geometry", self.saveGeometry())
            self.appearance_prefs.setValue(self.window_pref_prefix + "splitter", self.split.saveState())
            self.appearance_prefs.setValue(self.window_pref_prefix + "overview_splitter", self.overview_page.saveState())
            self.appearance_prefs.sync()
            event.accept()


def main():
    parser = argparse.ArgumentParser(description="Solstice VM Manager desktop interface")
    parser.add_argument("--config", type=Path, default=core.default_settings_path())
    parser.add_argument("--setup", action="store_true", help="Run the guided configuration wizard")
    # Compatibility for existing desktop launch shortcuts; there is only one layout.
    parser.add_argument("--ui-v2", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    # Stable ID for X11 window grouping and Wayland desktop-file matching.
    if sys.platform == "darwin":
        QApplication.setApplicationDisplayName(mac_identity.APP_NAME)
    app = QApplication(["solstice-vm-manager"])
    app.setApplicationName("solstice-vm-manager")
    app.setApplicationDisplayName("Solstice VM Manager")
    app.setDesktopFileName("solstice-vm-manager")
    app.setWindowIcon(QIcon(str(Path(__file__).resolve().with_name("solstice-manager.svg"))))
    mac_identity.apply_icon(Path(__file__).resolve().with_name("solstice-manager.icns"))
    path = args.config.expanduser()
    build_after_setup = False
    if args.setup or setup_needed(path):
        try:
            wizard = SetupWizard(path)
            if wizard.exec() != QDialog.DialogCode.Accepted:
                return 0
            build_after_setup = wizard.build_requested()
        except (OSError, ValueError) as exc:
            error(None, exc)
            return 1
    window = Manager(path)
    window.show()
    QTimer.singleShot(0, window.start_setup_build if build_after_setup else window.update_upstream)
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
