# ruff: noqa: E402
"""Save local views with isolated preferences. Does not start a listener."""

import os
import sys
import tempfile
import time
from pathlib import Path

root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtWidgets import QApplication

from flow.desktop import Window
from flow.widgets import theme

if __name__ == "__main__":
    app = QApplication([])
    app.setStyle("Fusion")
    out = root / ".local/shots"
    out.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["FLOW_HOME"] = tmp
        w = Window(sys.argv[1] if len(sys.argv) > 1 else tmp + "/missing")
        w.show()
        for size, light in [((1140, 810), False), ((850, 615), True)]:
            w.resize(*size)
            w.setStyleSheet(theme(light))
            w.client.chart.set_light(light)
            for i in range(w.pages.count()):
                w.group.button(i).click()
                for _ in range(4):
                    app.processEvents()
                    time.sleep(0.025)
                w.grab().save(str(out / f"{w.title.text()}-{size[0]}.png"))
        w.close()
