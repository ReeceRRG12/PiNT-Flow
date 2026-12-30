"""One Stop request window per desktop link measurement."""

import threading


class MeasurementStop(threading.Event):
    """Serialise Stop with the engine's final cancellation check."""

    def __init__(self, on_finish=None):
        super().__init__()
        self._finish_lock = threading.Lock()
        self._finished = False
        self._on_finish = on_finish

    @property
    def finished(self):
        with self._finish_lock:
            return self._finished

    def set(self):
        with self._finish_lock:
            if not self._finished:
                super().set()

    def finish(self):
        with self._finish_lock:
            if self._finished:
                return self.is_set()
            self._finished = True
            cancelled = self.is_set()
            notify, self._on_finish = self._on_finish, None
        if notify:
            notify(self)
        return cancelled


def finish_measurement(cancel):
    # CLI and managed tests may reuse a normal Event across measurements.
    if isinstance(cancel, MeasurementStop):
        return cancel.finish()
    return cancel.is_set()
