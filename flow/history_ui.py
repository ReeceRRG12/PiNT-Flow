"""Local result inspection, comparison and export. Selecting a record never runs it."""

import json
from pathlib import Path

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QFileDialog,
    QHeaderView,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QTabBar,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from .av_history_ui import AVHistory
from .chart import Timeline
from .comparison import compare, summarise
from .exchange import LIVE_NOTICE, source_label
from .model import Plan
from .storage import local_time
from .widgets import Task, button, combo, label, panel, row

_FORMATS = {
    "Run JSON": "json",
    "Summary CSV": "summary",
    "Intervals CSV": "intervals",
    "Print HTML": "html",
    "Raw iPerf3": "raw",
}
_PAGE = 25


def _table(headings, height):
    table = QTableWidget(0, len(headings))
    table.setHorizontalHeaderLabels(headings)
    table.setSelectionBehavior(QAbstractItemView.SelectRows)
    table.setSelectionMode(QAbstractItemView.SingleSelection)
    table.setTabKeyNavigation(False)
    table.setEditTriggers(QAbstractItemView.NoEditTriggers)
    table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
    table.verticalHeader().hide()
    table.verticalHeader().setDefaultSectionSize(32)
    table.setShowGrid(False)
    table.setAlternatingRowColors(True)
    table.setStyleSheet("QHeaderView::section {border-radius:0;padding:3px;} ")
    table.ensurePolished()
    table.setFixedHeight(height)
    return table


def _fill(table, rows):
    table.blockSignals(True)
    table.clearContents()
    table.setRowCount(len(rows))
    for i, values in enumerate(rows):
        for j, value in enumerate(values):
            table.setItem(i, j, QTableWidgetItem(str(value)[:250]))
    table.blockSignals(False)


def _mbps(value, sign=""):
    """Three significant figures, without scientific notation on multi-gigabit links."""
    return f"{value:{sign}.3g}" if abs(value) < 100 else f"{value:{sign}.0f}"


def _rate(stats):
    if not stats or not stats["count"]:
        return "Unavailable"
    return f"{_mbps(stats['median'])}   ·   n={stats['count']}\n{_mbps(stats['low'])} to {_mbps(stats['high'])}"


def _title(r):
    value = r.get("label") or r.get("profile")
    return value[:70] if isinstance(value, str) and value else "Unnamed"


def _state(r, separator="   ·   "):
    return source_label(r.get("source")) + separator + (r.get("outcome") or "unknown").title()


def _details(r):
    lines = [
        f"Run   {r['id']}    ·    Started (local)   {local_time(r)}",
        str(r.get("notes") or ""),
        *[str(w)[:400] for w in (r.get("warnings") or [])[:20]],
    ]
    if r.get("source") == "live":
        lines.insert(1, LIVE_NOTICE)
    for s in (r.get("summaries") or [])[:40]:
        lines.append(
            f"Run {s.get('repetition') or 1}   {s.get('direction')} {s.get('role')}   "
            + "   ·   ".join(
                (f"{s[k]:,}" if isinstance(s[k], int) else f"{s[k]:.6g}") + f" {unit}"
                for k, unit in [
                    ("mbps", "Mbps"),
                    ("seconds", "s"),
                    ("bytes", "bytes"),
                    ("retransmits", "retransmits"),
                    ("loss_percent", "% loss"),
                    ("jitter_ms", "ms jitter"),
                ]
                if isinstance(s.get(k), (float, int))
            )
        )
    for key in (
        "observed",
        "config",
        "path",
        "engine",
        "os",
        "host",
        "role",
        "app",
        "endpoint_id",
        "group_id",
        "experiment_id",
        "profile",
        "profile_revision",
        "beacon_code",
        "clock",
        "started",
        "ended",
    ):
        if r.get(key) is not None:
            lines.append(
                f"{key.replace('_', ' ').capitalize()}   {json.dumps(r[key], ensure_ascii=False)[:2000]}"
            )
    latency = r.get("latency") or {}
    if latency:
        lines.insert(
            2,
            "Latency   "
            + json.dumps(
                {k: v for k, v in latency.items() if k != "samples"}, ensure_ascii=False
            )[:3000],
        )
    if any(
        len(rows or []) > 4096
        for rows in (r.get("intervals"), latency.get("samples"), r.get("phases"))
    ):
        lines.insert(
            1,
            "Replay shows the last 4,096 entries of each series. Export JSON for the full record.",
        )
    lines.append(f"Raw captures retained   {len(r.get('raw') or [])}")
    return "\n".join(lines)[:30000]


def _replay(r):
    """Keep the most recent chart window. Full evidence remains in the archive."""
    events = []
    for key, values, clock in (
        ("phase", r.get("phases"), "at"),
        ("interval", r.get("intervals"), "end"),
        ("probe", (r.get("latency") or {}).get("samples"), "time"),
    ):
        for v in (values or [])[-4096:]:
            if key == "phase" and not isinstance(v.get("name"), str):
                continue
            if type(v.get(clock)) in (int, float):
                events.append((v[clock], key, v))
    # Stock captures may express omitted warm-up intervals relative to measurement start.
    if events and min(t for t, _, _ in events) < 0:
        shift = -min(t for t, _, _ in events)
        shifted = []
        for t, kind, item in events:
            fields = {"interval": ("start", "end"), "probe": ("time",), "phase": ("at",)}[kind]
            shifted.append((t + shift, kind, {**item, **{k: item[k] + shift for k in fields}}))
        events = shifted
    events.sort(key=lambda event: event[0])
    return events


class History(QWidget):
    def __init__(self, window):
        super().__init__()
        self.owner = window
        self.store = window.store
        self.job = self.current = self.baseline = None
        self.wanted = self.opening = None
        self.pending = ""
        self.waiting = []
        self.page = 0
        self.records = []
        self.playback = QTimer(self)
        self.playback.setInterval(200)
        self.playback.timeout.connect(self._tick)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        self.tabs = QTabBar()
        self.tabs.setAccessibleName("History type")
        self.tabs.addTab("Runs")
        self.tabs.addTab("AV results")
        outer.addWidget(self.tabs)
        self.runs = QWidget()
        outer.addWidget(self.runs)
        layout = QVBoxLayout(self.runs)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(16)
        self.search = QLineEdit()
        self.search.setPlaceholderText("Search history")
        self.search.setAccessibleName("Search run details")
        self.outcome = combo(
            [
                "All outcomes",
                "Completed",
                "Cancelled",
                "Partial",
                "Invalid",
                "Failed",
                "Stopped",
                "Missing",
                "Simulated",
            ]
        )
        self.outcome.setAccessibleName("Filter by outcome")
        self.source = combo(["All sources"])
        for source in ("live", "imported", "simulated", "unknown"):
            self.source.addItem(source_label(source), source)
        self.source.setAccessibleName("Filter by recorded source")
        self.debounce = QTimer(self)
        self.debounce.setSingleShot(True)
        self.debounce.timeout.connect(self.refresh)
        self.search.textChanged.connect(lambda: self.debounce.start(230))
        self.outcome.currentIndexChanged.connect(self.refresh)
        self.source.currentIndexChanged.connect(self.refresh)
        self.import_button = button("Import…", self._import, "primary")
        layout.addLayout(row(self.search, self.outcome, self.source, self.import_button))
        self.table = _table(["Run", "Started (local)", "Transport", "Source / outcome"], 176)
        self.table.verticalHeader().setDefaultSectionSize(48)
        self.table.setStyleSheet(self.table.styleSheet() + "QTableWidget {min-height:154px}")
        self.table.setAccessibleName("Local results, most recent first")
        self.table.currentCellChanged.connect(self._select)
        layout.addWidget(self.table)
        self.count = label("No results loaded", "muted", True)
        self.prev = button("Previous", lambda: self._page(-1))
        self.next = button("Next", lambda: self._page(1))
        self.prev.setEnabled(False)
        self.next.setEnabled(False)
        layout.addLayout(row(self.count, self.prev, self.next))

        self.compare_panel, box = panel()
        self.base_name = label("", "subtitle", True)
        box.addLayout(row(self.base_name, button("Clear baseline", lambda: self._pin(None))))
        self.delta = _table(["Mbps", "Baseline", "Selected", "Change"], 136)
        self.delta.verticalHeader().setDefaultSectionSize(46)
        self.delta.setAccessibleName("Median and range in Mbps, selected minus baseline")
        box.addWidget(self.delta)
        self.conditions = label("", "muted", True)
        box.addWidget(self.conditions)
        self.compare_panel.hide()
        layout.addWidget(self.compare_panel)

        self.card, box = panel()
        self.title = label("", "subtitle", True)
        self.subtitle = label("", "muted", True)
        box.addWidget(self.title)
        box.addWidget(self.subtitle)
        self.reuse = button("Use settings", self._reuse)
        self.pin = button("Set baseline", lambda: self._pin(self.current))
        box.addLayout(row(self.pin, self.reuse, None, button("Remove…", self._remove)))
        self.summary = label("", "subtitle", True)
        box.addWidget(self.summary)
        self.details = QPlainTextEdit()
        self.details.setReadOnly(True)
        self.details.setStyleSheet("QPlainTextEdit {min-height:120px}")
        self.details.setAccessibleName("Run evidence and settings")
        box.addWidget(self.details)
        self.chart = Timeline()
        box.addWidget(self.chart)
        self.replay = button("Replay", self._play)
        self.position = label("", "muted")
        box.addLayout(row(self.replay, self.position, None))
        self.kind = combo(list(_FORMATS))
        self.kind.setAccessibleName("Export format")
        self.redact = QCheckBox("Redact")
        self.redact.setChecked(True)
        self.export_button = button("Export…", self._export, "primary")
        self.redact.toggled.connect(self._formats)
        box.addLayout(row(self.kind, self.redact, None, self.export_button))
        layout.addWidget(self.card)
        self.card.hide()
        layout.addStretch()
        self.av = AVHistory(self.store, _table)
        outer.addWidget(self.av)
        self.av.hide()
        self.tabs.currentChanged.connect(self._switch)

    def _switch(self, index):
        self.playback.stop()
        self.debounce.stop()
        self.runs.setVisible(not index)
        self.av.setVisible(bool(index))
        if index:
            self.av.refresh(self.av.page, self.av.selected_key)
        else:
            self.catch_up()

    def keep_av(self, result, on_success, on_failure):
        try:
            data = json.dumps(result, allow_nan=False, ensure_ascii=False, indent=2).encode()
        except (ValueError, TypeError) as exc:
            on_failure(str(exc))
            return

        def kept(key):
            self.av.refresh(select=key)
            self.tabs.setCurrentIndex(1)
            on_success()

        self.av.save(data, kept, on_failure)

    def _work(self, fn, done):
        if self.job:
            # A test that ends while a question is open reloads the list. The answer waits.
            self.waiting.append((fn, done))
            return
        # Qt moves the focus off a control that is turned off. The table stays on, so that
        # arrow keys keep working. The rest get the focus back.
        before = QApplication.focusWidget()
        self.import_button.setEnabled(False)
        self.card.setEnabled(False)
        self.prev.setEnabled(False)
        self.next.setEnabled(False)
        moved = QApplication.focusWidget()

        def finish(result, error=False):
            self.job.deleteLater()
            self.job = None
            self.import_button.setEnabled(True)
            self.card.setEnabled(True)
            self._buttons()
            if before and before is not moved and QApplication.focusWidget() is moved:
                before.setFocus()
            if error:
                self.count.setText(str(result)[:180])
                self.owner.notice(result)
            else:
                done(result)
            if self.waiting and not self.job:
                self._work(*self.waiting.pop(0))
            elif self.pending and not self.job:
                self._load(keep=self.pending == "keep")
            elif self.wanted != self.opening and not self.job:
                self._select(self.table.currentRow())

        self.job = Task(self).start(lambda _: fn(), finish, lambda error: finish(error, True))

    def refresh(self):
        if self.tabs.currentIndex():
            self.av.refresh(self.av.page, self.av.selected_key)
        else:
            self._load()

    def catch_up(self):
        """Add new results without closing the one that is open."""
        self._load(keep=True)

    def _load(self, keep=False):
        if self.job:
            self.pending = "keep" if keep and self.pending != "all" else "all"
            return
        self.pending = ""
        query = self.search.text().strip()
        status = self.outcome.currentText().lower() if self.outcome.currentIndex() else ""
        source = self.source.currentData()
        rid = self.current["id"] if keep and self.current else None
        self.count.setText("Loading history…")

        def search():
            records = [
                r
                for r in self.store.list_runs(query, status)
                if not source or (r.get("source") or "unknown") == source
            ]
            # The open run may have gained notes or lost its raw captures.
            fresh = self.store.read(rid) if any(r["id"] == rid for r in records) else None
            return records, fresh, _details(fresh) if fresh else ""

        def show(result):
            self.records, fresh, text = result
            for i, record in enumerate(self.records):
                if keep and record["id"] == self.wanted:
                    self.page, index = divmod(i, _PAGE)
                    self._list(index)
                    if fresh and self.current and self.current["id"] == rid == self.wanted:
                        self._renew(fresh, text)
                    self._select(index)
                    return
            self.page = 0
            self._page(0)

        self._work(search, show)

    def _buttons(self):
        self.prev.setEnabled(self.page > 0)
        self.next.setEnabled((self.page + 1) * _PAGE < len(self.records))

    def _page(self, step):
        self.page += step
        self.playback.stop()
        self.card.hide()
        self.current = self.wanted = self.opening = None
        self.delta.hide()
        self.conditions.hide()
        if self._list() and not self.job:
            self._select(0)

    def _list(self, index=0):
        """Fill the table and mark one row without opening it."""
        self._buttons()
        start = self.page * _PAGE
        records = self.records[start : start + _PAGE]
        _fill(
            self.table,
            [
                (
                    _title(r),
                    local_time(r, sep="\n"),
                    " · ".join(
                        str((r.get("config") or {}).get(k) or "?")
                        for k in ("protocol", "direction")
                    ),
                    _state(r, "\n"),
                )
                for r in records
            ],
        )
        if records:
            self.count.setText(f"{start + 1} to {start + len(records)} of {len(self.records)}")
            self.table.blockSignals(True)
            self.table.setCurrentCell(index, 0)
            self.table.blockSignals(False)
        else:
            self.count.setText("No matches. Clear filters, run a test or import JSON.")
        return bool(records)

    def _select(self, index, *_):
        if index < 0:
            return
        rid = self.wanted = self.records[self.page * _PAGE + index]["id"]
        if self.job or (self.current and self.current["id"] == rid):
            return  # Arrow keys can outrun the archive. The newest choice opens next.
        self.opening = rid
        self.playback.stop()
        self.card.hide()
        self.current = None
        self.delta.hide()
        self.conditions.hide()

        def read():
            record = self.store.read(rid)
            return record, _details(record), _replay(record)

        def show(result):
            if self.wanted == rid:
                self._display(result)

        self._work(read, show)

    def _renew(self, record, text):
        """Update the open run in place. A replay, its position and the chart carry on."""
        self.current = record
        if self.details.toPlainText() != text:
            position = self.details.verticalScrollBar().value()
            self.details.setPlainText(text)
            self.details.verticalScrollBar().setValue(position)
        self._formats()

    def _display(self, result):
        self.current, text, self.events = result
        r = self.current
        self.title.setText(_title(r))
        self.subtitle.setText(_state(r).upper() + "    ·    Started (local) " + local_time(r))
        self.details.setPlainText(text)
        self.summary.setText(
            "    ·    ".join(
                f"{d.title()} {role}    {_mbps(s['median'])} Mbps median, n={s['count']}, range {_mbps(s['low'])} to {_mbps(s['high'])}"
                for (d, role), s in summarise(r).items()
                if s["count"]
            )
            or "No throughput measurement"
        )
        complete = set(r.get("config") or {}) == set(Plan.__dataclass_fields__)
        self.reuse.setEnabled(complete)
        self.reuse.setToolTip(
            "" if complete else "The run does not contain a full test configuration."
        )
        self._formats()
        self.card.show()
        self._pin(self.baseline)
        self.length = max(r.get("elapsed") or 0, self.events[-1][0] if self.events else 0)
        self.replay.setEnabled(bool(self.events) and 0 < self.length <= 86400)
        self.chart.clear()
        self.cursor = 0
        self._tick(self.length)
        self.layout().activate()

    def _tick(self, at=None):
        self.time = min(self.length, self.time + 0.2) if at is None else at
        while self.cursor < len(self.events) and self.events[self.cursor][0] <= self.time:
            t, kind, event = self.events[self.cursor]
            if kind == "phase":
                self.chart.phase(event["name"][:40], t)
            elif kind == "probe":
                self.chart.sample(event)
            else:
                self.chart.point(event)
            self.cursor += 1
        self.chart.elapsed(self.time)
        self.position.setText(
            f"Local replay   {self.time:.1f} / {self.length:.1f} s"
            if self.events
            else "No timeline available"
        )
        if self.time >= self.length:
            self.playback.stop()
            self.replay.setText("Replay")

    def _play(self):
        if self.playback.isActive():
            self.playback.stop()
            self.replay.setText("Resume")
            return
        if self.time >= self.length:
            self.chart.clear()
            self.cursor = 0
            self._tick(0)
        self.playback.start()
        self.replay.setText("Pause")

    def _pin(self, r):
        self.baseline = (
            {
                k: v
                for k, v in r.items()
                if k not in ("raw", "latency", "intervals", "phases", "legs")
            }
            if r
            else None
        )
        self.compare_panel.setVisible(bool(r))
        if not r:
            return
        self.base_name.setText(
            f"Baseline   {_title(r)}   ·   {source_label(r.get('source')).upper()}"
            f"   ·   Started (local) {local_time(r)}"
        )
        same = r["id"] == self.current["id"]
        self.delta.setVisible(not same)
        self.conditions.show()
        if same:
            self.conditions.setText(
                "Select another run to compare median throughput and range."
            )
            return
        result = compare(r, self.current)
        rows = []
        for item in result["rows"]:
            change = (
                "Unavailable" if item["delta"] is None else f"{_mbps(item['delta'], '+')} Mbps"
            )
            if item["percent"] is not None:
                change += f"\n{item['percent']:+.2f}%"
            rows.append(
                (
                    item["direction"].title() + "\n" + item["role"],
                    _rate(item["baseline"]),
                    _rate(item["selected"]),
                    change,
                )
            )
        _fill(self.delta, rows)
        self.delta.setStyleSheet(
            "QHeaderView::section {border-radius:0;padding:3px;} QTableWidget {min-height:"
            + str(36 + 46 * len(rows))
            + "px}"
        )
        self.delta.setFixedHeight(52 + 46 * len(rows))
        details = result["reasons"] + [
            f"{i['direction']} {i['role']}   {i['reason']}"
            for i in result["rows"]
            if i["reason"]
        ]
        details.append("Median and range in Mbps. Change is selected minus baseline.")
        if result["changes"]:
            details.append("Changed conditions   " + ", ".join(result["changes"]))
        self.conditions.setText("\n".join(details))

    def _formats(self):
        raw = bool(self.current and self.current.get("raw") and not self.redact.isChecked())
        if raw and any(i.get("truncated") for i in self.current["raw"]):
            raw = False
        if not raw and self.kind.currentIndex() == 4:
            self.kind.setCurrentIndex(0)
        self.kind.model().item(4).setEnabled(raw)

    def _reuse(self):
        try:
            self.owner.reuse(self.current)
        except (ValueError, TypeError, KeyError) as e:
            self.owner.notice(f"Cannot reuse these settings. {e}")

    def _remove(self):
        rid = self.current["id"]
        if (
            QMessageBox.question(
                self,
                "Remove run",
                "Remove this run and its raw captures from local history?",
                QMessageBox.Yes | QMessageBox.No,
                QMessageBox.No,
            )
            == QMessageBox.Yes
        ):
            if self.baseline and self.baseline["id"] == rid:
                self._pin(None)
            self._work(lambda: self.store.delete(rid), lambda _: self.refresh())

    def _import(self):
        name, _ = QFileDialog.getOpenFileName(
            self, "Import a saved run or stock iPerf3 JSON", "", "JSON (*.json)"
        )
        if not name:
            return

        def read():
            from .exchange import load

            record = load(Path(name))
            self.store.save(record)
            return record["source"]

        def imported(source):
            self.owner.notice(
                "Imported run marked LIVE. Origin unverified."
                if source == "live"
                else "Run added to local history."
            )
            self.refresh()

        self._work(read, imported)

    def _export(self):
        r = self.current
        rid = r["id"]
        kind = _FORMATS[self.kind.currentText()]
        redact = self.redact.isChecked()
        suffix = {"summary": "csv", "intervals": "csv"}.get(kind, kind)
        if kind == "raw":
            suffix = "zip" if len(r["raw"]) > 1 else r["raw"][0]["format"]
        name, _ = QFileDialog.getSaveFileName(
            self,
            "Export this run",
            f"measurement-{kind}.{suffix}",
            f"{suffix.upper()} (*.{suffix})",
        )
        if not name:
            return

        def save():
            from .exchange import export

            # The archive can change while the file dialogue is open.
            current = self.store.read(rid)
            if kind == "raw" and not current.get("raw"):
                raise ValueError("The raw capture is no longer in History.")
            export(current, Path(name), kind, redact=redact)

        self._work(save, lambda _: self.owner.notice(f"Exported to {name}"))
