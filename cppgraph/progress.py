"""Index progress belongs to the parent process, including during native calls."""
from __future__ import annotations

import os
import shutil
import sys
import threading
import time
from pathlib import Path
from typing import TextIO


class IndexProgress:
    def __init__(self, quiet: bool, log_path: Path | None, interval: float = 10):
        self.console = None if quiet else sys.stderr
        self.tty = bool(self.console and self.console.isatty())
        self.path = log_path
        self.log: TextIO | None = None
        self.interval = interval
        self.stop = threading.Event()
        self.lock = threading.Lock()
        self.thread = None
        self.width = 0
        self.state = "Starting"
        self.started = self.changed = self.rendered = time.monotonic()

    def __enter__(self):
        if self.path:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            # Avoid appending to unrelated files such as CMakeLists.txt.
            if self.path.suffix.lower() != ".log" and self.path.is_file():
                with self.path.open("rb") as existing:
                    first = existing.readline(64)
                if first and b" Log: " not in first:
                    raise ValueError(f"Use a .log file or a new path for --log: {self.path}")
            self.log = self.path.open("a", encoding="utf-8", errors="backslashreplace")
        if self.console or self.log:
            self.thread = threading.Thread(target=self._heartbeat, daemon=True)
            self.thread.start()
        return self

    def __exit__(self, kind, exc, tb):
        self.stop.set()
        if self.thread:
            self.thread.join()
        if exc is not None:
            self.message(f"Stopped during {self.state}: {kind.__name__}: {exc}")
        if self.log:
            self.log.close()

    def _write_log(self, text: str):
        if self.log:
            print(time.strftime("%Y-%m-%d %H:%M:%S"), text, file=self.log, flush=True)

    def _display(self, text: str, live: bool = False):
        if not self.console:
            return
        if self.tty:
            if live:
                limit = max(20, shutil.get_terminal_size().columns - 2)
                if len(text) > limit:
                    text = text[:limit - 3] + "..."
            if self.width:
                text = "\r" + text.ljust(self.width)
            self.width = len(text.lstrip("\r")) if live else 0
        print(text, file=self.console, end="" if live and self.tty else "\n", flush=True)
        self.rendered = time.monotonic()

    def message(self, text: str, *, console: bool = True, log: bool = True):
        with self.lock:
            if log:
                self._write_log(text)
            if console:
                self._display(text)

    def stage(self, text: str):
        with self.lock:
            self.state = text
            self.changed = time.monotonic()
            self._write_log(text)
            self._display(f"cppgraph: {text}")

    def update(self, phase: str, done: int, total: int, path: str):
        if not (self.console or self.log):
            return
        with self.lock:
            now = time.monotonic()
            self.changed = now
            filled = 16 * done // total
            bar = "#" * filled + "-" * (16 - filled)
            self.state = f"{phase} [{bar}] {100 * done // total:3d}% {done}/{total}"
            if path:
                self.state += " " + os.path.basename(path)
            self._write_log(f"{phase} {done}/{total}" + (f" pending: {path}" if path else ""))
            if done in (0, total) or now - self.rendered >= (0.15 if self.tty else 5):
                self._display(f"{int(now - self.started)}s {self.state}", live=done < total)

    def _heartbeat(self):
        while not self.stop.wait(min(1, self.interval)):
            with self.lock:
                now = time.monotonic()
                if now - max(self.changed, self.rendered) < self.interval:
                    continue
                text = (f"{int(now - self.started)}s | waiting {int(now - self.changed)}s"
                        f" | {self.state}")
                self._write_log(text)
                self._display(text, live=True)
                self.rendered = now
