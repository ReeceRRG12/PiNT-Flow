import re
import threading

from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import (
    QComboBox,
    QDoubleSpinBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
)


def wrap_names(text):
    """Let a long host or adapter name wrap in plain-text labels. Keep stored values intact."""
    return re.sub(r"[^\s\u200b]{30}(?=[^\s\u200b])", lambda m: m[0] + "\u200b", text)


def label(text="", kind="", wrap=False):
    w = QLabel(text)
    w.setTextFormat(Qt.PlainText)
    w.setObjectName(kind)
    w.setWordWrap(wrap)
    if wrap:
        # One long word, such as a Windows path or a device's name, is cut short here so that it
        # can't widen the page.
        w.setMinimumWidth(1)
    w.setTextInteractionFlags(Qt.TextSelectableByMouse)
    return w


def button(text, action, kind=""):
    b = QPushButton(text)
    b.setObjectName(kind)
    b.clicked.connect(lambda: action())
    b.setCursor(Qt.PointingHandCursor)
    return b


def panel():
    w = QFrame()
    w.setObjectName("panel")
    layout = QVBoxLayout(w)
    layout.setContentsMargins(18, 16, 18, 16)
    layout.setSpacing(12)
    return w, layout


def row(*items):
    layout = QHBoxLayout()
    layout.setSpacing(10)
    for w in items:
        if w is None:
            layout.addStretch()
        elif isinstance(w, QHBoxLayout | QVBoxLayout):
            layout.addLayout(w)
        elif isinstance(w, QLabel) and w.wordWrap():
            # It fills the room that the buttons leave. Beside a space, it keeps its usual width.
            spaced = None in items
            w.setMinimumWidth(0 if spaced else 1)
            layout.addWidget(w, 0 if spaced else 1)
        else:
            layout.addWidget(w)
    return layout


def field(text, w):
    w.setAccessibleName(text)
    layout = QVBoxLayout()
    layout.setSpacing(5)
    layout.addWidget(label(text, "muted"))
    layout.addWidget(w)
    return layout


def combo(items):
    w = QComboBox()
    w.addItems(items)
    return w


class InterfaceCombo(QComboBox):
    """Keep the adapter selected alongside the address, even if the IP moves."""

    _DEVICE = Qt.UserRole + 1
    _MISSING = Qt.UserRole + 2

    def add_interface(self, text, address, device):
        self.addItem(text, address)
        self.setItemData(self.count() - 1, device, self._DEVICE)

    @property
    def missing(self):
        return bool(self.currentData(self._MISSING))

    def selected_device(self):
        if self.missing:
            raise ValueError("Select an available interface.")
        return self.currentData(self._DEVICE)

    def selection(self):
        return self.currentData(), self.currentData(self._DEVICE)

    def restore(self, address, device=None):
        if not address:
            self.setCurrentIndex(0)
            return
        for i in range(self.count()):
            if self.itemData(i) == address and (
                device is None or self.itemData(i, self._DEVICE) == device
            ):
                self.setCurrentIndex(i)
                return
        source = f"{device}  ·  {address}" if device else address
        self.add_interface(f"Unavailable  ·  {source}", address, device)
        self.setItemData(self.count() - 1, True, self._MISSING)
        self.setCurrentIndex(self.count() - 1)


def spin(low, high, value, unit=""):
    w = QDoubleSpinBox() if isinstance(low, float) else QSpinBox()
    w.setRange(low, high)
    w.setValue(value)
    w.setSuffix(unit)
    return w


class Task(QObject):
    done = Signal(object)
    failed = Signal(str)
    event = Signal(str, object)

    def start(self, fn, done, failed, event=None):
        self.done.connect(done)
        self.failed.connect(failed)
        if event:
            self.event.connect(event)

        def work():
            try:
                result, failed = fn(self.event.emit), False
            except Exception as e:
                result, failed = str(e), True
            try:
                (self.failed if failed else self.done).emit(result)
            except RuntimeError:
                pass  # Flow is closing and Qt has already deleted this object.

        self.thread = threading.Thread(target=work, daemon=True)
        self.thread.start()
        return self


def mark(size=88):
    pix = QPixmap(size, size)
    pix.fill(Qt.transparent)
    p = QPainter(pix)
    p.setRenderHint(QPainter.Antialiasing)
    p.scale(size / 48, size / 48)
    p.setPen(Qt.NoPen)
    p.setBrush(QColor("#124495"))
    p.drawRoundedRect(0, 0, 48, 48, 12, 12)
    for y, c in [(17, "#90d9ff"), (25, "white"), (33, "#63aaff")]:
        path = QPainterPath()
        path.moveTo(8, y + 2)
        path.cubicTo(20, y + 2, 20, y - 6, 29, y - 6)
        path.lineTo(40, y - 6)
        p.setBrush(Qt.NoBrush)
        p.setPen(QPen(QColor(c), 3.4, Qt.SolidLine, Qt.RoundCap))
        p.drawPath(path)
    p.end()
    return pix


def theme(light):
    bg, side, panel, raised, border, fg, muted, selection, accent = (
        (
            "#F0F4F9",
            "#F9FBFE",
            "#FFFFFF",
            "#F2F6FC",
            "#CCD7E5",
            "#14243A",
            "#475E77",
            "#DDEBFF",
            "#125BB7",
        )
        if light
        else (
            "#0E1621",
            "#101B29",
            "#152233",
            "#1D2D41",
            "#30445B",
            "#F1F5FB",
            "#A3B4C9",
            "#19395E",
            "#82BDFF",
        )
    )
    return f"""
    * {{color:{fg};font-size:14px;}}
    QMainWindow,QWidget#base,QStackedWidget,QScrollArea,QScrollArea>QWidget>QWidget {{background:{bg};border:0;}}
    QDialog {{background:{bg};}}
    QFrame#side,QStatusBar {{background:{side};border-right:1px solid {border};}}
    QLabel {{background:transparent;}}
    QLabel#heading {{font-size:27px;font-weight:700;}}
    QLabel#brand {{font-size:19px;font-weight:700;}}
    QLabel#metric {{font-size:25px;font-weight:700;color:{accent};}}
    QLabel#subtitle {{font-size:16px;font-weight:600;}}
    QLabel#routeTitle {{font-size:19px;font-weight:700;}}
    QLabel#muted {{font-size:13px;color:{muted};}}
    QLabel#eyebrow {{font-size:11px;font-weight:700;letter-spacing:1.4px;color:{accent};}}
    QFrame#panel {{background:{panel};border:1px solid {border};border-radius:12px;}}
    QTabWidget {{background:{bg};}}
    QTabWidget::pane {{border:0;margin-top:10px;}}
    QTabBar::tab {{color:{muted};padding:8px 18px;border-bottom:2px solid {border};font-weight:600;}}
    QTabBar::tab:selected {{color:{accent};border-bottom-color:{accent};}}
    QTabBar::tab:hover {{background:{selection};}}
    QProgressBar {{background:{raised};border:0;border-radius:4px;max-height:8px;}}
    QProgressBar::chunk {{background:{accent};border-radius:4px;}}
    QPushButton,QLineEdit,QComboBox,QAbstractSpinBox,QTextEdit,QPlainTextEdit,QTableView,QListView,QTreeView,QHeaderView::section {{
       background:{raised};border:1px solid {border};border-radius:7px;padding:6px 9px;min-height:20px;selection-background-color:{selection};selection-color:{fg};}}
    QPushButton {{padding:7px 14px;font-weight:600;}}
    QPushButton#primary {{background:#1768CE;color:white;border-color:#3385E6;}}
    QPushButton#primary:hover {{background:#145DB8;}}
    QPushButton#nav {{text-align:left;padding:8px 12px;background:transparent;border-color:transparent;}}
    QPushButton#route {{background:{panel};border:2px solid {border};border-radius:12px;padding:0;min-height:126px;max-height:180px;}}
    QPushButton#route:hover {{background:{raised};border-color:{accent};}}
    QPushButton#nav:checked {{background:{selection};color:{accent};border-left:3px solid {accent};}}
    QPushButton:hover,QPushButton#nav:hover {{background:{selection};}}
    QPushButton:disabled,QPushButton#primary:disabled {{background:{raised};color:{muted};border-color:{border};}}
    QLineEdit:disabled,QComboBox:disabled,QAbstractSpinBox:disabled {{background:{panel};color:{muted};}}
    QAbstractItemView {{gridline-color:{border};alternate-background-color:{panel};}}
    QToolTip,QMenu,QComboBox QAbstractItemView {{background:{panel};color:{fg};}}
    QComboBox QAbstractItemView {{padding:0;}}
    QCheckBox {{background:{panel};spacing:6px;}}
    QCheckBox::indicator:unchecked {{background:{raised};border:1px solid {muted};}}
    QCheckBox::indicator:unchecked:disabled {{border-color:{border};}}
    QPushButton:focus,QPushButton#primary:focus,QPushButton#nav:focus,QLineEdit:focus,QComboBox:focus,QAbstractSpinBox:focus,QCheckBox:focus,QAbstractItemView:focus,QPlainTextEdit:focus {{border:2px solid {accent};}}
    QPushButton#route:focus {{border:3px solid {accent};background:{selection};}}
    QTabBar:focus::tab:selected {{background:{selection};border-bottom:3px solid {accent};}}
    """
