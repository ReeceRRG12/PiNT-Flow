"""Read-only AV inspection. Open files stay temporary until explicitly kept."""

import os
import stat
from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import QEvent, QIODevice, QSaveFile, QSignalBlocker, Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QFileDialog,
    QHeaderView,
    QMessageBox,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from .av_history import AV_MAX_BYTES, compare_results, parse_result
from .exchange import source_label
from .storage import local_time
from .widgets import Task, button, label, row, wrap_names

_PAGE = 25


@dataclass(frozen=True)
class Evidence:
    key: int  # Positive archive ID, negative temporary file ID.
    name: str
    data: bytes
    result: dict

    @property
    def title(self):
        return f"File {-self.key} · {self.name[:80]}" if self.key < 0 else self.name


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


def _read_page(store, page, select):
    # Parse at most one page off the UI thread. Arrow keys then need no further I/O.
    page, rows, total = store.av_page(page, _PAGE, select)
    saved = {}
    for key, summary, data in rows:
        try:
            result = parse_result(data)
        except ValueError:
            saved[key] = (None, "Unreadable")
            continue
        evidence = Evidence(key, f"Saved #{key}", data, result)
        when = "Bad summary"
        if (
            summary
            and summary["source"] == result["source"]
            and summary["profile"] == result["settings"]["profile"]
            and summary["reverse"] == result["settings"]["reverse"]
            and summary["outcome"] == result["outcome"]
        ):
            when = local_time({"started": summary["kept"]}, sep="\n")
        saved[key] = (evidence, when)
    return page, saved, total


class AVHistory(QWidget):
    review_requested = Signal()

    def __init__(self, store, table):
        super().__init__()
        self.store = store
        self.page = 0
        self.files = []
        self.current = self.baseline = None
        self.selected_key = None
        self.saved = {}
        self.keys = []
        self.job = None
        self.waiting = []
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

    @property
    def busy(self):
        return self.job is not None or bool(self.waiting)

    def _work(self, message, fn, done, failed=None):
        """Serialise archive work without disabling navigation or the global Stop."""
        if self.job:
            # A finished test can be kept while an earlier archive task is pending.
            self.waiting.append((message, fn, done, failed))
            return
        before = QApplication.focusWidget()
        self.setEnabled(False)
        moved = QApplication.focusWidget()
        self.notice.setText(message)

        def finish(value, error=False):
            self.job.deleteLater()
            self.job = None
            self.setEnabled(True)
            if before and before is not moved and QApplication.focusWidget() is moved:
                before.setFocus()
            if error:
                self.notice.setText(value[:180])
                if failed:
                    failed(value)
            else:
                done(value)
            if self.waiting and not self.job:
                self._work(*self.waiting.pop(0))

        self.job = Task(self).start(lambda _: fn(), finish, lambda e: finish(e, True))

    def save(self, data, done, failed=None):
        self._work("Keeping AV result…", lambda: self.store.save_av(data), done, failed)

    def refresh(self, page=0, select=None, *, swap=None, review=False):
        if self.job:
            # Re-entering History must not queue up duplicate reads or lose a pending save.
            return

        def show(result):
            page, saved, total = result
            if swap:
                if select not in saved or not saved[select][0]:
                    self.notice.setText(f"Saved #{select} is no longer available.")
                    return
                self.baseline = swap
            self._list(page, saved, total, select)
            if review and self.isVisible():
                self.details.setFocus()

        def failed(message):
            error = f"Saved AV results unavailable. {message}"
            if swap:
                self.notice.setText(error)
            else:
                self._list(0, {}, 0, select, error)
                if review and self.isVisible():
                    self.details.setFocus()

        self._work(
            "Loading AV results…", lambda: _read_page(self.store, page, select), show, failed
        )

    def _list(self, page, saved, total, select, error=""):
        self.page = page
        self.saved = saved
        rows = [(f.key, f"File {-f.key}\n{f.name}", f) for f in self.files]
        rows.extend((key, f"#{key}  {when}", item) for key, (item, when) in saved.items())
        self.previous.setVisible(total > _PAGE)
        self.next.setVisible(total > _PAGE)
        self.previous.setEnabled(page > 0)
        self.next.setEnabled((page + 1) * _PAGE < total)
        self.count = error or (
            f"{len(self.files)} open · {total} kept locally"
            + (" · Local times show when kept" if total else "")
            if rows
            else "No AV results yet. Open a file or keep a finished AV test."
        )
        self.keys = [r[0] for r in rows]
        with QSignalBlocker(self.listing):
            self.listing.clearContents()
            self.listing.setRowCount(len(rows))
            for i, (_, name, item) in enumerate(rows):
                values = (name, "", "", "")
                if item:
                    r, settings = item.result, item.result["settings"]
                    values = (
                        name,
                        source_label(r["source"]),
                        settings["profile"],
                        ("Reverse" if settings["reverse"] else "Forward") + "\n" + r["outcome"],
                    )
                for j, value in enumerate(values):
                    self.listing.setItem(i, j, QTableWidgetItem(value))
            index = self.keys.index(select) if select in self.keys else 0
            if rows:
                self.listing.setCurrentCell(index, 0)
        self._select(index if rows else -1)

    def _select(self, index, *_):
        self.notice.setText(self.count)
        self.selected_key = None
        self.current = None
        if index >= 0:
            key = self.selected_key = self.keys[index]
            if key < 0:
                self.current = next(f for f in self.files if f.key == key)
            else:
                self.current, when = self.saved[key]
                if not self.current:
                    self.notice.setText(
                        f"Cannot read saved #{key}. Remove it or select another result."
                    )
                elif when == "Bad summary":
                    self.notice.setText(
                        f"Damaged summary for #{key}. Showing original evidence."
                    )
        self._display()

    def _display(self):
        base, current = self.baseline, self.current
        self.pin.setEnabled(bool(current and (not base or current.key != base.key)))
        self.keep.setEnabled(bool(current and current.key < 0))
        self.export.setEnabled(bool(current))
        self.remove.setEnabled(self.selected_key is not None)
        self.remove.setText("Close file" if current and current.key < 0 else "Remove…")
        self.clear.setVisible(bool(base))
        self.baseline_name.setVisible(bool(base))
        self.summary.setVisible(bool(current))
        self.details.setVisible(bool(current))
        if base:
            self.baseline_name.setText(wrap_names(f"Baseline · {base.title}"))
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
                wrap_names(f"Baseline · {base.title}\nSelected · {current.title}")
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
        first = self.next_file
        # Validate the whole selection before replacing even temporary evidence.
        self._work(
            "Opening AV results…",
            lambda: [open_evidence(Path(p), first - i) for i, p in enumerate(paths)],
            self._opened,
            lambda message: self.notice.setText(f"Nothing opened. {message[:180]}"),
        )

    def _opened(self, files):
        self.next_file -= len(files)
        if len(files) == 2:
            self.baseline = files[0]
        elif self.baseline is None and self.current and self.current.key < 0:
            self.baseline = self.current
        self.files = [files[-1]]
        if self.baseline and self.baseline.key < 0:
            self.files.append(self.baseline)
        self.refresh(select=files[-1].key, review=True)

    def _pin(self):
        previous = self.baseline
        if previous and previous.key not in self.keys:
            self.refresh(select=previous.key, swap=self.current)
            return
        self.baseline = self.current
        if previous:
            self.listing.setCurrentCell(self.keys.index(previous.key), 0)
        else:
            self._display()

    def _clear(self):
        self.baseline = None
        self._display()

    def _keep(self):
        current = self.current

        def kept(key):
            self.files.remove(current)
            if self.baseline is current:
                self.baseline = Evidence(key, f"Saved #{key}", current.data, current.result)
            self.refresh(select=key)

        self.save(current.data, kept)

    def _remove(self):
        key = self.selected_key

        def removed(_):
            if self.baseline and self.baseline.key == key:
                self.baseline = None
            self.refresh(self.page)

        if key < 0:
            self.files.remove(self.current)
            removed(None)
        elif (
            QMessageBox.question(
                self,
                "Remove AV result",
                f"Remove Saved #{key} from local History?",
                QMessageBox.Yes | QMessageBox.No,
                QMessageBox.No,
            )
            == QMessageBox.Yes
        ):
            self._work("Removing AV result…", lambda: self.store.delete_av(key), removed)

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

        def write():
            target = QSaveFile(path)
            if (
                not target.open(QIODevice.WriteOnly)
                or target.write(current.data) != len(current.data)
                or not target.commit()
            ):
                raise ValueError(f"Could not export AV evidence. {target.errorString()}")

        self._work(
            "Exporting AV result…",
            write,
            lambda _: self.notice.setText("Original AV JSON exported."),
        )
