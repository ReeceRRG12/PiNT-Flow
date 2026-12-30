"""Single owner, concurrent bounded capture and cancellation of child processes."""

import os
import signal
import subprocess
import threading
from collections.abc import Callable

import psutil

from .safety import require_live

NOT_STOPPED = "Flow could not confirm that iPerf3 stopped. It may still be running."
STILL_RUNNING = (
    "This computer can't start another test yet. "
    "iPerf3 from an earlier one may still be running."
)


class StopError(RuntimeError):
    """iPerf3 outlived an attempt to stop it. Flow holds on to it for another."""


def stop_signals() -> list[int]:
    """Signals that end a command cleanly. iPerf3 would outlive Flow if a closed terminal
    or lost SSH session killed it. An ignored hang-up stays ignored, so nohup still works."""
    signals = [signal.SIGINT, signal.SIGTERM]
    hangup = getattr(signal, "SIGHUP", None)
    if hangup is not None and signal.getsignal(hangup) != signal.SIG_IGN:
        signals.append(hangup)
    return signals


class Managed:
    def __init__(
        self,
        args: list[str],
        on_line: Callable[[str], None] | None = None,
        limit: int = 64 << 20,
    ):
        # The longest test Flow accepts runs both ways on 16 streams for 10 minutes. It writes
        # about 32 MiB, or 45 MiB from an iPerf3 before 3.17.
        self.limit = limit
        self.args = list(args)
        self.callback = on_line
        self.child = None
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._threads = []
        self._out = bytearray()
        self._err = bytearray()
        self.truncated = False
        self.error = ""

    @property
    def stdout(self):
        return self._out.decode("utf8", "replace")

    @property
    def stderr(self):
        return self._err.decode("utf8", "replace")

    @property
    def pid(self):
        return self.child.pid if self.child else 0

    def _read(self, stream, buf, limit, callback):
        pending = bytearray()
        with stream:
            while data := stream.read1(65536):
                if len(buf) + len(data) > limit:
                    self.truncated = True
                buf.extend(data[: limit - len(buf)])
                if callback:
                    pending += data
                    lines = ()
                    if b"\n" in data:
                        *lines, rest = bytes(pending).split(b"\n")
                        pending = bytearray(rest)
                    # A managed run ends with the server's whole report on one line. That passes
                    # 1 MiB in a long test, so only the capture limit applies.
                    if len(pending) > limit:
                        self.error = "Oversized engine event"
                        callback = None
                        continue
                    for line in lines:
                        try:
                            callback(line.removesuffix(b"\r").decode("utf8", "replace"))
                        except Exception as exc:
                            self.error = str(exc)
                            callback = None
                            break
        if callback and pending:
            try:
                callback(pending.decode("utf8", "replace"))
            except Exception as exc:
                self.error = str(exc)

    def start(self):
        require_live()
        with self._lock:
            if self.child or self._stop.is_set():
                raise RuntimeError("Cancelled or already started")
            opts = (
                {
                    "creationflags": subprocess.CREATE_NEW_PROCESS_GROUP
                    | subprocess.CREATE_NO_WINDOW
                }
                if os.name == "nt"
                else {"start_new_session": True}
            )
            self.child = subprocess.Popen(
                self.args,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                **opts,
            )
            try:
                for stream, buf, limit, cb in (
                    (self.child.stdout, self._out, self.limit, self.callback),
                    (self.child.stderr, self._err, 65536, None),
                ):
                    t = threading.Thread(
                        target=self._read, args=(stream, buf, limit, cb), daemon=True
                    )
                    t.start()
                    self._threads.append(t)
            except BaseException:
                # Failure to create a reader leaves no caller holding the process.
                self.child.kill()
                self.wait(2)
                for stream in (self.child.stdout, self.child.stderr):
                    stream.close()
                raise
        return self

    def poll(self):
        return self.child.poll() if self.child else None

    def wait(self, timeout=None):
        code = self.child.wait(timeout)
        for t in self._threads:
            t.join(0.5)
        return code

    def stop(self):
        self._stop.set()
        with self._lock:
            if not self.child or self.poll() is not None:
                return
            try:
                tree = psutil.Process(self.pid).children(recursive=True)
            except psutil.Error:
                tree = []
            try:
                if os.name == "nt":
                    self.child.send_signal(signal.CTRL_BREAK_EVENT)
                else:
                    os.killpg(self.pid, signal.SIGINT)
            except OSError:
                self.child.terminate()
            try:
                self.child.wait(0.8)
            except subprocess.TimeoutExpired:
                self.child.kill()
            for child in reversed(tree):
                try:
                    child.kill()
                except psutil.NoSuchProcess:
                    pass
            self.wait(2)


_held: list[Managed] = []
_held_lock = threading.Lock()


def stop(process: Managed) -> None:
    """Stop a helper and confirm that it has gone. One that stays is held for another try."""
    try:
        process.stop()
    except (OSError, RuntimeError, psutil.Error, subprocess.TimeoutExpired):
        pass  # Only its exit decides. The error can hold a command line, so leave it out.
    if process.child is None or process.poll() is not None:
        return
    with _held_lock:
        if process not in _held:
            _held.append(process)
    raise StopError(NOT_STOPPED)


def held() -> bool:
    """Whether a helper that would not stop is still running. One can end at any time."""
    with _held_lock:
        _held[:] = [process for process in _held if process.poll() is None]
        return bool(_held)


def stop_held() -> bool:
    """Try each one again, away from the interface. This can take three seconds each."""
    with _held_lock:
        waiting = list(_held)
    for process in waiting:
        try:
            stop(process)
        except StopError:
            pass
    return not held()


def require_stopped() -> None:
    """Traffic from an earlier test would affect the next one."""
    if held():
        raise ValueError(STILL_RUNNING)
