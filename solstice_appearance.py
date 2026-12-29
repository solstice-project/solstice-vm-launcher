"""Presentation-only design tokens, vector icons, log highlighting and UI preferences."""
from pathlib import Path
import re
import solstice_src as src

from PySide6.QtCore import QByteArray, QSettings, Qt
from PySide6.QtGui import (
    QColor, QFontDatabase, QIcon, QPainter, QPalette, QPixmap,
    QSyntaxHighlighter, QTextCharFormat,
)
from PySide6.QtSvg import QSvgRenderer

TERMINAL_THEMES = ("IBM 5250 Color", "IBM 5250 Green", "IBM 5250 Amber")
THEMES = ("System", "Solstice Dark", "Solstice Light", "IBM Classic") + TERMINAL_THEMES

# background, surface, alternate, raised, text, muted, border, accent,
# selected, selected text, success, warning, danger
COLORS = {
    "Solstice Dark": ("#101720", "#182331", "#1d2a39", "#263749", "#e5edf6",
                      "#a5b5c7", "#394b60", "#7dbbff", "#28517a", "#ffffff",
                      "#63dba2", "#f0c477", "#ff9a9f"),
    "Solstice Light": ("#eef2f7", "#ffffff", "#f4f7fb", "#e7eef7", "#203149",
                       "#52657a", "#c7d3e1", "#245f9e", "#d4e5f9", "#142f52",
                       "#176b48", "#935600", "#a72432"),
    "IBM Classic": ("#dedbd1", "#f5f2ea", "#eae6db", "#d6d5cc", "#273538",
                    "#505e60", "#a9b0aa", "#325f70", "#c5d9dd", "#193741",
                    "#17643e", "#855100", "#9e2930"),
    # 5250-inspired semantic colors, not an emulation of DDS attributes.
    "IBM 5250 Color": ("#000000", "#000000", "#000000", "#07170c", "#49e76b",
                       "#82a88a", "#347b45", "#63dcf3", "#49e76b", "#000000",
                       "#ffffff", "#ffe35a", "#ff6565"),
    "IBM 5250 Green": ("#000000", "#000000", "#000000", "#07170c", "#49e76b",
                       "#82a88a", "#347b45", "#b0ffb7", "#49e76b", "#000000",
                       "#b0ffb7", "#b0ffb7", "#b0ffb7"),
    "IBM 5250 Amber": ("#000000", "#000000", "#000000", "#1b1003", "#ffb52e",
                       "#b69a65", "#916523", "#ffdb91", "#ffb52e", "#000000",
                       "#ffdb91", "#ffdb91", "#ffdb91"),
}

# Original simple line glyphs, rendered from SVG at two device pixel ratios.
GLYPHS = {
    "New": '<circle cx="12" cy="12" r="9"/><path d="M12 7v10M7 12h10"/>',
    "Import VM": '<path d="M3 12v8h18v-8M12 3v13m-5-5 5 5 5-5"/>',
    "IPL": '<path d="M8 5v14l12-7z"/>',
    "Repeat last IPL": '<path d="M20 7a9 9 0 0 0-15-1L3 9m0-5v5h5m3-1 6 4-6 4z"/>',
    "Shutdown": '<path d="M12 2v10M6 5a9 9 0 1 0 12 0"/>',
    "Force Stop": '<rect x="5" y="5" width="14" height="14" rx="2"/>',
    "Delete VM": '<path d="M3 6h18M9 6V3h6v3M6 6l1 15h10l1-15M10 10v7m4-7v7"/>',
    "Console": '<rect x="3" y="4" width="18" height="13" rx="2"/><path d="m7 8 3 3-3 3m6 0h4M9 21h6m-3-4v4"/>',
    "Hardware": '<rect x="6" y="6" width="12" height="12" rx="2"/><rect x="9" y="9" width="6" height="6"/><path d="M9 2v4m6-4v4M9 18v4m6-4v4M2 9h4m-4 6h4m12-6h4m-4 6h4"/>',
    "Rename VM": '<path d="M4 20h4L20 8l-4-4L4 16v4z"/><path d="m13 7 4 4"/>',
    "Clone": '<rect x="7" y="7" width="14" height="14" rx="2"/><path d="M17 7V5a2 2 0 0 0-2-2H5a2 2 0 0 0-2 2v10a2 2 0 0 0 2 2h2"/>',
    "Template": '<path d="m12 3 9 5-9 5-9-5zm-9 9 9 5 9-5M3 16l9 5 9-5"/>',
    "Archive / Restore": '<rect x="3" y="4" width="18" height="5" rx="1"/><path d="M5 9v11h14V9m-10 4h6"/>',
    "Tape": '<rect x="3" y="5" width="18" height="14" rx="2"/><circle cx="8" cy="12" r="3"/><circle cx="16" cy="12" r="3"/><path d="M8 15h8"/>',
    "Optical": '<circle cx="12" cy="12" r="9"/><circle cx="12" cy="12" r="2"/><path d="m14 10 4-4m-8 8-4 4"/>',
    "Target OS": '<rect x="3" y="4" width="18" height="16" rx="2"/><path d="M3 9h18m-14 4h4m-4 3h8"/>',
    "Notes": '<path d="M14 3H5v18h14v-9M8 8h3m-3 5h3m-3 4h7m-2-6 7-7 2 2-7 7-3 1z"/>',
    "Log": '<path d="M5 3h14v18H5zm3 5h8m-8 4h8m-8 4h5"/>',
    "Health": '<path d="M3 12h4l3-6 4 12 3-6h4"/><rect x="2" y="3" width="20" height="18" rx="3"/>',
    "Publish to Host": '<rect x="3" y="13" width="18" height="7" rx="2"/><path d="M12 15V3m-4 4 4-4 4 4M7 16.5h.01"/>',
    "Remote VMs": '<rect x="3" y="3" width="18" height="13" rx="2"/><path d="M8 21h8m-4-5v5M7 7l3 3-3 3m5 0h5"/>',
    "Remote Hosts": '<rect x="3" y="4" width="18" height="7" rx="2"/><rect x="3" y="13" width="18" height="7" rx="2"/><path d="M7 7.5h.01M7 16.5h.01M11 7.5h6M11 16.5h6"/>',
    "Host Network": '<rect x="9" y="3" width="6" height="6" rx="1"/><rect x="2" y="15" width="6" height="6" rx="1"/><rect x="16" y="15" width="6" height="6" rx="1"/><path d="M12 9v3M5 15v-3h14v3"/>',
    "Builds": '<circle cx="6" cy="5" r="2"/><circle cx="6" cy="19" r="2"/><circle cx="18" cy="5" r="2"/><path d="M6 7v10m12-10v2c0 4-4 5-12 5"/>',
    "QA Packs": '<rect x="5" y="4" width="14" height="17" rx="2"/><path d="M9 4V2h6v2M8 10l2 2 3-4m-5 8h8"/>',
    "Settings": '<circle cx="12" cy="12" r="4"/><path d="M12 2v4m0 12v4M2 12h4m12 0h4M5 5l3 3m8 8 3 3M5 19l3-3m8-8 3-3"/><circle cx="12" cy="12" r="9"/>',
    "Toolbar dropdown": '<path d="m6 9 6 6 6-6" stroke-width="2.5"/>',
    "Refresh": '<path d="M20 7a9 9 0 0 0-15-1L3 9m0-5v5h5m-4 8a9 9 0 0 0 15 1l2-3m0 5v-5h-5"/>',
    "state": '<circle cx="12" cy="12" r="5" fill="currentColor" stroke="none"/>',
}


def preferences(config_path):
    """Separate from shared VM/build JSON; a different --config gets its own UI."""
    path = Path(config_path).expanduser()
    return QSettings(str(path.with_name(path.stem + ".appearance.ini")),
                     QSettings.Format.IniFormat)


def selected_theme(prefs):
    value = prefs.value("appearance/theme", "System")
    return value if value in THEMES else "System"


def resolve_theme(name, app):
    if app.property("solsticeSystemDark") is None:
        app.setProperty("solsticeSystemDark",
                        app.palette().color(QPalette.ColorRole.Window).lightness() < 128)
    if name in COLORS:
        return name
    scheme = app.styleHints().colorScheme()
    if scheme == Qt.ColorScheme.Dark:
        return "Solstice Dark"
    if scheme == Qt.ColorScheme.Light:
        return "Solstice Light"
    # Qt/platform may report Unknown. Capture the original scheme once, not
    # the palette installed by our most recently selected explicit theme.
    return "Solstice Dark" if app.property("solsticeSystemDark") else "Solstice Light"


class Theme:
    def __init__(self, name):
        self.name = name
        (self.bg, self.surface, self.alt, self.raised, self.text, self.muted,
         self.border, self.accent, self.selected, self.selected_text,
         self.success, self.warning, self.danger) = COLORS[name]
        self.icons = {}
        self.terminal = name in TERMINAL_THEMES
        self.monochrome = name in TERMINAL_THEMES[1:]
        self.color5250 = name == "IBM 5250 Color"
        self.title = "#ffffff" if self.color5250 else self.accent
        self.blue = "#7395ff" if self.color5250 else self.text
        self.pink = "#ff78dd" if self.color5250 else self.text
        self.yellow = "#ffe35a" if self.color5250 else self.text
        self.field = self.title if self.color5250 else self.text

    def inventory_color(self, column, state):
        """Only the color 5250 theme overrides inventory text roles."""
        if not self.color5250:
            return None
        if column == 1:
            return {"running": self.success, "stopped": self.blue}.get(state, self.warning)
        # Inventory columns can grow independently of the theme.
        # Last IPL (8th column) is date metadata, like Date / source.
        return {0: self.text, 2: self.yellow, 3: self.accent,
                4: self.title, 5: self.blue, 6: self.muted,
                7: self.muted}.get(column, self.text)

    def action_color(self, name):
        if name in ("Force Stop", "Delete VM"):
            return self.danger
        if name == "Shutdown":
            return self.success
        if not self.color5250:
            return self.accent
        if name in ("New", "Import VM", "IPL", "Repeat last IPL", "Console"):
            return self.text
        if name == "Template":
            return self.pink
        if name in ("Clone", "Archive / Restore", "Tape"):
            return self.yellow
        if name in ("Log", "Health"):
            return self.warning
        if name in ("Builds", "QA Packs", "Settings", "Host Network", "Remote Hosts", "Remote VMs", "Publish to Host"):
            return self.blue
        return self.accent

    def icon(self, name, color=None):
        color = color or self.accent
        key = (name, color)
        if key not in self.icons:
            svg = ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" '
                   f'fill="none" stroke="{color}" stroke-width="1.7" '
                   'stroke-linecap="round" stroke-linejoin="round">'
                   + GLYPHS[name].replace("currentColor", color) + '</svg>')
            renderer = QSvgRenderer(QByteArray(svg.encode("utf-8")))
            icon = QIcon()
            for size in (18, 24, 28, 32):
                for ratio in (1, 2):
                    pixmap = QPixmap(size * ratio, size * ratio)
                    pixmap.fill(Qt.GlobalColor.transparent)
                    painter = QPainter(pixmap)
                    renderer.render(painter)
                    painter.end()
                    pixmap.setDevicePixelRatio(ratio)
                    icon.addPixmap(pixmap)
            self.icons[key] = icon
        return self.icons[key]

    def state_icon(self, state):
        color = self.success if state == "running" else self.muted if state == "stopped" else self.warning
        return self.icon("state", color)

    def palette(self):
        p = QPalette()
        role = QPalette.ColorRole
        for r, c in ((role.Window, self.bg), (role.WindowText, self.text),
                     (role.Base, self.surface), (role.AlternateBase, self.alt),
                     (role.Text, self.text), (role.Button, self.raised),
                     (role.ButtonText, self.text), (role.Highlight, self.selected),
                     (role.HighlightedText, self.selected_text), (role.ToolTipBase, self.surface),
                     (role.ToolTipText, self.text), (role.PlaceholderText, self.muted),
                     (role.Link, self.accent), (role.BrightText, self.danger)):
            p.setColor(r, QColor(c))
        for r in (role.WindowText, role.Text, role.ButtonText, role.PlaceholderText):
            p.setColor(QPalette.ColorGroup.Disabled, r, QColor(self.muted))
        return p

    def stylesheet(self):
        base = f"""
        QMainWindow, QDialog {{ background: {self.bg}; }}
        QLabel#brandTitle {{ font-size: 24px; font-weight: 700; }}
        QFrame#busyBanner {{ background: {self.surface}; border: 2px solid {self.warning}; }}
        QLabel#busyTitle {{ color: {self.warning}; font-size: 16px; font-weight: 700; }}
        QProgressBar {{ background: {self.alt}; border: 0; }}
        QProgressBar::chunk {{ background: {self.warning}; }}
        QLabel#secondaryText {{ color: {self.muted}; }}
        QLabel#sectionTitle {{ font-size: 14px; font-weight: 600; }}
        QFrame#summaryCard {{
            background: {self.surface}; border: 1px solid {self.border}; border-radius: 8px;
        }}
        QLabel#summaryValue {{ font-size: 24px; font-weight: 600; }}
        QLabel#summaryLabel {{ color: {self.muted}; }}
        QToolBar {{ background: {self.surface}; border: 0; spacing: 3px; padding: 5px; }}
        QToolBar::separator {{ background: {self.border}; width: 1px; margin: 5px 4px; }}
        QToolButton {{ background: transparent; border: 1px solid transparent;
                       border-radius: 5px; padding: 5px; }}
        QToolButton:hover {{ background: {self.raised}; border-color: {self.border}; }}
        QToolButton:pressed, QToolButton:checked {{ background: {self.selected}; }}
        QPushButton {{ background: {self.raised}; border: 1px solid {self.border};
                       border-radius: 5px; padding: 6px 11px; }}
        QPushButton:hover {{ border-color: {self.accent}; }}
        QPushButton:default {{ border: 2px solid {self.accent}; }}
        QPushButton:pressed {{ background: {self.selected}; color: {self.selected_text}; }}
        QPushButton:disabled, QToolButton:disabled {{ color: {self.muted}; }}
        QCheckBox {{ spacing: 6px; }}
        QCheckBox:disabled {{ color: {self.muted}; }}
        QCheckBox::indicator {{
            width: 12px; height: 12px; border: 1px solid {self.text};
            border-radius: 1px; background: {self.surface};
        }}
        QCheckBox::indicator:checked {{ background: {self.text}; border: 1px solid {self.text}; }}
        QCheckBox::indicator:indeterminate {{ background: {self.accent}; }}
        QCheckBox::indicator:disabled {{ border-color: {self.muted}; }}
        QCheckBox::indicator:checked:disabled {{ background: {self.muted}; }}
        QCheckBox::indicator:hover {{ border-color: {self.accent}; }}
        QCheckBox:focus {{ outline: 1px solid {self.accent}; }}
        QLineEdit, QComboBox, QSpinBox, QPlainTextEdit, QListWidget {{
            background: {self.surface}; border: 1px solid {self.border}; border-radius: 5px;
            padding: 5px;
        }}
        QLineEdit:focus, QComboBox:focus, QSpinBox:focus, QPlainTextEdit:focus,
        QListWidget:focus, QPushButton:focus, QToolButton:focus {{ border-color: {self.accent}; }}
        QTableWidget {{ background: {self.surface}; alternate-background-color: {self.alt};
                        border: 1px solid {self.border}; gridline-color: {self.border}; }}
        QTableWidget::item {{ padding: 4px; }}
        QTableWidget::item:selected {{ background: {self.selected}; color: {self.selected_text}; }}
        QHeaderView::section {{ background: {self.raised}; color: {self.text};
                               border: 0; border-bottom: 1px solid {self.border};
                               padding: 7px 5px; font-weight: 600; }}
        QTabWidget::pane {{ border: 1px solid {self.border}; border-radius: 4px; background: {self.surface}; }}
        QTabBar::tab {{ color: {self.text}; background: {self.raised};
                        border: 1px solid {self.border}; border-bottom: 3px solid {self.border};
                        border-top-left-radius: 5px; border-top-right-radius: 5px;
                        margin-right: 3px; padding: 8px 9px; font-weight: 600; }}
        QTabBar::tab:selected {{ color: {self.selected_text}; background: {self.selected};
                                 border: 1px solid {self.accent}; border-bottom: 3px solid {self.accent}; }}
        QTabBar::tab:!selected:hover {{ color: {self.text}; background: {self.alt}; border-color: {self.accent}; }}
        QTabBar::tab:focus {{ border-color: {self.accent}; }}
        QTabBar::tab:disabled {{ color: {self.muted}; }}
        QSplitter::handle {{ background: {self.border}; }}
        QStatusBar {{ color: {self.muted}; border-top: 1px solid {self.border}; }}
        QToolTip {{ color: {self.text}; background: {self.surface}; border: 1px solid {self.border}; }}
        """
        if not self.terminal:
            return base + self.toolbar_stylesheet()
        return base + self.terminal_stylesheet() + (self.color_stylesheet() if self.color5250 else "") + self.toolbar_stylesheet()

    def toolbar_stylesheet(self):
        # The face and chevron share a continuous outline and background.
        # Scope this treatment and the larger menus to manager actions only.
        return f"""
        QToolBar#mainActionToolbar {{ spacing: 5px; padding: 5px; }}
        QToolBar#mainActionToolbar QToolButton[solsticeToolbarPart="face"],
        QToolBar#mainActionToolbar QToolButton[solsticeToolbarPart="joinedFace"] {{
            background: {self.surface}; border: 1px solid {self.border};
            border-radius: 5px; padding: 3px 4px;
        }}
        QToolBar#mainActionToolbar QToolButton[solsticeToolbarPart="joinedFace"] {{
            border-top-right-radius: 0px; border-bottom-right-radius: 0px;
            border-right: 0px;
        }}
        QToolBar#mainActionToolbar QToolButton[solsticeToolbarPart="arrow"] {{
            background: {self.surface}; border: 1px solid {self.border};
            border-top-left-radius: 0px; border-bottom-left-radius: 0px;
            border-top-right-radius: 5px; border-bottom-right-radius: 5px;
            padding: 1px;
        }}
        QToolBar#mainActionToolbar QToolButton[solsticeToolbarPart]:hover {{
            border-color: {self.accent}; background: {self.raised};
        }}
        QToolBar#mainActionToolbar QToolButton[solsticeToolbarPart]:pressed {{
            background: {self.selected};
        }}
        QToolBar#mainActionToolbar QToolButton[solsticeToolbarPart]:disabled {{
            background: {self.surface}; border-color: {self.border};
            color: {self.muted};
        }}
        QToolBar#mainActionToolbar QToolButton[solsticeToolbarPart]::menu-indicator {{
            image: none; width: 0px; height: 0px;
        }}
        QToolBar#mainActionToolbar QToolButton[solsticeToolbarPart]:focus {{
            border-color: {self.accent};
        }}
        QMenu[solsticeActionMenu="true"] {{
            icon-size: 32px;
        }}
        QMenu[solsticeActionMenu="true"]::item {{
            min-height: 32px;
            padding: 7px 28px 7px 12px;
        }}
        QMenu[solsticeActionMenu="true"]::separator {{
            height: 1px; background: {self.border}; margin: 4px 8px;
        }}
        """

    def color_stylesheet(self):
        return f"""
        QLabel#secondaryText, QStatusBar {{ color: {self.blue}; }}
        QToolButton {{ color: {self.accent}; }}
        QPushButton {{ color: {self.accent}; }}
        QToolButton[solsticeActionGroup="launch"] {{ color: {self.text}; }}
        QToolButton[solsticeActionGroup="media"] {{ color: {self.yellow}; }}
        QToolButton[solsticeActionGroup="template"] {{ color: {self.pink}; }}
        QToolButton[solsticeActionGroup="diagnostic"] {{ color: {self.warning}; }}
        QToolButton[solsticeActionGroup="host"] {{ color: {self.blue}; }}
        QToolButton[solsticeActionGroup="danger"] {{ color: {self.danger}; }}
        QToolButton:disabled, QToolButton[solsticeActionGroup]:disabled,
        QPushButton:disabled {{ color: {self.muted}; }}
        QToolButton:pressed, QToolButton[solsticeActionGroup]:pressed,
        QPushButton:pressed {{ background: {self.selected}; color: {self.selected_text}; }}
        QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox {{ color: {self.field}; }}
        QLineEdit:disabled, QComboBox:disabled, QSpinBox:disabled,
        QDoubleSpinBox:disabled {{ color: {self.muted}; }}
        QTabBar::tab:!selected {{ color: {self.accent}; }}
        QTabBar::tab:disabled {{ color: {self.muted}; }}
        """

    def terminal_stylesheet(self):
        """Keep native widget behavior, with flat 5250-inspired field attributes."""
        return f"""
        QLabel#brandTitle, QLabel#sectionTitle, QLabel#summaryValue {{
            color: {self.title}; font-weight: 600;
        }}
        QLabel#brandTitle {{ font-size: 22px; }}
        QLabel#summaryLabel, QGroupBox::title {{ color: {self.accent}; }}
        QFrame#summaryCard {{
            background: {self.bg}; border: 1px solid {self.border}; border-radius: 0;
        }}
        QToolBar {{ background: {self.bg}; border-bottom: 1px solid {self.border}; }}
        QToolButton, QPushButton {{ border-radius: 0; }}
        QPushButton {{ color: {self.text}; background: {self.bg};
                       border: 1px solid {self.border}; }}
        QPushButton:hover, QToolButton:hover {{ color: {self.title}; border-color: {self.accent}; }}
        QPushButton:default {{ border: 1px solid {self.accent}; font-weight: bold; }}
        QPushButton:pressed, QToolButton:pressed, QToolButton:checked {{
            background: {self.selected}; color: {self.selected_text};
        }}
        QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox {{
            color: {self.text}; background: {self.bg};
            border: 1px solid transparent; border-bottom: 1px solid {self.text};
            border-radius: 0; padding: 5px;
            selection-background-color: {self.selected}; selection-color: {self.selected_text};
        }}
        QLineEdit[readOnly="true"] {{ border-bottom-color: {self.border}; color: {self.title}; }}
        QComboBox::drop-down {{ border: 0; border-left: 1px solid {self.border}; }}
        QComboBox QAbstractItemView {{ background: {self.bg}; color: {self.text};
            selection-background-color: {self.selected}; selection-color: {self.selected_text}; }}
        QPlainTextEdit, QTextEdit, QListWidget, QTreeView {{
            background: {self.bg}; border: 1px solid {self.border}; border-radius: 0;
            selection-background-color: {self.selected}; selection-color: {self.selected_text};
        }}
        QLineEdit:focus, QComboBox:focus, QSpinBox:focus, QDoubleSpinBox:focus,
        QPlainTextEdit:focus, QTextEdit:focus, QListWidget:focus, QTreeView:focus,
        QTableWidget:focus, QPushButton:focus, QToolButton:focus {{
            border: 1px solid {self.accent};
        }}
        QLineEdit:disabled, QComboBox:disabled, QSpinBox:disabled, QDoubleSpinBox:disabled,
        QPushButton:disabled, QToolButton:disabled {{
            color: {self.muted}; border-color: {self.border};
        }}
        QHeaderView::section {{ background: {self.bg}; color: {self.accent};
                               border-bottom: 1px solid {self.accent}; }}
        QAbstractItemView {{ selection-background-color: {self.selected};
                            selection-color: {self.selected_text}; }}
        QTableWidget::item:selected, QListWidget::item:selected, QTreeView::item:selected {{
            background: {self.selected}; color: {self.selected_text};
        }}
        QTabWidget::pane {{ border-radius: 0; background: {self.bg}; }}
        QTabBar::tab {{ border-radius: 0; background: {self.bg}; color: {self.text};
                        border: 1px solid {self.border}; }}
        QTabBar::tab:selected {{ background: {self.selected}; color: {self.selected_text};
                                 border: 1px solid {self.selected}; }}
        QTabBar::tab:focus {{ border: 1px solid {self.accent}; }}
        QTabBar::tab:disabled {{ color: {self.muted}; }}
        QMenu {{ background: {self.bg}; border: 1px solid {self.border}; }}
        QMenu::item:selected {{ background: {self.selected}; color: {self.selected_text}; }}
        QMenu::item:disabled {{ color: {self.muted}; }}
        QGroupBox {{ border: 1px solid {self.border}; border-radius: 0;
                     margin-top: 0.8em; }}
        QGroupBox::title {{ subcontrol-origin: margin; left: 8px; padding: 0 3px; }}
        """

    def apply(self, app):
        if app.style().objectName().lower() != "fusion":
            app.setStyle("Fusion")
        # Preserve the original UI font, including user scaling, when leaving
        # a terminal theme. Explicit fixed-font log viewers remain unchanged.
        original_font = app.property("solsticePreTerminalFont")
        if self.terminal:
            if original_font is None:
                original_font = app.font()
                app.setProperty("solsticePreTerminalFont", original_font)
            font = fixed_font()
            if original_font.pointSizeF() > 0:
                font.setPointSizeF(original_font.pointSizeF())
            elif original_font.pixelSize() > 0:
                font.setPixelSize(original_font.pixelSize())
            app.setFont(font)
        elif original_font is not None:
            app.setFont(original_font)
            app.setProperty("solsticePreTerminalFont", None)
        app.setPalette(self.palette())
        app.setStyleSheet(self.stylesheet())


def fixed_font():
    return QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont)


class LogHighlighter(QSyntaxHighlighter):
    """Visual hints only: do not infer guest or process state from log text."""
    ERROR = re.compile(r"\b(?:error|fatal|panic|rejected|failed|failure)\b|check[ -]stop", re.I)
    WARNING = re.compile(r"\b(?:warn(?:ing)?|timeout)\b", re.I)

    def __init__(self, document):
        super().__init__(document)
        self.theme = None

    def set_theme(self, theme):
        self.theme = theme
        self.rehighlight()

    def highlightBlock(self, text):
        if self.theme is None:
            return
        for pattern, color in ((self.WARNING, self.theme.warning), (self.ERROR, self.theme.danger)):
            fmt = QTextCharFormat()
            fmt.setForeground(QColor(color))
            if self.theme.monochrome:
                # Preserve warning/error distinction without introducing color.
                fmt.setFontWeight(700)
                if pattern is self.ERROR:
                    fmt.setFontUnderline(True)
            previous_end = offset = 0
            for match in pattern.finditer(text):
                # Qt indexes UTF-16 code units. Advance rather than rescanning
                # the entire prefix on each match in a potentially long line.
                offset += len(text[previous_end:match.start()].encode("utf-16-le", "surrogatepass")) // 2
                length = len(match.group().encode("utf-16-le", "surrogatepass")) // 2
                self.setFormat(offset, length, fmt)
                previous_end = match.end()
                offset += length

        # A reference is interactive rather than inherently a failure.
        for start, end, code in src.log_codes(text):
            fmt = QTextCharFormat()
            fmt.setForeground(QColor(self.theme.accent))
            fmt.setFontUnderline(True)
            offset = len(text[:start].encode("utf-16-le", "surrogatepass")) // 2
            length = len(text[start:end].encode("utf-16-le", "surrogatepass")) // 2
            self.setFormat(offset, length, fmt)


class DetailHighlighter(QSyntaxHighlighter):
    """Highlight structured read-only details without changing their text."""
    FIELD = re.compile(r'^\s*("(?:[^"\\]|\\.)+"|[A-Za-z][A-Za-z0-9_ /.-]*?)\s*[:=]\s*(.*)$')
    SECTION = re.compile(r'^\s*\[[^\]]+\]\s*$|^Family tree$')

    def __init__(self, document):
        super().__init__(document)
        self.theme = None

    def set_theme(self, theme):
        self.theme = theme
        self.rehighlight()

    def highlightBlock(self, text):
        if self.theme is None or not self.theme.color5250:
            return

        def paint(start, end, color):
            fmt = QTextCharFormat()
            fmt.setForeground(QColor(color))
            offset = len(text[:start].encode("utf-16-le", "surrogatepass")) // 2
            length = len(text[start:end].encode("utf-16-le", "surrogatepass")) // 2
            self.setFormat(offset, length, fmt)

        if self.SECTION.match(text):
            paint(0, len(text), self.theme.title)
            return
        match = self.FIELD.match(text)
        if not match:
            return
        paint(*match.span(1), self.theme.accent)
        value = match.group(2)
        key = match.group(1).strip('"').lower()
        if key in ("target release", "target_os400_release"):
            color = self.theme.yellow
        elif key == "model":
            color = self.theme.accent
        elif key in ("feature", "template"):
            color = self.theme.pink
        elif key in ("state",):
            color = self.theme.inventory_color(1, value.strip().lower())
        elif re.fullmatch(r'-?\d+(?:\.\d+)?[,]?', value):
            color = self.theme.title
        elif value.startswith(("/", '" /', '"/')):
            color = self.theme.blue
        else:
            color = self.theme.text
        paint(*match.span(2), color)
