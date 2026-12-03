"""App-wide look: white work area, warm off-white navigation rail, orange for action.

Light only. Fusion style + palette + one stylesheet; every page and widget inherits it.
Structure comes from spacing and type, not boxes: no card frames, no group-box borders.

Variants (set with objectName or a dynamic property):
    QLabel#pageTitle            page heading
    QLabel#sectionTitle         section heading
    QLabel[muted="true"]        secondary text / metadata
    QWidget#rail                navigation rail (tinted ground)
    QListWidget#nav             navigation list inside the rail
    QPushButton[accent="true"]  the one primary action of a page
    QPushButton[flat="true"]    text button (tertiary)
    QPushButton[danger="true"]  destructive action
    QFrame#popover              floating hover editor
    QFrame#notice               inline message bar (see notice.py)
    QFrame#hairline / #vhairline  1px separators
"""
from __future__ import annotations

from dataclasses import dataclass

from PySide6.QtGui import QColor, QPalette
from PySide6.QtWidgets import QApplication, QStyleFactory


@dataclass(frozen=True)
class Tokens:
    bg: str            # work area
    rail: str          # navigation rail / tinted ground
    hover: str         # hover / pressed fill
    line: str          # hairlines, input borders
    text: str
    muted: str         # secondary text (>= 4.5:1 on bg and rail)
    accent: str        # orange for actions and orange text (white text on it >= 4.5:1)
    accent_hover: str
    accent_text: str
    accent_soft: str   # selection / highlighted-word fill
    accent_bright: str  # dots and small marks only (not text)
    danger: str        # recording, delete (white text on it >= 4.5:1)
    danger_hover: str
    success: str
    warning: str
    mic: str           # your own lines' speaker name
    other: str         # other speakers' names
    dark: bool = False


LIGHT = Tokens(
    bg="#ffffff", rail="#fbf6f0", hover="#f5ece3", line="#e8ddd2",
    text="#211913", muted="#6b5e54",
    accent="#c2410c", accent_hover="#9a3412", accent_text="#ffffff",
    accent_soft="#ffedd5", accent_bright="#f97316",
    danger="#b91c1c", danger_hover="#991b1b", success="#15803d", warning="#b45309",
    mic="#c2410c", other="#211913",
)

_current: Tokens = LIGHT


def tokens() -> Tokens:
    return _current


def system_is_dark() -> bool:      # kept for old callers; the app is light only
    return False


def _palette(t: Tokens) -> QPalette:
    p = QPalette()
    c = QColor
    for role, col in (
        (QPalette.Window, t.bg), (QPalette.WindowText, t.text), (QPalette.Base, t.bg),
        (QPalette.AlternateBase, t.rail), (QPalette.ToolTipBase, t.text),
        (QPalette.ToolTipText, t.bg), (QPalette.Text, t.text), (QPalette.Button, t.hover),
        (QPalette.ButtonText, t.text), (QPalette.BrightText, "#ffffff"), (QPalette.Highlight, t.accent_soft),
        (QPalette.HighlightedText, t.text), (QPalette.Link, t.accent),
        (QPalette.PlaceholderText, t.muted), (QPalette.Mid, t.line), (QPalette.Dark, t.line),
    ):
        p.setColor(role, c(col))
    for role in (QPalette.WindowText, QPalette.Text, QPalette.ButtonText):
        p.setColor(QPalette.Disabled, role, c(t.muted))
    return p


def _chevrons(t: Tokens) -> dict[str, str]:
    """Small SVG arrows for combo boxes / spin boxes (stylesheets need image files)."""
    import tempfile
    from pathlib import Path
    d = Path(tempfile.gettempdir()) / "session_listener_theme"
    d.mkdir(exist_ok=True)
    shapes = {"down": "M3 5.5 L8 10.5 L13 5.5", "up": "M3 10.5 L8 5.5 L13 10.5"}
    out = {}
    for name, path in shapes.items():
        for tag, color in (("", t.muted), ("_hover", t.text), ("_off", t.line)):
            f = d / f"chevron_{name}{tag}.svg"
            f.write_text(f'<svg xmlns="http://www.w3.org/2000/svg" width="16" height="16" viewBox="0 0 16 16">'
                         f'<path d="{path}" fill="none" stroke="{color}" stroke-width="1.6" '
                         f'stroke-linecap="round" stroke-linejoin="round"/></svg>', encoding="utf-8")
            out[name + tag] = f.as_posix()
    return out


def stylesheet(t: Tokens) -> str:
    c = _chevrons(t)
    return f"""
* {{ font-family: "Segoe UI Variable Text", "Segoe UI", sans-serif; font-size: 10pt; }}
QMainWindow, QWidget#page, QDialog {{ background: {t.bg}; color: {t.text}; }}
QToolTip {{ background: {t.text}; color: {t.bg}; border: none; border-radius: 4px; padding: 4px 8px; }}

QLabel {{ background: transparent; color: {t.text}; }}
QLabel[muted="true"] {{ color: {t.muted}; }}
QLabel#pageTitle {{ font-family: "Segoe UI Variable Display", "Segoe UI"; font-size: 19pt; font-weight: 600; }}
QLabel#sectionTitle {{ font-size: 10.5pt; font-weight: 600; }}
QLabel#stateTitle {{ font-size: 11.5pt; font-weight: 600; }}
QLineEdit#titleEdit {{ font-family: "Segoe UI Variable Display", "Segoe UI"; font-size: 19pt; font-weight: 600;
    background: transparent; border: 1px solid transparent; border-radius: 6px; padding: 0 4px; margin-left: -5px; }}
QLineEdit#titleEdit:hover {{ border-color: {t.line}; }}
QLineEdit#titleEdit:focus {{ border-color: {t.accent}; background: {t.bg}; }}

QWidget#rail {{ background: {t.rail}; }}
QListWidget#nav {{ background: transparent; border: none; outline: none; padding: 0; }}
QListWidget#nav::item {{ padding: 8px 12px; margin: 1px 0; border-radius: 6px; color: {t.text}; }}
QListWidget#nav::item:hover {{ background: {t.hover}; }}
QListWidget#nav::item:selected {{ background: {t.accent_soft}; color: {t.accent_hover}; font-weight: 600; }}

QFrame#hairline {{ background: {t.line}; border: none; max-height: 1px; min-height: 1px; }}
QFrame#vhairline {{ background: {t.line}; border: none; max-width: 1px; min-width: 1px; }}
QFrame#popover {{ background: {t.bg}; border: none; border-radius: 10px; }}
QFrame#notice {{ background: {t.accent_soft}; border: none; border-radius: 8px; }}
QFrame#notice[kind="error"] {{ background: #fde8e8; }}
QFrame#notice[kind="success"] {{ background: #e7f5ec; }}

QPushButton {{ background: {t.hover}; color: {t.text}; border: 1px solid transparent; border-radius: 6px;
               padding: 6px 14px; min-height: 18px; }}
QPushButton:hover {{ background: {t.line}; }}
QPushButton:pressed {{ background: {t.line}; }}
QPushButton:focus {{ border-color: {t.accent}; }}
QPushButton:disabled {{ color: {t.muted}; background: {t.rail}; }}
QPushButton[accent="true"] {{ background: {t.accent}; color: {t.accent_text}; font-weight: 600; }}
QPushButton[accent="true"]:hover {{ background: {t.accent_hover}; }}
QPushButton[accent="true"]:disabled {{ background: {t.hover}; color: {t.muted}; }}
QPushButton[danger="true"] {{ background: {t.danger}; color: #ffffff; font-weight: 600; }}
QPushButton[danger="true"]:hover {{ background: {t.danger_hover}; }}
QPushButton[flat="true"] {{ background: transparent; color: {t.accent}; padding: 4px 6px; }}
QPushButton[flat="true"]:hover {{ color: {t.accent_hover}; background: {t.hover}; }}
QPushButton[flat="true"]:disabled {{ color: {t.muted}; background: transparent; }}

QToolButton {{ background: transparent; border: none; border-radius: 6px; padding: 4px 8px; color: {t.muted}; }}
QToolButton:hover {{ background: {t.hover}; color: {t.text}; }}

QLineEdit, QPlainTextEdit, QSpinBox, QDoubleSpinBox, QComboBox {{
    background: {t.bg}; color: {t.text}; border: 1px solid {t.line}; border-radius: 6px; padding: 5px 8px;
    selection-background-color: {t.accent_soft}; selection-color: {t.text}; }}
QLineEdit:hover, QComboBox:hover, QSpinBox:hover, QDoubleSpinBox:hover {{ border-color: #d6c6b6; }}
QLineEdit:focus, QPlainTextEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus, QComboBox:focus {{
    border-color: {t.accent}; }}
QLineEdit:disabled {{ background: {t.rail}; color: {t.muted}; }}
QComboBox {{ padding-right: 26px; }}
QComboBox::drop-down {{ subcontrol-origin: padding; subcontrol-position: center right; border: none;
    width: 24px; }}
QComboBox::down-arrow {{ image: url({c["down"]}); width: 12px; height: 12px; }}
QComboBox::down-arrow:hover, QComboBox::down-arrow:on {{ image: url({c["down_hover"]}); }}
QComboBox::down-arrow:disabled {{ image: url({c["down_off"]}); }}
QSpinBox, QDoubleSpinBox {{ padding-right: 22px; }}
QSpinBox::up-button, QDoubleSpinBox::up-button, QSpinBox::down-button, QDoubleSpinBox::down-button {{
    subcontrol-origin: border; width: 20px; border: none; background: transparent; }}
QSpinBox::up-button, QDoubleSpinBox::up-button {{ subcontrol-position: top right; margin-top: 3px; }}
QSpinBox::down-button, QDoubleSpinBox::down-button {{ subcontrol-position: bottom right; margin-bottom: 3px; }}
QSpinBox::up-button:hover, QDoubleSpinBox::up-button:hover,
QSpinBox::down-button:hover, QDoubleSpinBox::down-button:hover {{ background: {t.hover}; border-radius: 4px; }}
QSpinBox::up-arrow, QDoubleSpinBox::up-arrow {{ image: url({c["up"]}); width: 10px; height: 10px; }}
QSpinBox::down-arrow, QDoubleSpinBox::down-arrow {{ image: url({c["down"]}); width: 10px; height: 10px; }}
QComboBox QAbstractItemView {{ background: {t.bg}; border: 1px solid {t.line}; padding: 4px; outline: none;
    selection-background-color: {t.accent_soft}; selection-color: {t.text}; }}
QFrame#comboPanel {{ background: {t.bg}; border: 1px solid {t.line}; border-radius: 6px; }}
QListView#comboList {{ background: transparent; border: none; outline: none; padding: 0; color: {t.text}; }}
QListView#comboList::item {{ padding: 0 4px 0 1px; min-height: 28px; border: none; border-radius: 4px; color: {t.text}; }}
QListView#comboList::item:hover {{ background: {t.hover}; }}
QListView#comboList::item:selected {{ background: {t.accent_soft}; color: {t.accent_hover}; }}
QTextEdit {{ background: {t.bg}; color: {t.text}; border: none; selection-background-color: {t.accent_soft};
             selection-color: {t.text}; }}

QListWidget, QTableWidget, QTreeWidget, QListView, QTableView {{
    background: transparent; border: none; outline: none; gridline-color: {t.line};
    alternate-background-color: {t.rail}; color: {t.text}; }}
QListWidget::item, QListView::item {{ padding: 6px 8px; border-radius: 6px; }}
QListWidget::item:hover, QListView::item:hover {{ background: {t.hover}; }}
QListWidget::item:selected, QListView::item:selected,
QTableWidget::item:selected, QTableView::item:selected {{ background: {t.accent_soft}; color: {t.text}; }}
QHeaderView::section {{ background: transparent; color: {t.muted}; border: none;
    border-bottom: 1px solid {t.line}; padding: 6px 4px; font-weight: 600; }}

QTabWidget::pane {{ border: none; border-top: 1px solid {t.line}; top: -1px; }}
QTabBar::tab {{ background: transparent; color: {t.muted}; padding: 7px 2px; margin-right: 18px; border: none;
                border-bottom: 2px solid transparent; }}
QTabBar::tab:selected {{ color: {t.text}; border-bottom: 2px solid {t.accent}; font-weight: 600; }}
QTabBar::tab:hover {{ color: {t.text}; }}

QGroupBox {{ border: none; margin-top: 22px; padding: 4px 0 0 0; font-weight: 600; }}
QGroupBox::title {{ subcontrol-origin: margin; left: 0; padding: 0; color: {t.text}; }}

QCheckBox {{ spacing: 8px; color: {t.text}; }}
QCheckBox::indicator {{ width: 16px; height: 16px; border: 1px solid #cdbcac; border-radius: 4px; background: {t.bg}; }}
QCheckBox::indicator:hover {{ border-color: {t.accent}; }}
QCheckBox::indicator:checked {{ background: {t.accent}; border-color: {t.accent}; }}

QMenu {{ background: {t.bg}; border: 1px solid {t.line}; border-radius: 8px; padding: 4px; }}
QMenu::item {{ padding: 6px 22px 6px 12px; border-radius: 5px; color: {t.text}; }}
QMenu::item:selected {{ background: {t.accent_soft}; color: {t.text}; }}
QMenu::item:disabled {{ color: {t.muted}; }}
QMenu::separator {{ height: 1px; background: {t.line}; margin: 4px 6px; }}

QScrollArea {{ background: transparent; border: none; }}
QScrollArea > QWidget > QWidget {{ background: transparent; }}
QScrollBar:vertical {{ background: transparent; width: 10px; margin: 2px; }}
QScrollBar::handle:vertical {{ background: {t.line}; border-radius: 4px; min-height: 30px; }}
QScrollBar::handle:vertical:hover {{ background: #cdbcac; }}
QScrollBar:horizontal {{ background: transparent; height: 10px; margin: 2px; }}
QScrollBar::handle:horizontal {{ background: {t.line}; border-radius: 4px; min-width: 30px; }}
QScrollBar::add-line, QScrollBar::sub-line {{ width: 0; height: 0; }}
QScrollBar::add-page, QScrollBar::sub-page {{ background: transparent; }}

QSplitter::handle {{ background: transparent; }}
QProgressBar {{ background: {t.hover}; border: none; border-radius: 3px; max-height: 6px; text-align: center; }}
QProgressBar::chunk {{ background: {t.accent}; border-radius: 3px; }}
"""


def apply_theme(app: QApplication | None = None, dark: bool | None = None) -> Tokens:
    """Style the whole application. `dark` is accepted and ignored: the app is light only."""
    global _current
    app = app or QApplication.instance()
    _current = LIGHT
    if app is not None:
        app.setStyle(QStyleFactory.create("Fusion"))
        app.setPalette(_palette(LIGHT))
        app.setStyleSheet(stylesheet(LIGHT))
    return LIGHT


def with_alpha(color: str, alpha: float) -> QColor:
    c = QColor(color)
    c.setAlphaF(alpha)
    return c


def contrast(fg: str, bg: str) -> float:
    """WCAG contrast ratio of two #rrggbb colours."""
    def lum(h: str) -> float:
        c = QColor(h)
        out = []
        for v in (c.redF(), c.greenF(), c.blueF()):
            out.append(v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4)
        return 0.2126 * out[0] + 0.7152 * out[1] + 0.0722 * out[2]
    a, b = lum(fg), lum(bg)
    return (max(a, b) + 0.05) / (min(a, b) + 0.05)
