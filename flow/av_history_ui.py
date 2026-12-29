"""Read-only AV inspection. Open files stay temporary until explicitly kept."""

import os
import stat
from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import QEvent, QIODevice, QSaveFile, QSignalBlocker, Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QAbstractItemView,
    QFileDialog,
    QHeaderView,
    QMessageBox,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from .av_history import AV_MAX_BYTES, compare_results, parse_result
from .storage import local_time
from .widgets import button, label, row, wrap_names

_PAGE = 25


@dataclass(frozen=True)
class Evidence:
    key: int  # Positive archive ID, negative temporary file ID.
    name: str
    data: bytes
    result: dict


def open_evidence(path: Path, key: int) -> Evidence:
    """Only read a bounded local regular file. Never follow instructions inside it."""
    if not stat.S_ISREG(path.lstat().st_mode):
        raise ValueError("Choose a regular AV JSON file.")
    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_NOFOLLOW", 0)
    with os.fdopen(os.open(path, flags | getattr(os, "O_BINARY", 0)), "rb") as source:
        info = os.fstat(source.fileno())
        if not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= AV_MAX_BYTES:
            raise ValueError(f"Choose an AV JSON file up to {AV_MAX_BYTES // 1024} KiB.")
        data = source.read(AV_MAX_BYTES + 1)
    return Evidence(key, path.name, data, parse_result(data))


class AVHistory(QWidget):
    review_requested = Signal()

    def __init__(self, store, table):
        super().__init__()
        self.store = store
        self.page = 0
        self.files = []
        self.current = self.baseline = None
        self.next_file = -1
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)
        self.open = button("Open AV JSON…", self._open, "primary")
        layout.addLayout(
            row(
                self.open,
                label("Open one or two files. Only Keep saves a local copy.", "muted", True),
            )
        )
        self.listing = table(["Result", "Source", "Profile", "Path / outcome"], 139)
        self.listing.setAccessibleName("Open files and retained AV results, newest first")
        self.listing.setTabKeyNavigation(False)
        self.listing.verticalHeader().setDefaultSectionSize(48)
        self.listing.currentCellChanged.connect(self._select)
        self.listing.cellActivated.connect(lambda *_: self.details.setFocus())
        layout.addWidget(self.listing)
        self.notice = label("", "muted", True)
        self.previous = button("Previous", lambda: self.refresh(self.page - 1))
        self.next = button("Next", lambda: self.refresh(self.page + 1))
        layout.addLayout(row(self.notice, self.previous, self.next))
        self.pin = button("Set baseline", self._pin)
        self.keep = button("Keep", self._keep)
        self.export = button("Export JSON…", self._export)
        self.remove = button("Remove…", self._remove)
        layout.addLayout(row(self.pin, self.keep, self.export, None, self.remove))
        self.baseline_name = label("", "subtitle", True)
        self.clear = button("Clear baseline", self._clear)
        layout.addLayout(row(self.baseline_name, self.clear))
        self.summary = label("", "", True)
        layout.addWidget(self.summary)
        self.details = table(["Evidence", "Baseline", "Selected", "Change"], 360)
        self.view = None
        self.details.setAccessibleName("AV evidence. Change is selected minus baseline.")
        self.details.setSelectionBehavior(self.details.SelectionBehavior.SelectItems)
        self.details.setTabKeyNavigation(False)
        self.details.setTextElideMode(Qt.ElideNone)
        self.details.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.details.installEventFilter(self)
        self.details.horizontalHeader().setSectionResizeMode(3, QHeaderView.Fixed)
        self.details.setColumnWidth(3, 100)
        self.resize_rows = QTimer(self, singleShot=True)
        self.resize_rows.timeout.connect(self._fit)
        self.details.horizontalHeader().sectionResized.connect(
            lambda: self.resize_rows.start(0)
        )
        layout.addWidget(self.details)
        layout.addWidget(
            label(
                "Source and endpoints are file claims. Live JSON includes both addresses. "
                "Share privately. AV files cannot supply settings or approval.",
                "muted",
                True,
            )
        )
        layout.addStretch()
        self._display()

    def watch_viewport(self, viewport):
        self.view = viewport
        viewport.installEventFilter(self)

    def eventFilter(self, watched, event):
        if watched is self.view and event.type() == QEvent.Resize:
            self.resize_rows.start(0)
        elif watched is self.details and (
            (event.type() == QEvent.FocusIn and event.reason() != Qt.MouseFocusReason)
            # The scroll area can finish laying out the header after the table
            # gets keyboard focus, especially on the first two-file open.
            or (event.type() == QEvent.Move and self.details.hasFocus())
        ):
            self.review_requested.emit()
        return False

    def _fit(self):
        if self.view and self.current:
            # Leave the comparability message in view while the operator uses
            # the arrow keys to reach the bottom of the inner table.
            anchor = self.baseline_name if self.baseline else self.summary
            available = self.view.height() - (self.details.y() - anchor.y())
            self.details.setFixedHeight(max(180, min(360, available)))
            if self.details.hasFocus():
                self.review_requested.emit()
        for i in range(self.details.rowCount()):
            self.details.setRowHeight(i, self.details.sizeHintForRow(i) + 8)

    def refresh(self, page=0, select=None):
        error = ""
        try:
            saved, total = self.store.list_av(page * _PAGE, _PAGE)
            if page and not saved:
                return self.refresh()
        except ValueError as exc:
            # Rebuild from open files alone so no old row can act on a new file.
            saved, total, page = [], 0, 0
            error = f"Saved AV results unavailable. {exc}"
        self.page = page
        rows = [
            (
                f.key,
                f.name,
                f.result["source"],
                f.result["settings"]["profile"],
                f.result["settings"]["reverse"],
                f.result["outcome"],
            )
            for f in self.files
        ]
        for key, record in saved:
            kept = local_time({"started": record["kept"]})
            rows.append(
                (
                    key,
                    f"#{key} · {kept}",
                    record["source"],
                    record["profile"],
                    record["reverse"],
                    record["outcome"],
                )
            )
        self.previous.setVisible(total > _PAGE)
        self.next.setVisible(total > _PAGE)
        self.previous.setEnabled(page > 0)
        self.next.setEnabled((page + 1) * _PAGE < total)
        self.notice.setText(
            error
            or (
                f"{len(self.files)} open · {total} kept locally"
                + (" · Times show when kept" if total else "")
                if rows
                else "No AV results yet. Open a file or keep a finished AV test."
            )
        )
        self.keys = [r[0] for r in rows]
        with QSignalBlocker(self.listing):
            self.listing.clearContents()
            self.listing.setRowCount(len(rows))
            for i, (key, name, source, profile, reverse, outcome) in enumerate(rows):
                values = (
                    ("File\n" + name if key < 0 else name.replace(" · ", "\n")),
                    source.title(),
                    profile,
                    ("Reverse" if reverse else "Forward") + "\n" + outcome,
                )
                for j, value in enumerate(values):
                    self.listing.setItem(i, j, QTableWidgetItem(value))
            index = self.keys.index(select) if select in self.keys else 0
            if rows:
                self.listing.setCurrentCell(index, 0)
        self._select(index if rows else -1)

    def _select(self, index, *_):
        self.current = None
        if index >= 0:
            key = self.keys[index]
            if key < 0:
                self.current = next(f for f in self.files if f.key == key)
            else:
                try:
                    data = self.store.read_av(key)
                    self.current = Evidence(key, f"Saved #{key}", data, parse_result(data))
                except ValueError as exc:
                    self.notice.setText(f"Cannot read AV evidence. {exc}")
        self._display()

    def _display(self):
        base, current = self.baseline, self.current
        self.pin.setEnabled(bool(current and (not base or current.key != base.key)))
        self.keep.setEnabled(bool(current and current.key < 0))
        self.export.setEnabled(bool(current))
        self.remove.setEnabled(bool(current))
        self.remove.setText("Close file" if current and current.key < 0 else "Remove…")
        self.clear.setVisible(bool(base))
        self.baseline_name.setVisible(bool(base))
        self.summary.setVisible(bool(current))
        self.details.setVisible(bool(current))
        if base:
            self.baseline_name.setText(wrap_names(f"Baseline · {base.name[:80]}"))
        if not current:
            return
        pair = base and current.key != base.key
        summary, rows = (
            compare_results(base.result, current.result)
            if pair
            else compare_results(current.result)
        )
        if base and not pair:
            summary = "Select another result to compare against this baseline."
        elif pair:
            self.baseline_name.setText(
                wrap_names(f"Baseline · {base.name[:80]}\nSelected · {current.name[:80]}")
            )
        self.summary.setText(summary)
        table = self.details
        table.setColumnHidden(2, not pair)
        table.setColumnHidden(3, not pair)
        table.setHorizontalHeaderLabels(
            ["Evidence", "Baseline" if pair else "Selected", "Selected", "Change"]
        )
        table.clearContents()
        table.setRowCount(len(rows))
        for i, values in enumerate(rows):
            for j, value in enumerate(values):
                table.setItem(i, j, QTableWidgetItem(value))
        self.resize_rows.start(0)
        table.setCurrentCell(0, 0)
        table.scrollToTop()

    def _open(self):
        paths, _ = QFileDialog.getOpenFileNames(
            self, "Open one or two AV results", "", "JSON (*.json)"
        )
        if not paths:
            return
        if len(paths) > 2:
            self.notice.setText("Choose one or two AV results at a time.")
            return
        try:
            # Validate the whole selection before replacing even temporary evidence.
            files = [open_evidence(Path(p), self.next_file - i) for i, p in enumerate(paths)]
        except (OSError, ValueError) as exc:
            self.notice.setText(f"Nothing opened. {str(exc)[:180]}")
            return
        self.next_file -= len(files)
        if len(files) == 2:
            self.baseline = files[0]
        elif self.baseline is None and self.current and self.current.key < 0:
            self.baseline = self.current
        self.files = [files[-1]]
        if self.baseline and self.baseline.key < 0:
            self.files.append(self.baseline)
        self.refresh(select=files[-1].key)
        self.details.setFocus()

    def _pin(self):
        previous, self.baseline = self.baseline, self.current
        if previous and previous.key in self.keys:
            self.listing.setCurrentCell(self.keys.index(previous.key), 0)
        else:
            self._display()

    def _clear(self):
        self.baseline = None
        self._display()

    def _keep(self):
        current = self.current
        try:
            key = self.store.save_av(current.data)
        except ValueError as exc:
            self.notice.setText(str(exc))
            return
        self.files.remove(current)
        if self.baseline is current:
            self.baseline = Evidence(key, f"Saved #{key}", current.data, current.result)
        self.refresh(select=key)

    def _remove(self):
        current = self.current
        if current.key < 0:
            self.files.remove(current)
        else:
            if (
                QMessageBox.question(
                    self,
                    "Remove AV result",
                    f"Remove {current.name} from local History?",
                    QMessageBox.Yes | QMessageBox.No,
                    QMessageBox.No,
                )
                != QMessageBox.Yes
            ):
                return
            try:
                self.store.delete_av(current.key)
            except ValueError as exc:
                self.notice.setText(str(exc))
                return
        if self.baseline and self.baseline.key == current.key:
            self.baseline = None
        self.refresh(self.page)

    def _export(self):
        current = self.current
        path, _ = QFileDialog.getSaveFileName(
            self,
            "Export original AV evidence",
            f"{current.result['source']}-av.json",
            "JSON (*.json)",
        )
        if not path:
            return
        target = QSaveFile(path)
        if (
            not target.open(QIODevice.WriteOnly)
            or target.write(current.data) != len(current.data)
            or not target.commit()
        ):
            self.notice.setText(f"Could not export AV evidence. {target.errorString()}")
            return
        self.notice.setText("Original AV JSON exported.")
