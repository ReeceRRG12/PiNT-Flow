"""Exercise only an explicitly supplied local engine and ephemeral loopback ports."""

# ruff: noqa: E402
import os
import sys
import time
from pathlib import Path
from tempfile import TemporaryDirectory

root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root))
os.environ["QT_QPA_PLATFORM"] = "offscreen"
from PySide6.QtWidgets import QApplication

from flow.desktop import Window
from flow.exchange import load
from flow.model import Plan
from flow.pilot import free_ports
from flow.safety import require_live
from flow.server import Server


def pump(duration):
    deadline = time.monotonic() + duration
    while time.monotonic() < deadline:
        app.processEvents()
        time.sleep(0.01)


if __name__ == "__main__":
    require_live()
    app = QApplication([])
    app.setStyle("Fusion")
    out = root / ".local/shots"
    out.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory() as tmp:
        os.environ["FLOW_HOME"] = tmp
        w = Window(sys.argv[1])
        w.show()
        w.client.transport.setCurrentText("iPerf3")
        engine = w.stock_engine()
        if not engine:
            raise RuntimeError("The selected engine is unavailable.")
        port = free_ports(1)
        server = Server(engine, port=port, mode="timed", seconds=18)
        try:
            server.start()
            w.client.apply(
                Plan(
                    port=port,
                    duration=3,
                    rate=5,
                    interval=0.5,
                    direction="sequential",
                    probe="127.0.0.1",
                )
            )
            w.client.start.click()
            pump(5.1)
            w.grab().save(str(out / "Live.png"))
            pump(2.7)
            assert w.client.state.text() == "Completed", w.client.detail.text()
            assert w.store.list_runs()
            for file in (root / "docs/integration/examples").glob("simulated-client-*.json"):
                w.store.save(load(file))
            w.group.button(3).click()
            pump(0.7)
            w.history.pin.click()
            w.history.table.setCurrentCell(1, 0)
            pump(0.6)
            assert w.history.compare_panel.isVisible()
            w.grab().save(str(out / "Comparison.png"))
            w.group.button(0).click()
            w.client.fail("iPerf3 unavailable. Select a trusted local executable in Settings.")
            pump(0.12)
            w.grab().save(str(out / "Error.png"))
        finally:
            server.stop()
            w.close()
