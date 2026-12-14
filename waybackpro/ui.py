from __future__ import annotations

import os
import re
import shutil
import sys
import threading
import time
from datetime import datetime

from .i18n import Translation, english, join_messages, t

_COLORS = {
    "ok": "\033[32m",
    "err": "\033[31m",
    "warn": "\033[33m",
    "info": "\033[36m",
    "dim": "\033[2m",
    "bold": "\033[1m",
}
_RESET = "\033[0m"

# Archived text may contain terminal control sequences.
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")


def clean(text: str) -> str:
    return _CONTROL_RE.sub("", text)


def _setup_console() -> None:
    for stream in (sys.stdout, sys.stderr):
        if not hasattr(stream, "reconfigure"):
            continue
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (OSError, ValueError):
            continue
    if os.name == "nt":
        os.system("")  # enables ANSI escape sequences on the Windows console


class UI:
    def __init__(self, verbose: bool = False, quiet: bool = False):
        _setup_console()
        self.lock = threading.RLock()
        self.verbose = verbose
        self.quiet = quiet
        self.tty = sys.stdout.isatty()
        self.color = self.tty and not os.environ.get("NO_COLOR")
        self.status = ""
        self._log = None

    def open_log(self, path) -> None:
        with self.lock:
            if self._log:
                self._log.close()
            self._log = open(path, "a", encoding="utf-8")
            self._log.write(f"\nSession {datetime.now():%Y-%m-%d %H:%M:%S}\n")

    def close(self) -> None:
        with self.lock:
            self.end_status()
            if self._log:
                self._log.close()
                self._log = None

    def _paint(self, text: str, color: str | None) -> str:
        if color and self.color:
            return f"{_COLORS[color]}{text}{_RESET}"
        return text

    def _write_log(self, level: str, msg: str) -> None:
        if self._log:
            text = clean(str(english(msg))).lstrip("\n")
            self._log.write(f"{datetime.now():%H:%M:%S} [{level}] {text}\n")
            self._log.flush()

    def emit(self, msg: str, color: str | None = None, level: str = "INFO", console: bool = True) -> None:
        with self.lock:
            self._write_log(level, msg)
            if not console or self.quiet:
                return
            msg = clean(str(msg))
            if self.tty and self.status:
                sys.stdout.write("\r\033[K")
            sys.stdout.write(self._paint(msg, color) + "\n")
            if self.tty and self.status:
                sys.stdout.write(self._fit(self.status))
            sys.stdout.flush()

    def ok(self, msg):
        self.emit(msg, "ok", "OK")

    def err(self, msg):
        self.emit(msg, "err", "ERROR")

    def warn(self, msg):
        self.emit(msg, "warn", "WARN")

    def info(self, msg):
        self.emit(msg, "info", "INFO")

    def plain(self, msg=""):
        self.emit(msg)

    def title(self, msg):
        self.emit(join_messages("\n", msg), "bold")

    def debug(self, msg):
        self.emit(msg, "dim", "DEBUG", console=self.verbose)

    def _fit(self, text: str) -> str:
        cols = shutil.get_terminal_size((100, 20)).columns
        return text[: max(10, cols - 1)]

    def set_status(self, text: str) -> None:
        text = clean(text)
        with self.lock:
            self.status = text
            if self.tty and not self.quiet:
                sys.stdout.write("\r\033[K" + self._paint(self._fit(text), "dim"))
                sys.stdout.flush()

    def end_status(self) -> None:
        with self.lock:
            if self.tty and self.status and not self.quiet:
                sys.stdout.write("\r\033[K")
                sys.stdout.flush()
            self.status = ""


def summary_table(groups) -> list[str]:
    headings = (t("Type"), t("Total"), t("Saved"), t("Pending"), t("Failed"), t("Empty"), t("Missing"), t("Skipped"))
    rows = [headings]
    for label, counts in groups:
        values = (sum(counts.values()), counts.get("ok", 0), counts.get("pending", 0), counts.get("failed", 0),
                  counts.get("empty", 0), counts.get("no_capture", 0) + counts.get("missing", 0), counts.get("skipped", 0))
        rows.append((label, *map(str, values)))
    widths = [max(map(len, column)) for column in zip(*rows)]
    # Two spaces between columns, plus the two-space indent added by the CLI.
    if sum(widths) + 2 * len(widths) > shutil.get_terminal_size((100, 20)).columns:
        lines = []
        for row in rows[1:]:
            lines.append(row[0])
            for index, (heading, count) in enumerate(zip(headings[1:], row[1:])):
                if index < 2 or count != "0":
                    lines.append(Translation(f"  {heading:<12} {count}", f"  {english(heading):<12} {count}"))
        return lines

    def render(row):
        return "  ".join(text.rjust(width) if i else text.ljust(width)
                         for i, (text, width) in enumerate(zip(row, widths)))

    return [Translation(render(row), render(map(english, row))) for row in rows]


def fmt_duration(seconds: float) -> str:
    seconds = int(max(0, seconds))
    if seconds < 60:
        return f"{seconds}s"
    if seconds < 3600:
        return f"{seconds // 60}m{seconds % 60:02d}s"
    return f"{seconds // 3600}h{(seconds % 3600) // 60:02d}m"


class Clock:
    def __init__(self):
        self.t0 = time.monotonic()

    def elapsed(self) -> float:
        return time.monotonic() - self.t0
