"""A PTY and Qt display for Solstice's native attach-only panel client."""
import errno
import math
import os
from pathlib import Path
import shlex
import shutil
import struct
import subprocess
import sys

from PySide6.QtCore import QEvent, QProcess, QSize, QSocketNotifier, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QFontDatabase, QFontMetricsF, QPainter
from PySide6.QtWidgets import QApplication, QHBoxLayout, QLabel, QPushButton, QSpinBox, QVBoxLayout, QWidget

import solstice_launcher as core
import solstice_builds as builds
import solstice_media_manager as media

try:
    import pyte
except ImportError:
    pyte = None

if os.name == "posix":
    import fcntl
    import pty
    import termios


KEYS = {
    Qt.Key.Key_Up: b"\x1b[A", Qt.Key.Key_Down: b"\x1b[B",
    Qt.Key.Key_Right: b"\x1b[C", Qt.Key.Key_Left: b"\x1b[D",
    Qt.Key.Key_Home: b"\x1b[H", Qt.Key.Key_End: b"\x1b[F",
    Qt.Key.Key_PageUp: b"\x1b[5~", Qt.Key.Key_PageDown: b"\x1b[6~",
    Qt.Key.Key_Delete: b"\x1b[3~", Qt.Key.Key_Backspace: b"\x7f",
    Qt.Key.Key_Return: b"\r", Qt.Key.Key_Enter: b"\r",
    Qt.Key.Key_Escape: b"\x1b", Qt.Key.Key_Tab: b"\t",
    Qt.Key.Key_Backtab: b"\x1b[Z",
}
ANSI_COLORS = {
    "black": "#000000", "red": "#cd3131", "green": "#0dbc79", "brown": "#e5e510",
    "blue": "#2472c8", "magenta": "#bc3fbc", "cyan": "#11a8cd", "white": "#e5e5e5",
    "brightblack": "#666666", "brightred": "#f14c4c", "brightgreen": "#23d18b",
    "brightbrown": "#f5f543", "brightblue": "#3b8eea", "brightmagenta": "#d670d6",
    "brightcyan": "#29b8db", "brightwhite": "#ffffff",
}
# Popen creates a separate session. Set its controlling TTY in the child
# before exec, without a Python preexec_fn in the multithreaded Qt process.
ATTACH_TTY = "import fcntl, os, sys, termios; fcntl.ioctl(0, termios.TIOCSCTTY, 0); os.execv(sys.argv[1], sys.argv[1:])"


def panel_command(executable, vm):
    cfg = core.read_chassis(vm).get("machine", {})
    if cfg.get("model") == "S38" or cfg.get("image") == "s38":
        raise ValueError("The launcher panel is available for AS/400 machines.")
    executable = str(executable or "")
    if not core.is_executable(executable):
        raise ValueError("The Solstice executable associated with this VM is unavailable.")
    path = Path(shutil.which(executable) or executable).expanduser().resolve(strict=True)
    return [str(path), "panel", str(Path(vm).resolve())]


class TerminalView(QWidget):
    """Paint the cell grid maintained by pyte and forward terminal keystrokes."""

    input = Signal(bytes)
    size_changed = Signal(int, int)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.cols, self.rows = 80, 24
        self.screen = self.stream = None
        self.setAccessibleName("Native Solstice terminal")
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setMinimumSize(0, 0)
        self.set_point_size(11)

    def sizeHint(self):
        return QSize(640, 380)

    def set_point_size(self, size):
        font = QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont)
        font.setStyleHint(QFont.StyleHint.Monospace)
        font.setPointSize(size)
        self.setFont(font)
        metrics = QFontMetricsF(font)
        self.cell_width = max(1, math.ceil(metrics.horizontalAdvance("M")))
        self.cell_height = max(1, math.ceil(metrics.height()))
        self.baseline = math.ceil(metrics.ascent())
        self.measure()
        self.update()

    def measure(self):
        if not self.isVisible():
            return
        cols = max(2, (self.width() - 8) // self.cell_width)
        rows = max(2, (self.height() - 8) // self.cell_height)
        if (cols, rows) != (self.cols, self.rows):
            self.cols, self.rows = cols, rows
            if self.screen is not None:
                self.screen.resize(lines=rows, columns=cols)
            self.size_changed.emit(cols, rows)

    def showEvent(self, event):
        super().showEvent(event)
        self.measure()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.measure()

    def reset(self):
        self.screen = pyte.Screen(self.cols, self.rows)
        self.stream = pyte.ByteStream(self.screen)
        self.update()

    def feed(self, data):
        self.stream.feed(data)
        self.update()

    def clear(self):
        self.screen = self.stream = None
        self.update()

    def event(self, event):
        if event.type() == QEvent.Type.ShortcutOverride and (event.text() or event.key() in KEYS):
            event.accept()
            return True
        if event.type() == QEvent.Type.KeyPress and event.key() in (Qt.Key.Key_Tab, Qt.Key.Key_Backtab):
            # Tab completes media paths in the native panel.
            self.keyPressEvent(event)
            return True
        return super().event(event)

    def keyPressEvent(self, event):
        key = event.key()
        modifiers = event.modifiers()
        if modifiers & Qt.KeyboardModifier.ControlModifier and Qt.Key.Key_A <= key <= Qt.Key.Key_Z:
            data = bytes([key - Qt.Key.Key_A + 1])
        else:
            data = KEYS.get(key) or event.text().encode("utf-8")
        if data:
            self.input.emit(data)
            event.accept()
        else:
            super().keyPressEvent(event)

    def paintEvent(self, event):
        painter = QPainter(self)
        colors = {name: QColor(value) for name, value in ANSI_COLORS.items()}
        background = QColor("#080808")
        foreground = QColor("#d5e8eb")
        painter.fillRect(event.rect(), background)
        if self.screen is None:
            return

        def color(name, default):
            if name == "default":
                return default
            if name not in colors:
                value = QColor("#" + name)
                colors[name] = value if value.isValid() else default
            return colors[name]

        normal = self.font()
        bold = QFont(normal)
        bold.setBold(True)
        for row, line in self.screen.buffer.items():
            y = 4 + row * self.cell_height
            for col, char in line.items():
                x = 4 + col * self.cell_width
                fg, bg = color(char.fg, foreground), color(char.bg, background)
                if char.reverse:
                    fg, bg = bg, fg
                if bg != background:
                    painter.fillRect(x, y, self.cell_width, self.cell_height, bg)
                if char.data.strip():
                    painter.setPen(fg)
                    painter.setFont(bold if char.bold else normal)
                    painter.drawText(x, y + self.baseline, char.data)
        cursor = self.screen.cursor
        if not cursor.hidden and self.hasFocus():
            x = 4 + min(cursor.x, self.cols - 1) * self.cell_width
            y = 4 + cursor.y * self.cell_height
            painter.fillRect(x, y + self.cell_height - 2, self.cell_width, 2, foreground)


def set_terminal_size(fd, columns, rows):
    fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", rows, columns, 0, 0))


class PanelProcess:
    """Own only the attach client PID and its PTY master."""

    def __init__(self, command, columns, rows):
        master, slave = pty.openpty()
        env = {**os.environ, "TERM": "xterm-256color"}
        if not any("utf" in env.get(name, "").lower() for name in ("LC_ALL", "LC_CTYPE", "LANG")):
            env["LC_ALL"] = "C.UTF-8"
        try:
            set_terminal_size(slave, columns, rows)
            os.set_blocking(master, False)
            self.process = subprocess.Popen(
                [sys.executable, "-c", ATTACH_TTY, *command], stdin=slave, stdout=slave, stderr=slave,
                start_new_session=True, env=env,
            )
        except BaseException:
            os.close(master)
            raise
        finally:
            os.close(slave)
        self.master = master

    def close(self):
        # No keyboard commands or control-port requests are sent on detach.
        # Closing this independent PTY can signal only the attachment session.
        os.close(self.master)
        if self.process.poll() is None:
            try:
                self.process.wait(timeout=0.15)
            except subprocess.TimeoutExpired:
                self.process.terminate()
                try:
                    self.process.wait(timeout=0.2)
                except subprocess.TimeoutExpired:
                    self.process.kill()
                    self.process.wait()


class NativePanel(QWidget):
    def __init__(self, executable_for, prefs, parent=None):
        super().__init__(parent)
        self.executable_for = executable_for
        self.vm = None
        self.visible_context = False
        self.blocked = False
        self.auto_attach = True
        self.state = None
        self.session = None
        self.reader = self.writer = None
        self.pending_input = bytearray()
        self.command = None
        layout = QVBoxLayout(self)
        controls = QHBoxLayout()
        self.attach_button = QPushButton("Attach")
        self.detach_button = QPushButton("Detach Panel")
        self.window_button = QPushButton("Open Graphical Panel")
        self.hardware_button = QPushButton("Open Hardware Panel")
        self.hardware_button.setToolTip("Open the separate AS/400 system-unit panel from the VM's associated build.")
        self.font_size = QSpinBox()
        self.font_size.setRange(8, 28)
        self.font_size.setValue(prefs.value("native_panel/font_size", 11, type=int))
        self.font_size.setAccessibleName("Terminal font size")
        self.font_size.setSuffix(" pt")
        for item in (self.attach_button, self.detach_button, self.window_button, self.hardware_button):
            controls.addWidget(item)
        controls.addStretch()
        controls.addWidget(QLabel("Font size"))
        controls.addWidget(self.font_size)
        layout.addLayout(controls)
        self.status = QLabel()
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.terminal = TerminalView(self)
        self.terminal.set_point_size(self.font_size.value())
        layout.addWidget(self.terminal, 1)
        self.font_size.valueChanged.connect(self.terminal.set_point_size)
        self.font_size.valueChanged.connect(lambda value: prefs.setValue("native_panel/font_size", value))
        self.attach_button.clicked.connect(self.attach)
        self.detach_button.clicked.connect(self.open_external)
        self.window_button.clicked.connect(self.open_graphical)
        self.hardware_button.clicked.connect(self.open_hardware)
        self.terminal.size_changed.connect(self.resize_terminal)
        self.terminal.input.connect(self.write_input)
        self.timer = QTimer(self, interval=600)
        self.timer.timeout.connect(self.refresh)
        QApplication.instance().aboutToQuit.connect(self.close_session)
        self.set_state(None)

    def set_context(self, vm, visible, blocked=False, *, auto_attach=True):
        preference_changed = self.auto_attach != auto_attach
        self.auto_attach = auto_attach
        if (vm, visible, blocked) == (self.vm, self.visible_context, self.blocked):
            if preference_changed and visible and self.session is None:
                if self.state == "" and auto_attach:
                    self.attach()
                else:
                    self.set_state(self.availability() or "Select Attach to open the native panel.")
            return
        self.close_session()
        self.terminal.clear()
        self.vm, self.visible_context, self.blocked = vm, visible, blocked
        self.state = self.command = None
        if visible:
            self.refresh()
            self.timer.start()
        else:
            self.timer.stop()

    def availability(self):
        if self.vm is None:
            return "Select a virtual machine."
        if self.blocked:
            return "Panel access is paused during guest shutdown."
        if core.is_template(self.vm):
            return "Panel access is unavailable for protected templates."
        state = media.machine_state(self.vm)
        if state == "stopped":
            return ("VM is stopped. The panel will attach when the VM starts." if self.auto_attach
                    else "VM is stopped. Start it before attaching the panel.")
        if state != "running":
            return "The VM's running state could not be verified."
        return ""

    def set_state(self, message):
        self.status.setText(message or "Select a virtual machine.")
        can_open = self.state == ""
        self.attach_button.setEnabled(can_open and self.session is None and pyte is not None and os.name == "posix")
        self.detach_button.setEnabled(can_open)
        self.window_button.setEnabled(can_open)
        self.hardware_button.setEnabled(can_open)
        if can_open:
            try:
                machine = core.read_chassis(self.vm).get("machine", {})
                if machine.get("model") == "S38" or machine.get("image") == "s38":
                    self.hardware_button.setEnabled(False)
            except (OSError, ValueError):
                self.hardware_button.setEnabled(False)

    def refresh(self):
        state = self.availability()
        if state != self.state:
            self.close_session()
            self.terminal.clear()
            self.state = state
            self.command = None
            if state:
                self.set_state(state)
            elif self.auto_attach:
                self.attach()
            else:
                self.set_state("Select Attach to open the native panel.")
        elif self.session and self.session.process.poll() is not None:
            self.read_output()
            self.client_exited()

    def command_for_vm(self):
        if reason := self.availability():
            raise ValueError(reason)
        if self.command is None:
            self.command = panel_command(self.executable_for(self.vm), self.vm)
        return self.command

    def attach(self):
        if self.session is not None:
            return
        if pyte is None or os.name != "posix":
            reason = "Install the desktop requirements to embed the panel." if pyte is None else "Embedded panels require a POSIX terminal."
            self.set_state(reason + " Use the external panel options.")
            return
        try:
            argv = self.command_for_vm()
            self.terminal.reset()
            self.session = PanelProcess(argv, self.terminal.cols, self.terminal.rows)
            fd = self.session.master
            self.reader = QSocketNotifier(fd, QSocketNotifier.Type.Read, self)
            self.reader.activated.connect(self.read_output)
            self.writer = QSocketNotifier(fd, QSocketNotifier.Type.Write, self)
            self.writer.setEnabled(False)
            self.writer.activated.connect(self.flush_input)
            self.set_state(f"Attached to {self.vm.name}.")
            self.terminal.setFocus()
        except (OSError, ValueError) as exc:
            self.close_session()
            self.set_state(str(exc))

    def resize_terminal(self, cols, rows):
        if self.session:
            try:
                set_terminal_size(self.session.master, cols, rows)
            except OSError:
                self.client_exited()

    def read_output(self):
        if self.session is None:
            return
        # Bound work in one Qt event to keep the application responsive.
        for _ in range(4):
            try:
                data = os.read(self.session.master, 65536)
            except BlockingIOError:
                return
            except OSError as exc:
                if exc.errno != errno.EIO:
                    self.set_state(str(exc))
                data = b""
            if not data:
                self.client_exited()
                return
            self.terminal.feed(data)

    def client_exited(self):
        if self.session is None:
            return
        code = self.session.process.poll()
        self.close_session()
        reason = f"Panel exited with status {code}. See terminal output." if code else "Panel detached. Select Attach to reopen."
        self.set_state(reason)

    def write_input(self, data):
        if self.session is not None and len(self.pending_input) + len(data) <= 65536:
            self.pending_input.extend(data)
            self.flush_input()

    def flush_input(self):
        if self.session is None:
            return
        try:
            count = os.write(self.session.master, self.pending_input)
        except BlockingIOError:
            count = 0
        except OSError:
            self.client_exited()
            return
        del self.pending_input[:count]
        self.writer.setEnabled(bool(self.pending_input))

    def close_session(self):
        if self.session is None:
            return
        for notifier in (self.reader, self.writer):
            if notifier is not None:
                notifier.setEnabled(False)
                notifier.deleteLater()
        self.reader = self.writer = None
        session, self.session = self.session, None
        self.pending_input.clear()
        session.close()

    def open_external(self):
        try:
            command = self.command_for_vm()
            terminal = shutil.which("x-terminal-emulator") or shutil.which("xterm")
            if not terminal:
                QApplication.clipboard().setText(shlex.join(command))
                self.set_state("Native panel command copied. Run it in a terminal on this host.")
                return
            started, _ = QProcess.startDetached(terminal, ["-e", *command])
            if not started:
                raise OSError("Could not open the external terminal.")
            self.close_session()
            self.terminal.clear()
            self.set_state("Panel opened in an external terminal.")
        except (OSError, ValueError) as exc:
            self.set_state(str(exc))

    def open_graphical(self):
        try:
            executable, *args = self.command_for_vm()
            started, _ = QProcess.startDetached(executable, [*args, "--window"])
            if not started:
                raise OSError("Could not start the graphical Solstice panel.")
        except (OSError, ValueError) as exc:
            self.set_state(str(exc))

    def open_hardware(self):
        try:
            if reason := self.availability():
                raise ValueError(reason)
            # Re-read the machine and resolve the currently associated build at click time.
            executable, vm = builds.as400_panel_command(self.executable_for(self.vm), self.vm,
                                                        core.read_chassis(self.vm))
            started, _ = QProcess.startDetached(executable, [vm])
            if not started:
                raise OSError("Could not start the AS/400 hardware panel.")
            self.set_state("AS/400 hardware panel opened in a separate window.")
        except (OSError, ValueError) as exc:
            self.set_state(str(exc))

    def close(self):
        self.timer.stop()
        self.close_session()
        return super().close()
