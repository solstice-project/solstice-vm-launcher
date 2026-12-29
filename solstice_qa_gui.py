"""The desktop QA Packs workspace."""
from datetime import datetime
from pathlib import Path
import re
import shlex
import time

from PySide6.QtCore import QByteArray, QRect, QSize, Qt, QTimer, QUrl
from PySide6.QtGui import (
    QColor, QDesktopServices, QPainter, QSyntaxHighlighter, QTextCharFormat, QTextCursor,
)
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QDialog, QFileDialog, QFormLayout, QHBoxLayout,
    QHeaderView, QInputDialog, QLabel, QLineEdit, QMessageBox, QPlainTextEdit, QPushButton,
    QScrollArea, QSpinBox, QSplitter, QTabWidget, QTableWidget, QTableWidgetItem,
    QVBoxLayout, QWidget,
)

import solstice_appearance as appearance
import solstice_launcher as core
import solstice_qa as qa
import solstice_qa_pack as pack

ROLE = Qt.ItemDataRole.UserRole


def button(text, callback, layout):
    control = QPushButton(text)
    control.clicked.connect(callback)
    layout.addWidget(control)
    return control


def label(text=""):
    widget = QLabel(text)
    widget.setTextFormat(Qt.TextFormat.PlainText)
    widget.setWordWrap(True)
    return widget


def table(*headers):
    widget = QTableWidget(0, len(headers))
    widget.setHorizontalHeaderLabels(headers)
    widget.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
    widget.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
    widget.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
    widget.setAlternatingRowColors(True)
    widget.verticalHeader().hide()
    widget.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
    widget.horizontalHeader().setStretchLastSection(True)
    widget.setSortingEnabled(True)
    return widget


def fill(widget, rows, selected=None):
    widget.blockSignals(True)
    sorting = widget.isSortingEnabled()
    widget.setSortingEnabled(False)
    widget.setRowCount(0)
    for i, (key, values) in enumerate(rows):
        widget.insertRow(i)
        for j, value in enumerate(values):
            item = QTableWidgetItem(str(value))
            item.setToolTip(str(value))
            if j == 0:
                item.setData(ROLE, key)
            widget.setItem(i, j, item)
    widget.setSortingEnabled(sorting)
    if selected is not None:
        for i in range(widget.rowCount()):
            if widget.item(i, 0).data(ROLE) == selected:
                widget.selectRow(i)
                break
    widget.blockSignals(False)


def selection(widget):
    items = widget.selectedItems()
    return widget.item(items[0].row(), 0).data(ROLE) if items else None


def text_view(text=""):
    view = QPlainTextEdit(text)
    view.setReadOnly(True)
    view.setFont(appearance.fixed_font())
    view.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
    return view


class Gutter(QWidget):
    def __init__(self, editor):
        super().__init__(editor)
        self.editor = editor

    def sizeHint(self):
        return QSize(self.editor.gutter_width(), 0)

    def paintEvent(self, event):
        editor = self.editor
        palette = editor.palette()
        painter = QPainter(self)
        painter.fillRect(event.rect(), palette.alternateBase())
        painter.setPen(palette.color(palette.ColorRole.Text))
        block = editor.firstVisibleBlock()
        while block.isValid():
            top = round(editor.blockBoundingGeometry(block).translated(editor.contentOffset()).top())
            if top > event.rect().bottom():
                break
            height = round(editor.blockBoundingRect(block).height())
            if block.isVisible() and top + height >= event.rect().top():
                painter.drawText(0, top, self.width() - 6, height,
                                 Qt.AlignmentFlag.AlignRight, str(block.blockNumber() + 1))
            block = block.next()


class Editor(QPlainTextEdit):
    def __init__(self):
        super().__init__()
        self.setFont(appearance.fixed_font())
        self.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self.gutter = Gutter(self)
        self.blockCountChanged.connect(self.update_margin)
        self.updateRequest.connect(self.update_gutter)
        self.update_margin()

    def gutter_width(self):
        return 14 + self.fontMetrics().horizontalAdvance("9") * len(str(self.blockCount()))

    def update_margin(self):
        self.setViewportMargins(self.gutter_width(), 0, 0, 0)

    def update_gutter(self, rect, dy):
        if dy:
            self.gutter.scroll(0, dy)
        else:
            self.gutter.update(0, rect.y(), self.gutter.width(), rect.height())
        if rect.contains(self.viewport().rect()):
            self.update_margin()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        contents = self.contentsRect()
        self.gutter.setGeometry(QRect(contents.left(), contents.top(), self.gutter_width(), contents.height()))

    def find_text(self, query):
        if query and not self.find(query):
            self.moveCursor(QTextCursor.MoveOperation.Start)
            return self.find(query)
        return bool(query)

    def go_to(self, line):
        block = self.document().findBlockByNumber(line - 1)
        if block.isValid():
            cursor = QTextCursor(block)
            cursor.select(QTextCursor.SelectionType.LineUnderCursor)
            self.setTextCursor(cursor)
            self.centerCursor()
            self.setFocus()


class PackHighlighter(QSyntaxHighlighter):
    KEYWORDS = set(("release media machine chassis drives clock grace let on wait phase from boot start "
                    "diskette budget stall fail step every end keep expect panel key field fill at sleep "
                    "stop load eject built continue standby").split())

    def __init__(self, editor, theme):
        super().__init__(editor.document())
        self.set_theme(theme)

    def set_theme(self, theme):
        self.formats = {}
        for kind, color in (("word", theme.accent), ("text", theme.warning), ("comment", theme.muted)):
            form = QTextCharFormat()
            form.setForeground(QColor(color))
            self.formats[kind] = form
        self.rehighlight()

    def highlightBlock(self, line):
        try:
            tokens, comment = pack.tokenize(line)
        except ValueError:
            return
        for token in tokens:
            if token.kind == "text" or token.kind == "word" and token.value in self.KEYWORDS:
                self.highlight_span(line, token.start, token.end, self.formats[token.kind])
        if comment < len(line):
            self.highlight_span(line, comment, len(line), self.formats["comment"])

    def highlight_span(self, line, start, end, form):
        # Qt offsets are UTF-16 code units, Python offsets are code points.
        self.setFormat(len(line[:start].encode("utf-16-le")) // 2,
                       len(line[start:end].encode("utf-16-le")) // 2, form)


def overview(info):
    lines = []
    if info.release:
        lines.append(f"Release  {info.release}")
    if info.description:
        lines.extend(["", info.description])
    if info.machine:
        lines.extend(["", "Machine", shlex.join(info.machine)])
    if info.chassis or info.settings:
        lines.extend(f"{table}.{key} = {value}" for table, key, value, _ in info.chassis)
        lines.extend(info.settings)
    if info.media:
        lines.extend(["", "Media"])
        lines.extend(f"  {m.name}   {m.location}" for m in info.media)
    if info.displays:
        lines.append("Displays  " + ", ".join(f"{name} at {address}" for name, address in info.displays))
    for phase in info.phases:
        lines.extend(["", f"Phase {phase.number}  {phase.title}  ·  line {phase.line}"])
        for heading, value in (
            ("Boot", phase.boot), ("Budget", phase.budget), ("Stall", phase.stall),
            ("From retained state", phase.from_state), ("End", phase.end), ("Keep", phase.keep),
        ):
            if value:
                lines.append(f"  {heading}  {value}")
        lines.extend(f"  Step {number}  {goal}  ·  line {line}"
                     for number, (line, goal) in enumerate(phase.steps, 1))
    return "\n".join(lines)


def phase_report(result):
    if result is None:
        return ""
    provenance = result.provenance()
    text = [str(result.path), f"{result.outcome.capitalize()} · "
            f"{provenance['release'] or 'Unknown release'} · {provenance['build_version'] or 'Unknown build'}"]
    for phase in result.phases:
        text.extend(["", f"Phase {phase.get('phase', '?')} · {phase.get('title', '')} · {phase.get('verdict', 'Unknown')}"])
        for key in ("failure", "refused", "exit", "stop", "kept"):
            if phase.get(key):
                text.append(f"  {key.capitalize()}  {phase[key]}")
        if phase.get("failure_line"):
            text.append(f"  Pack line {phase['failure_line']}")
        if phase.get("wall_s") is not None:
            text.append(f"  Wall time  {phase['wall_s']} s")
        expectations = phase.get("expectations")
        if isinstance(expectations, list):
            text.extend(f"  Expectation at line {e.get('line', '?')}  {e.get('finding', '')}"
                        for e in expectations if isinstance(e, dict) and e.get("met") is False)
    return "\n".join(text)


class Workspace(QDialog):
    """Modeless workspace. The manager and its VM selection remain independent."""

    def __init__(self, manager, widgets):
        super().__init__(manager)
        self.manager = manager
        # Pass the shared widget module from the manager to avoid a second
        # module instance when solstice_gui.py is executed as a script.
        self.widgets = widgets
        self.state = qa.state_dir(manager.path)
        self.pref_path = self.state / "preferences.json"
        self.prefs = qa.read_json(self.pref_path)
        self.preferences = manager.appearance_prefs
        self.worker = self.scanner = self.history_worker = None
        self.packs = []
        self.current = None
        self.disk_source = self.initial_editor_text = ""
        self.metadata = pack.Metadata()
        self.capabilities = None
        self.build_paths = {}
        self.need_probe = False
        self.result_list = []
        self.active_job = None
        self.pending_id = ""
        self.pending_since = 0.0
        self.prepared = None
        self.next_id = qa.job_id()
        self.current_log = None
        self.last_history = None
        self.event_path = None
        self.progress = qa.Progress()
        self.tail = qa.Tail()
        self.event_tail = qa.Tail()
        self.closing = False
        self.setWindowTitle("QA Packs · Solstice VM Manager")
        self.resize(1160, 800)
        layout = QVBoxLayout(self)
        self.tabs = QTabWidget()
        layout.addWidget(self.tabs, 1)
        self.library_tab()
        self.configure_tab()
        self.live_tab()
        self.history_tab()
        self.message = label()
        layout.addWidget(self.message)
        self.set_theme(manager.theme)
        geometry = self.preferences.value("qa/geometry")
        splitter = self.preferences.value("qa/library-splitter")
        if isinstance(geometry, QByteArray):
            self.restoreGeometry(geometry)
        if isinstance(splitter, QByteArray):
            self.library_split.restoreState(splitter)
        self.scan_timer = QTimer(self, interval=10000)
        self.scan_timer.timeout.connect(self.scan_if_visible)
        self.scan_timer.start()
        self.tick = QTimer(self, interval=350)
        self.tick.timeout.connect(self.poll)
        self.tick.start()
        self.poll_count = 0
        self.draft_timer = QTimer(self, singleShot=True, interval=300)
        self.draft_timer.timeout.connect(self.refresh_metadata)
        self.runner_probe_timer = QTimer(self, singleShot=True, interval=400)
        self.runner_probe_timer.timeout.connect(self.runner_changed)

    def library_tab(self):
        page = QWidget()
        self.tabs.addTab(page, "Library")
        layout = QVBoxLayout(page)
        toolbar = QHBoxLayout()
        layout.addLayout(toolbar)
        self.search = QLineEdit(self.prefs.get("search", ""))
        self.search.setPlaceholderText("Search name, release, model, description…")
        toolbar.addWidget(self.search, 1)
        self.origin = QComboBox()
        self.origin.addItems(["All packs", "Upstream", "User"])
        self.origin.setCurrentText(self.prefs.get("origin", "All packs"))
        toolbar.addWidget(self.origin)
        button("Pack folders…", self.pack_folders, toolbar)
        button("Import pack…", self.import_pack, toolbar)
        button("Refresh", self.scan, toolbar)
        self.library_split = QSplitter(Qt.Orientation.Vertical)
        layout.addWidget(self.library_split, 1)
        self.inventory = table("Pack", "Release", "Machine", "Origin", "Path")
        self.inventory.setColumnWidth(0, 260)
        self.inventory.sortByColumn(0, Qt.SortOrder.AscendingOrder)
        self.library_split.addWidget(self.inventory)
        details = QWidget()
        detail_layout = QVBoxLayout(details)
        detail_layout.setContentsMargins(0, 0, 0, 0)
        controls = QHBoxLayout()
        detail_layout.addLayout(controls)
        self.source_label = label("Select a pack")
        controls.addWidget(self.source_label, 1)
        self.save_button = button("Save", self.save, controls)
        self.copy_button = button("Save As…", self.save_as, controls)
        self.check_button = button("Validate", self.validate, controls)
        self.detail_tabs = QTabWidget()
        detail_layout.addWidget(self.detail_tabs, 1)
        self.overview = text_view()
        self.overview.setLineWrapMode(QPlainTextEdit.LineWrapMode.WidgetWidth)
        self.detail_tabs.addTab(self.overview, "Overview")
        edit = QWidget()
        edit_layout = QVBoxLayout(edit)
        find = QHBoxLayout()
        self.find_query = QLineEdit()
        self.find_query.setPlaceholderText("Find in source…")
        find.addWidget(self.find_query, 1)
        button("Find next", self.find_next, find)
        edit_layout.addLayout(find)
        self.editor = Editor()
        self.editor.setReadOnly(True)
        edit_layout.addWidget(self.editor, 1)
        self.detail_tabs.addTab(edit, "Source")
        validation = QWidget()
        validation_layout = QVBoxLayout(validation)
        self.validation = text_view()
        validation_layout.addWidget(self.validation, 1)
        bar = QHBoxLayout()
        self.error_line = button("Go to error line", self.goto_error, bar)
        self.error_line.setEnabled(False)
        bar.addStretch(1)
        validation_layout.addLayout(bar)
        self.detail_tabs.addTab(validation, "Validation")
        self.library_split.addWidget(details)
        self.library_split.setSizes([210, 520])
        self.inventory.itemSelectionChanged.connect(self.select_pack)
        self.search.textChanged.connect(self.filter_changed)
        self.origin.currentTextChanged.connect(self.filter_changed)
        self.find_query.returnPressed.connect(self.find_next)
        self.editor.document().modificationChanged.connect(self.update_buttons)
        self.editor.textChanged.connect(self.draft_changed)

    def configure_tab(self):
        pane = QWidget()
        self.tabs.addTab(pane, "Run setup")
        outer = QVBoxLayout(pane)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        outer.addWidget(scroll, 1)
        page = QWidget()
        scroll.setWidget(page)
        layout = QVBoxLayout(page)
        self.setup_pack = label("Select a pack in the library.")
        layout.addWidget(self.setup_pack)
        form = QFormLayout()
        layout.addLayout(form)
        self.build = QComboBox()
        form.addRow("Emulator build", self.build)
        runner_row, self.runner = self.widgets.file_field(self, "")
        form.addRow("QA runner override", runner_row)
        self.runner.setPlaceholderText("Use solstice-qa beside the registered emulator")
        self.runner_status = label()
        form.addRow("Executable status", self.runner_status)
        media_row, self.media_root = self.widgets.file_field(
            self, self.prefs.get("media_root", self.manager.settings["media_root"]), directory=True)
        self.media_root.setPlaceholderText("Local directory or HTTP(S) base URL")
        form.addRow("Media root", media_row)
        self.media_table = table("Name", "Original pack location", "Resolved source", "Status")
        self.media_table.setMinimumHeight(145)
        self.media_table.setColumnWidth(1, 260)
        self.media_table.setColumnWidth(2, 350)
        layout.addWidget(self.media_table)
        controls = QHBoxLayout()
        self.map_button = button("Map selected…", self.map_media, controls)
        self.reset_mapping = button("Clear mapping", self.clear_mapping, controls)
        controls.addStretch(1)
        layout.addLayout(controls)
        layout.addWidget(label("Advanced run settings"))
        advanced = QFormLayout()
        layout.addLayout(advanced)
        result_row, self.result_root = self.widgets.file_field(
            self, self.prefs.get("result_root", str(self.state / "results")), directory=True)
        advanced.addRow("Results directory", result_row)
        self.phase_field = QLineEdit(self.prefs.get("phases", ""))
        self.phase_field.setPlaceholderText("All phases")
        advanced.addRow("Phase numbers, comma-separated", self.phase_field)
        retained_row, self.retained = self.widgets.file_field(self, self.prefs.get("retained", ""), directory=True)
        advanced.addRow("Retained-state input directory", retained_row)
        self.repeat = QSpinBox()
        self.repeat.setRange(1, 2**31 - 1)
        self.repeat.setValue(self.prefs.get("repeat", 1))
        advanced.addRow("Repeat count", self.repeat)
        self.isolate = QCheckBox("Use the runner's private network")
        self.isolate.setChecked(self.prefs.get("isolate", False))
        advanced.addRow("Network isolation", self.isolate)
        self.keep = QCheckBox("Preserve the resulting VM and kept disks")
        self.keep.setChecked(self.prefs.get("keep", True))
        advanced.addRow("Retention", self.keep)
        self.option_status = label()
        advanced.addRow("", self.option_status)
        layout.addWidget(label("Command"))
        self.command = text_view()
        self.command.setMaximumHeight(74)
        layout.addWidget(self.command)
        actions = QHBoxLayout()
        button("Copy command", self.copy_command, actions)
        actions.addStretch(1)
        self.start_button = button("Validate and start…", self.prepare_run, actions)
        layout.addLayout(actions)
        layout.addStretch(1)
        self.build.currentTextChanged.connect(self.build_changed)
        self.runner.editingFinished.connect(self.runner_changed)
        self.runner.textChanged.connect(self.runner_edited)
        self.runner.setClearButtonEnabled(True)
        self.media_table.itemSelectionChanged.connect(self.update_buttons)
        self.media_table.itemDoubleClicked.connect(self.map_media)
        for field in (self.media_root, self.result_root, self.phase_field, self.retained):
            field.textChanged.connect(self.options_changed)
            field.editingFinished.connect(self.save_preferences)
        for signal in (self.repeat.valueChanged, self.isolate.toggled, self.keep.toggled):
            signal.connect(self.options_committed)

    def live_tab(self):
        page = QWidget()
        self.tabs.addTab(page, "Live run")
        layout = QVBoxLayout(page)
        controls = QHBoxLayout()
        self.live_status = label("No run selected")
        controls.addWidget(self.live_status, 1)
        self.cancel_button = button("Cancel run…", self.cancel, controls)
        layout.addLayout(controls)
        self.live_phase = label()
        self.live_step = label()
        self.live_event = label()
        for widget in (self.live_phase, self.live_step, self.live_event):
            layout.addWidget(widget)
        split = QSplitter(Qt.Orientation.Vertical)
        layout.addWidget(split, 1)
        self.live_details = text_view()
        self.live_details.setLineWrapMode(QPlainTextEdit.LineWrapMode.WidgetWidth)
        self.live_log = text_view()
        self.live_log.document().setMaximumBlockCount(1500)
        split.addWidget(self.live_details)
        split.addWidget(self.live_log)
        split.setSizes([140, 600])

    def history_tab(self):
        page = QWidget()
        self.tabs.addTab(page, "Run history")
        layout = QVBoxLayout(page)
        tools = QHBoxLayout()
        layout.addLayout(tools)
        self.history_search = QLineEdit()
        self.history_search.setPlaceholderText("Search pack, build, outcome, run ID…")
        tools.addWidget(self.history_search, 1)
        button("Add results folder…", self.add_results, tools)
        button("Refresh", self.scan_history, tools)
        self.history = table("Run", "Pack", "Build", "State", "Started")
        self.history.setColumnWidth(0, 230)
        self.history.setColumnWidth(1, 230)
        self.history.sortByColumn(4, Qt.SortOrder.DescendingOrder)
        split = QSplitter(Qt.Orientation.Vertical)
        layout.addWidget(split, 1)
        split.addWidget(self.history)
        detail = QWidget()
        details = QVBoxLayout(detail)
        details.setContentsMargins(0, 0, 0, 0)
        run_actions = QHBoxLayout()
        self.watch_button = button("View runner output", self.watch_job, run_actions)
        self.import_button = button("Import retained VM…", self.import_retained, run_actions)
        self.compare_button = button("Compare…", self.compare, run_actions)
        self.folder_button = button("Open result folder", self.open_result_folder, run_actions)
        details.addLayout(run_actions)
        report_controls = QHBoxLayout()
        self.artifacts = QComboBox()
        report_controls.addWidget(self.artifacts, 1)
        self.preview_button = button("Preview", self.preview_artifact, report_controls)
        self.open_button = button("Open in default app", self.open_artifact, report_controls)
        details.addLayout(report_controls)
        self.report = text_view()
        self.report.setLineWrapMode(QPlainTextEdit.LineWrapMode.WidgetWidth)
        details.addWidget(self.report, 1)
        split.addWidget(detail)
        split.setSizes([240, 490])
        self.history_search.textChanged.connect(self.render_history)
        self.history.itemSelectionChanged.connect(self.select_history)
        self.artifacts.currentIndexChanged.connect(self.update_buttons)

    def set_theme(self, theme):
        if not hasattr(self, "highlighter"):
            self.highlighter = PackHighlighter(self.editor, theme)
            self.log_highlighter = appearance.LogHighlighter(self.live_log.document())
        else:
            self.highlighter.set_theme(theme)
        self.log_highlighter.set_theme(theme)

    def show_workspace(self):
        self.show()
        self.raise_()
        self.activateWindow()
        self.reload_builds()
        self.scan()
        self.scan_history()
        self.poll()

    def scan_if_visible(self):
        if self.isVisible():
            self.scan()

    def closeEvent(self, event):
        self.save_preferences()
        self.store_layout()
        event.accept()  # A modeless close hides the workspace and keeps the draft and monitor.

    def store_layout(self):
        self.preferences.setValue("qa/geometry", self.saveGeometry())
        self.preferences.setValue("qa/library-splitter", self.library_split.saveState())
        self.preferences.sync()

    def close_manager(self):
        if self.worker or self.active_job or self.pending_id:
            QMessageBox.information(self, "QA operation active",
                                    "Open QA Packs to monitor the run or request cancellation. "
                                    "Wait for the runner to stop and file its reports before closing the manager.")
            return False
        if not self.closing and not self.confirm_discard():
            return False
        self.closing = True
        if self.scanner or self.history_worker:
            return False
        self.save_preferences()
        self.store_layout()
        self.tick.stop()
        self.scan_timer.stop()
        self.draft_timer.stop()
        self.runner_probe_timer.stop()
        return True

    def note(self, message):
        self.message.setText(message)

    def show_error(self, exc):
        self.note(str(exc))
        self.widgets.error(self, exc)

    def save_preferences(self):
        self.prefs.update(
            search=self.search.text(), origin=self.origin.currentText(),
            build=self.build.currentText(), media_root=self.media_root.text(),
            result_root=self.result_root.text(), phases=self.phase_field.text(),
            retained=self.retained.text(), repeat=self.repeat.value(), isolate=self.isolate.isChecked(),
            keep=self.keep.isChecked(),
        )
        try:
            qa.write_json(self.pref_path, self.prefs)
        except OSError as exc:
            self.note(f"Could not save QA preferences: {exc}")

    def filter_changed(self):
        self.save_preferences()
        self.render_packs()

    def reload_builds(self):
        settings = core.load_settings(self.manager.path)
        builds = {"Default": settings["solstice"], **settings.get("builds", {})}
        if builds == self.build_paths:
            return
        name = self.build.currentText() or self.prefs.get("build", "Default")
        self.build_paths = builds
        self.build.blockSignals(True)
        self.build.clear()
        self.build.addItems(["Default", *sorted(set(builds) - {"Default"})])
        if name in builds:
            self.build.setCurrentText(name)
        self.build.blockSignals(False)
        self.build_changed()

    def build_changed(self):
        self.runner.blockSignals(True)
        self.runner.setText(self.prefs.get("runners", {}).get(self.build.currentText(), ""))
        self.runner.blockSignals(False)
        self.save_preferences()
        self.request_probe()

    def runner_edited(self):
        self.capabilities = None
        self.runner_status.setText("Checking runner after editing…")
        self.runner_probe_timer.start()
        self.update_command()

    def runner_changed(self):
        self.runner_probe_timer.stop()
        overrides = self.prefs.setdefault("runners", {})
        actual = self.runner.text().strip()
        if actual != overrides.get(self.build.currentText(), "") or self.capabilities is None:
            overrides[self.build.currentText()] = actual
            self.save_preferences()
            self.request_probe()

    def request_probe(self):
        self.capabilities = None
        self.runner_status.setText("Checking emulator and QA runner…")
        self.update_command()
        if self.worker:
            self.need_probe = True
            return
        self.need_probe = False
        name = self.build.currentText()
        override = self.runner.text().strip()
        build = self.build_paths.get(name, "")
        exe = qa.executable(build) or build
        runner = qa.runner_for(exe, override)
        self.task(lambda: qa.probe(exe, runner), lambda result: self.set_capabilities(name, override, result))

    def set_capabilities(self, build, override, capabilities):
        if (build, override) != (self.build.currentText(), self.runner.text().strip()):
            return
        self.capabilities = capabilities
        self.runner_status.setText(
            f"Emulator · {capabilities.emulator or 'No executable'} · {capabilities.emulator_version}\n"
            f"QA runner · {capabilities.runner or 'No executable'} · {capabilities.runner_version}"
            + (f"\n{capabilities.error}" if capabilities.error else ""))
        unsupported = sorted(qa.OPTIONS - capabilities.options)
        self.option_status.setText("Unavailable options on this runner: " + ", ".join(
            "--" + flag for flag in unsupported) if unsupported else "")
        for flag, widget in (("phases", self.phase_field), ("from", self.retained), ("repeat", self.repeat),
                             ("isolate", self.isolate), ("keep", self.keep)):
            widget.setToolTip("" if flag in capabilities.options else f"Selected runner does not advertise --{flag}")
        self.update_command()

    def scan(self):
        if self.scanner or self.closing:
            return
        executables = tuple(self.build_paths.values())
        directories = tuple(self.prefs.get("pack_dirs", []))
        imported = tuple(self.prefs.get("imported_packs", []))
        self.scanner = self.widgets.Worker(lambda: pack.discover_packs(executables, directories, imported), self)
        self.scanner.finished.connect(self.scan_finished)
        self.scanner.start()

    def scan_finished(self):
        self.scanner.wait()
        result, failure = self.scanner.result, self.scanner.failure
        self.scanner.deleteLater()
        self.scanner = None
        if self.closing:
            self.resume_close()
            return
        if failure:
            self.note(failure)
            return
        previous = self.current
        self.packs = result
        self.render_packs()
        if previous:
            updated = next((p for p in self.packs if p.path == previous.path), None)
            if updated and not self.editor.document().isModified():
                try:
                    current_source = pack.read_pack(updated.path)
                    if current_source != self.disk_source or updated.upstream != previous.upstream:
                        self.load_pack(updated)
                except (OSError, ValueError) as exc:
                    self.note(str(exc))
            elif updated is None:
                self.note("The open pack disappeared from the inventory. Use Save As to preserve its source.")
        elif self.prefs.get("selected_pack") and selection(self.inventory):
            self.select_pack()

    def resume_close(self):
        if not self.scanner and not self.history_worker:
            self.manager.close()

    def render_packs(self):
        query = self.search.text().casefold().split()
        origin = self.origin.currentText()
        rows = []
        for p in self.packs:
            kind = "Upstream" if p.upstream else "User"
            if origin not in ("All packs", kind):
                continue
            meta = p.metadata or pack.Metadata()
            machine = self.machine_label(meta)
            record = (p.path.name, meta.release, machine, kind, str(p.path))
            text = (" ".join(record) + " " + meta.description + " " + " ".join(meta.machine)).casefold()
            if all(term in text for term in query):
                rows.append((str(p.path), record))
        fill(self.inventory, rows, str(self.current.path) if self.current else self.prefs.get("selected_pack"))
        self.update_buttons()

    @staticmethod
    def machine_label(info):
        flags = dict(zip(info.machine, info.machine[1:]))
        fields = (flags.get("--model"), flags.get("--feature"), flags.get("--hardware-model"),
                  flags.get("--main-store", "") + " MB" if "--main-store" in flags else "")
        return " · ".join(filter(None, fields))

    def select_pack(self):
        chosen = selection(self.inventory)
        previous = str(self.current.path) if self.current else None
        if not chosen or chosen == previous:
            return
        if not self.confirm_discard():
            self.render_packs()
            return
        found = next((p for p in self.packs if str(p.path) == chosen), None)
        if found:
            self.load_pack(found)

    def load_pack(self, chosen):
        if hasattr(self, "draft_timer"):
            self.draft_timer.stop()
        self.current = chosen
        try:
            source = pack.read_pack(chosen.path)
            self.source_label.setText(f"{chosen.path.name} · " + ("Upstream · read only" if chosen.upstream else "User pack"))
            self.editor.setReadOnly(chosen.upstream)
        except (OSError, ValueError) as exc:
            source = ""
            self.editor.setReadOnly(True)
            self.source_label.setText(str(exc))
        self.disk_source = source
        self.editor.setPlainText(source)
        self.initial_editor_text = self.editor.document().toRawText().replace("\u2029", "\n")
        self.editor.document().setModified(False)
        self.validation.clear()
        self.error_line.setEnabled(False)
        self.prefs["selected_pack"] = str(chosen.path)
        self.save_preferences()
        self.refresh_metadata()

    def current_source(self):
        text = self.editor.document().toRawText().replace("\u2029", "\n")
        if text == self.initial_editor_text:
            return self.disk_source
        if "\r\n" in self.disk_source and "\n" not in self.disk_source.replace("\r\n", ""):
            return text.replace("\n", "\r\n")
        return text

    def confirm_discard(self):
        if not self.editor.document().isModified():
            return True
        answer = QMessageBox.question(self, "Unsaved QA pack", "Discard changes to the open pack?",
                                      QMessageBox.StandardButton.Discard | QMessageBox.StandardButton.Cancel,
                                      QMessageBox.StandardButton.Cancel)
        return answer == QMessageBox.StandardButton.Discard

    def draft_changed(self):
        if hasattr(self, "draft_timer"):
            self.draft_timer.start()
        if self.editor.document().isModified():
            self.note("Source has unsaved changes. Validate or start a run using the draft, or save it first.")

    def refresh_metadata(self):
        self.metadata = pack.inspect(self.current_source())
        self.overview.setPlainText(overview(self.metadata))
        self.setup_pack.setText(f"{self.current.path.name} · {self.metadata.release or 'Unknown release'}"
                                if self.current else "Select a pack in the library.")
        self.render_media()
        self.update_command()

    def find_next(self):
        if self.find_query.text() and not self.editor.find_text(self.find_query.text()):
            self.note("No matching source text.")

    def goto_error(self):
        match = re.search(r"\bline (\d+)\b", self.validation.toPlainText())
        if match:
            self.detail_tabs.setCurrentIndex(1)
            self.editor.go_to(int(match[1]))

    def remember_pack(self, path):
        imported = self.prefs.setdefault("imported_packs", [])
        if str(path) not in imported:
            imported.append(str(path))
        self.load_pack(pack.Pack(path, False, None))
        self.scan()

    def pack_folders(self):
        dialog = self.widgets.Form(self, "Additional QA pack folders")
        dialog.resize(720, 340)
        folders = QPlainTextEdit("\n".join(self.prefs.get("pack_dirs", [])))
        dialog.row("One directory per line", folders)
        browse = QPushButton("Add folder…")
        def add():
            selected = QFileDialog.getExistingDirectory(dialog, "Add a pack folder", str(Path.home()))
            if selected:
                folders.appendPlainText(selected)
        browse.clicked.connect(add)
        dialog.row("", browse)
        if dialog.run():
            self.prefs["pack_dirs"] = list(dict.fromkeys(
                str(Path(line.strip()).expanduser().resolve())
                for line in folders.toPlainText().splitlines() if line.strip()))
            self.save_preferences()
            self.scan()

    def import_pack(self):
        target, _ = QFileDialog.getOpenFileName(self, "Import a custom QA pack", "", "QA packs (*.pack)")
        if not target or not self.confirm_discard():
            return
        try:
            path = Path(target).resolve()
            pack.read_pack(path)
            upstream = (pack.Pack(path, True, None) if self.upstream_path(Path(target)) else None)
            if upstream:
                self.load_pack(upstream)
            else:
                self.remember_pack(path)
        except (OSError, ValueError) as exc:
            self.show_error(exc)

    def upstream_path(self, path):
        for executable in self.build_paths.values():
            root = pack.checkout_for(executable)
            if root:
                directory = (root / "qa" / "packs").resolve()
                if path.absolute().is_relative_to(directory) or path.resolve().is_relative_to(directory):
                    return True
        for known in self.packs:
            if known.upstream and path.exists() and known.path.exists() and known.path.samefile(path):
                return True
        return False

    def save(self):
        if not self.current or self.current.upstream or self.editor.isReadOnly():
            return
        try:
            if self.upstream_path(self.current.path):
                raise ValueError("Use Save As to edit a copy of an upstream pack.")
            if pack.read_pack(self.current.path) != self.disk_source:
                raise ValueError("The source changed on disk. Use Save As to keep your draft.")
            source = self.current_source()
            pack.copy_pack(source, self.current.path, overwrite=True)
            self.disk_source = source
            self.initial_editor_text = self.editor.document().toRawText().replace("\u2029", "\n")
            self.editor.document().setModified(False)
            self.refresh_metadata()
            self.scan()
            self.note("Pack saved.")
        except (OSError, ValueError) as exc:
            self.show_error(exc)

    def save_as(self):
        if not self.current:
            return
        default = self.state / "packs" / self.current.path.name
        try:
            default.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            target, _ = QFileDialog.getSaveFileName(self, "Save an editable QA pack", str(default),
                                                    "QA packs (*.pack)")
            if not target:
                return
            path = Path(target)
            if path.suffix != ".pack":
                path = path.with_name(path.name + ".pack")
            if self.upstream_path(path):
                raise ValueError("Choose a destination outside upstream pack directories.")
            # The file dialog confirms replacement of the exact selected path.
            pack.copy_pack(self.current_source(), path, overwrite=path.exists() and str(path) == target)
            self.remember_pack(path.resolve())
        except (OSError, ValueError) as exc:
            self.show_error(exc)

    def validate(self):
        if self.worker or not self.current or not self.capabilities or not self.capabilities.check:
            return
        selected = self.current
        source, runner = self.current_source(), self.capabilities.runner
        def complete(result):
            if self.current == selected and self.current_source() == source:
                self.validation_done(result)
            else:
                self.note("Validation finished for the previous draft. Validate the current source again.")
        self.task(lambda: qa.native_check(runner, source), complete)

    def validation_done(self, result):
        code, output = result
        self.validation.setPlainText(output or f"Runner exit status {code}")
        self.error_line.setEnabled(bool(code and re.search(r"\bline \d+", output)))
        self.detail_tabs.setCurrentIndex(2)
        self.note("Native validation passed." if not code else "Native validation failed.")

    def mappings(self):
        if not self.current:
            return {}
        record = self.prefs.get("mappings", {}).get(str(self.current.path), {})
        return {m.name: saved["source"] for m in self.metadata.media
                if (saved := record.get(m.name)) and saved.get("declared") == m.location}

    def render_media(self):
        mappings = self.mappings()
        root = self.media_root.text().strip()
        rows = []
        for medium in self.metadata.media:
            value, status = pack.resolve_medium(medium, mappings, root)
            if medium.name in mappings:
                status += " · mapped"
            rows.append((medium.name, (medium.name, medium.location, value, status)))
        fill(self.media_table, rows, selection(self.media_table))
        self.update_buttons()

    def selected_medium(self):
        name = selection(self.media_table)
        return next((m for m in self.metadata.media if m.name == name and m.span is not None), None)

    def map_media(self, *_):
        medium = self.selected_medium()
        if not medium or not self.current:
            return
        dialog = self.widgets.Form(self, "Map installation media")
        dialog.resize(740, 175)
        dialog.row("Declared medium", label(f"{medium.name} · {medium.location}"))
        value, _ = pack.resolve_medium(medium, self.mappings(), self.media_root.text().strip())
        kind = pack.media_kind(medium.location)
        settings = dict(self.manager.settings)
        local_root = self.media_root.text().strip()
        if local_root and not pack.is_url(local_root):
            settings["media_root"] = local_root
        if kind in ("Tape", "Optical"):
            row, source = self.widgets.library_field(dialog, settings, kind, value)
        else:
            row, source = self.widgets.file_field(dialog, value, start_dir=settings["media_root"])
        source.setPlaceholderText("Absolute file path or HTTP(S) URL")
        dialog.row("Media source", row)
        if dialog.run() and source.text().strip():
            record = self.prefs.setdefault("mappings", {}).setdefault(str(self.current.path), {})
            record[medium.name] = {"declared": medium.location, "source": source.text().strip()}
            self.save_preferences()
            self.render_media()

    def clear_mapping(self):
        medium = self.selected_medium()
        if medium:
            self.prefs.get("mappings", {}).get(str(self.current.path), {}).pop(medium.name, None)
            self.save_preferences()
            self.render_media()

    def options_changed(self):
        self.render_media()
        self.update_command()

    def options_committed(self):
        self.options_changed()
        self.save_preferences()

    def request(self):
        if not self.current or not self.capabilities or not self.result_root.text().strip():
            raise ValueError("Choose a pack, emulator, QA runner and results directory.")
        raw = self.phase_field.text().strip()
        if raw and not re.fullmatch(r"[0-9]+(?:\s*,\s*[0-9]+)*", raw):
            raise ValueError("Enter phase numbers separated by commas.")
        phases = tuple(dict.fromkeys(int(value) for value in raw.split(","))) if raw else ()
        retained = self.retained.text().strip()
        return qa.Request(self.state, self.next_id, self.current.path, self.current_source(),
                          self.mappings(), self.media_root.text().strip(),
                          Path(self.result_root.text().strip()).expanduser().resolve(),
                          self.capabilities, self.build.currentText(), phases,
                          Path(retained).expanduser().resolve() if retained else None,
                          self.isolate.isChecked(), self.keep.isChecked(), self.repeat.value())

    def update_command(self):
        try:
            request = self.request()
            self.command.setPlainText(request.command_text() if not request.capabilities.error else "")
        except (OSError, ValueError):
            self.command.clear()
        self.update_buttons()

    def copy_command(self):
        QApplication.clipboard().setText(self.command.toPlainText())

    def prepare_run(self):
        if self.worker or self.active_job or self.pending_id or self.prepared:
            return
        try:
            self.refresh_metadata()
            request = self.request()
            if not request.keep and not self.widgets.yes(self, "This run will remove its own machine and kept disks when it finishes. Continue?"):
                return
            if not self.widgets.yes(self, f"Run this QA pack on a new machine? A pack can send console and panel commands. "
                                         f"Review any custom pack before running it.\n\n{request.command_text()}"):
                return
            self.save_preferences()
            self.prepared = request
            self.note("Validating the pack and preparing private media…")
            self.task(lambda: qa.prepare(request), self.prepared_run, self.preparation_failed)
        except (OSError, ValueError) as exc:
            self.show_error(exc)

    def preparation_failed(self, exc):
        self.prepared = None
        self.next_id = qa.job_id()
        self.validation_done((2, str(exc)))
        self.show_error(exc)
        self.update_command()

    def prepared_run(self, output):
        request = self.prepared
        self.prepared = None
        self.next_id = qa.job_id()
        self.pending_id = request.id
        self.pending_since = time.monotonic()
        self.tabs.setCurrentIndex(2)
        self.note("Starting the native QA runner…")
        self.validation.setPlainText(output)
        self.update_command()
        self.task(lambda: qa.launch_prepared(request), self.launched, self.launch_failed)

    def launch_failed(self, exc):
        self.pending_id = ""
        self.show_error(exc)

    def launched(self, job_id):
        self.note(f"QA job {job_id} handed to the runner supervisor.")
        self.poll()
        self.scan_history()

    def task(self, work, done, failed=None):
        if self.worker:
            return
        self.worker = self.widgets.Worker(work, self)
        self.worker.finished.connect(lambda: self.finish_task(done, failed or self.show_error))
        self.worker.start()
        self.update_buttons()

    def finish_task(self, done, failed):
        self.worker.wait()
        result, failure = self.worker.result, self.worker.failure
        self.worker.deleteLater()
        self.worker = None
        if failure is None:
            done(result)
        else:
            failed(failure)
        if self.need_probe and self.worker is None:
            self.request_probe()
        self.update_buttons()

    def poll(self):
        self.poll_count += 1
        if self.poll_count % 6 == 1 or self.pending_id or self.active_job:
            # Follow the durable pointer, without rereading every historical
            # summary on the GUI thread. History has its own scan worker.
            latest = qa.latest_job(self.state)
            was_active = self.active_job
            self.active_job = latest if latest and latest.active else None
            if self.pending_id:
                if latest and latest.id == self.pending_id and latest.status:
                    self.pending_id = ""
                    self.set_log_job(latest.id)
                elif not self.worker and time.monotonic() - self.pending_since > 10:
                    self.set_log_job(self.pending_id)
                    self.pending_id = ""
                    self.note("The QA supervisor did not report its startup. Check runner output in Run history.")
            elif self.active_job and (was_active is None or self.current_log is None):
                self.set_log_job(self.active_job.id)
            if was_active and not self.active_job:
                self.note(f"QA run {was_active.id} finished. Reports are available in Run history.")
                self.scan_history()
            if self.poll_count % 18 == 1 and self.isVisible():
                self.scan_history()
        if self.current_log:
            current = qa.load_job(self.state / "jobs" / self.current_log)
            if current:
                self.update_live(current)
        self.update_buttons()

    def set_log_job(self, job_id):
        if self.current_log == job_id:
            return
        self.current_log = job_id
        self.tail = qa.Tail()
        self.event_path = None
        self.event_tail = qa.Tail()
        self.progress = qa.Progress()
        self.live_log.clear()

    def update_live(self, job):
        lines = self.tail.read(job.path / "runner.log", 48 * 1024,
                               finished=bool(job.status.get("finished")))
        for line in lines:
            self.progress.feed(line)
        if lines:
            self.live_log.appendPlainText("\n".join(lines))
        status = job.state.capitalize()
        try:
            start = datetime.fromisoformat(job.manifest["started"])
            finish = datetime.fromisoformat(job.status["finished"]) if job.status.get("finished") else datetime.now().astimezone()
            elapsed = max(0, int((finish - start).total_seconds()))
            hours, rest = divmod(elapsed, 3600)
            minutes, seconds = divmod(rest, 60)
            status += f" · {hours:02}:{minutes:02}:{seconds:02} elapsed"
        except (KeyError, TypeError, ValueError):
            pass
        if "exit_code" in job.status:
            status += f" · exit {job.status['exit_code']}"
        prefix = f"{self.progress.iteration} · " if self.progress.iteration else ""
        self.live_status.setText(f"{job.id} · {prefix}{status}")
        self.live_phase.setText(f"Phase  {self.progress.phase or 'Waiting for runner output'}")
        self.live_step.setText(f"Latest reported step  {self.progress.step or '—'}")
        self.read_live_src(job)
        self.live_event.setText(f"SRC  {self.progress.src or '—'}    Media  {self.progress.media or '—'}")
        detail = "\n".join([*(f"Phase {n} · {text}" for n, text in self.progress.outcomes.items()),
                             *self.progress.screen, job.status.get("error", "")]).strip()
        if self.live_details.toPlainText() != detail:
            self.live_details.setPlainText(detail)

    def read_live_src(self, job):
        if not self.progress.run_directory:
            return
        run = Path(self.progress.run_directory)
        root = Path(job.manifest["results"])
        if run.parent != root or run.is_symlink():
            return
        try:
            path = (run / "machine" / "sessions" / "current" / "events.jsonl").resolve()
            if not path.is_relative_to(run) or not path.is_file():
                return
            if path != self.event_path:
                self.event_path, self.event_tail = path, qa.Tail()
                # Only follow recent events when joining a long-running session.
                self.event_tail.offset = max(0, path.stat().st_size - 24 * 1024)
                self.event_tail.skipping = self.event_tail.offset != 0
        except (OSError, RuntimeError):
            return
        for line in self.event_tail.read(path, 24 * 1024):
            src = qa.event_src(line)
            if src:
                self.progress.src = src

    def cancel(self):
        job = self.active_job
        if not job or job.id != self.current_log or job.state == "cancelling":
            return
        if self.widgets.yes(self, "Interrupt the QA installation? The runner will stop the emulator and file any available reports."):
            try:
                job.cancel()
                self.note("Cancellation requested. Waiting for the runner to finish.")
            except (OSError, ValueError) as exc:
                self.show_error(exc)

    def add_results(self):
        selected = QFileDialog.getExistingDirectory(self, "Add a run directory or results root",
                                                    self.result_root.text())
        if selected:
            roots = self.prefs.setdefault("external_results", [])
            if selected not in roots:
                roots.append(selected)
                self.save_preferences()
            self.scan_history()

    def scan_history(self):
        if self.history_worker or self.closing:
            return
        roots = list(self.prefs.get("external_results", []))
        if self.result_root.text().strip():
            roots.append(self.result_root.text().strip())
        def load():
            jobs = qa.jobs(self.state)
            return jobs, qa.results(jobs, roots)
        self.history_worker = self.widgets.Worker(load, self)
        self.history_worker.finished.connect(self.history_finished)
        self.history_worker.start()

    def history_finished(self):
        self.history_worker.wait()
        loaded, failure = self.history_worker.result, self.history_worker.failure
        self.history_worker.deleteLater()
        self.history_worker = None
        if self.closing:
            self.resume_close()
            return
        if failure:
            self.note(failure)
            return
        job_list, self.result_list = loaded
        self.history_jobs = {job.id: job for job in job_list}
        self.render_history()

    def render_history(self):
        selected = selection(self.history)
        query = self.history_search.text().casefold().split()
        rows = []
        for job in getattr(self, "history_jobs", {}).values():
            m = job.manifest
            rows.append(("job:" + job.id, (job.id, Path(m.get("pack", "")).name,
                                          m.get("build", ""), job.state, m.get("started", ""))))
        for result in self.result_list:
            p = result.provenance()
            rows.append((str(result.path), (result.path.name, Path(p["pack"]).name, p["build_version"] or "",
                                            result.outcome, p["started"] or "")))
        fill(self.history, [(key, row) for key, row in rows
                            if all(term in " ".join(row).casefold() for term in query)], selected)
        self.select_history()

    def history_selection(self):
        key = selection(self.history)
        if not key:
            return None, None
        if key.startswith("job:"):
            return getattr(self, "history_jobs", {}).get(key[4:]), None
        result = next((r for r in self.result_list if str(r.path) == key), None)
        return (result.job, result) if result else (None, None)

    def select_history(self):
        job, result = self.history_selection()
        if result:
            text = phase_report(result)
            paths = result.artifacts()
        elif job:
            text = f"{job.id} · {job.state.capitalize()}\n{job.manifest.get('pack', '')}\n" + (
                "\n" + shlex.join(job.manifest["command"]) if job.manifest.get("command") else "")
            paths = [p for p in (job.path / "runner.log",) if p.is_file()]
        else:
            text, paths = "", []
        identity = (selection(self.history), text, paths)
        if self.last_history != identity:
            self.last_history = identity
            old_path = self.artifacts.currentData()
            self.artifacts.blockSignals(True)
            self.artifacts.clear()
            for path in paths:
                display = str(path.relative_to(result.path)) if result and path.is_relative_to(result.path) else path.name
                self.artifacts.addItem(display, str(path))
            if (index := self.artifacts.findData(old_path)) >= 0:
                self.artifacts.setCurrentIndex(index)
            self.artifacts.blockSignals(False)
            self.report.setPlainText(text)
        self.update_buttons()

    def watch_job(self):
        job, _ = self.history_selection()
        if job:
            self.set_log_job(job.id)
            self.tabs.setCurrentIndex(2)
            self.poll()

    def open_result_folder(self):
        job, result = self.history_selection()
        if result or job:
            path = result.path if result else Path(job.manifest["results"])
            self.open_path(path)

    def open_path(self, path):
        if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(path))):
            self.show_error(f"Could not open {path}")

    def open_artifact(self):
        path = self.artifacts.currentData()
        if path:
            self.open_path(path)

    def preview_artifact(self):
        path = self.artifacts.currentData()
        if not path:
            return
        try:
            self.report.setPlainText(qa.tail_text(Path(path)))
        except (OSError, ValueError) as exc:
            self.show_error(exc)

    def compare(self):
        _, primary = self.history_selection()
        if not primary:
            return
        others = [r for r in self.result_list if r.path != primary.path]
        labels = [f"{r.path} · {r.provenance()['build_version'] or 'Unknown build'} · {r.outcome}"
                  for r in others]
        selected, ok = QInputDialog.getItem(self, "Compare QA runs", "Compare with", labels, 0, False)
        if not ok or selected not in labels:
            return
        alternate = others[labels.index(selected)]
        dialog = QDialog(self)
        dialog.setWindowTitle("Compare QA run results")
        dialog.resize(1000, 650)
        layout = QVBoxLayout(dialog)
        split = QSplitter()
        split.addWidget(text_view(phase_report(primary)))
        split.addWidget(text_view(phase_report(alternate)))
        layout.addWidget(split)
        dialog.exec()

    def import_retained(self):
        _, result = self.history_selection()
        if self.manager.worker or not result or self.result_active(result):
            return
        candidates = result.retained
        if not candidates:
            return
        source = candidates[0]
        if len(candidates) > 1:
            choices = [str(p.relative_to(result.path)) for p in candidates]
            selected, ok = QInputDialog.getItem(self, "Choose retained VM", "Retained machine", choices, 0, False)
            if not ok:
                return
            source = result.path / selected
        self.manager.review_import(source, qa_provenance=result.provenance(source))

    def result_active(self, result):
        if result.job is None:
            return False
        job = qa.load_job(result.job.path)
        return bool(job and job.active)

    def update_buttons(self):
        writable = self.current and not self.editor.isReadOnly()
        self.save_button.setEnabled(bool(writable and self.editor.document().isModified()))
        self.copy_button.setEnabled(bool(self.current and not self.editor.document().isEmpty()))
        self.check_button.setEnabled(bool(self.current and self.capabilities and self.capabilities.check and not self.worker))
        self.start_button.setEnabled(bool(self.command.toPlainText() and not self.worker and not self.active_job
                                          and not self.pending_id and not self.prepared))
        medium = self.selected_medium()
        self.map_button.setEnabled(medium is not None)
        self.reset_mapping.setEnabled(bool(medium and medium.name in self.mappings()))
        self.cancel_button.setEnabled(bool(self.active_job and self.active_job.id == self.current_log
                                           and self.active_job.state in ("running", "starting")))
        job, result = self.history_selection()
        self.watch_button.setEnabled(job is not None)
        self.folder_button.setEnabled(job is not None or result is not None)
        self.compare_button.setEnabled(result is not None and len(self.result_list) > 1)
        self.import_button.setEnabled(bool(result and result.outcome != "running" and
                                           not self.result_active(result) and result.retained and not self.manager.worker))
        available = bool(self.artifacts.currentData())
        self.preview_button.setEnabled(available)
        self.open_button.setEnabled(available)
