"""Terminal output of the command line: colour, short paths, step lines.

Colour is plain ANSI, only on a terminal, and never when NO_COLOR is set (https://no-color.org) or TERM is
"dumb". On Windows the console is switched to ANSI mode once; no extra package is needed.
"""

from __future__ import annotations

import os
import sys
import time
from pathlib import Path

CODES = {"red": "31", "green": "32", "yellow": "33", "dim": "2", "bold": "1"}
WORDS = {"ERROR": "red", "MISSING": "red", "FAIL": "red", "NEEDS YOU": "yellow", "OPTIONAL": "yellow",
         "OK": "green", "PASS": "green", "READY": "green"}
_windows_ready = False


def color_on(stream=None) -> bool:
    stream = stream or sys.stdout
    if os.environ.get("NO_COLOR", "") != "" or os.environ.get("TERM") == "dumb":
        return False
    try:
        if not stream.isatty():
            return False
    except (AttributeError, ValueError):
        return False
    return _enable_windows()


def _enable_windows() -> bool:
    global _windows_ready
    if os.name != "nt" or _windows_ready:
        return True
    try:
        import ctypes

        kernel = ctypes.windll.kernel32
        handle = kernel.GetStdHandle(-11)  # standard output
        mode = ctypes.c_uint32()
        if kernel.GetConsoleMode(handle, ctypes.byref(mode)):
            kernel.SetConsoleMode(handle, mode.value | 0x0004)  # ENABLE_VIRTUAL_TERMINAL_PROCESSING
        _windows_ready = True
    except (AttributeError, OSError):
        return False
    return True


def paint(text: str, color: str, stream=None) -> str:
    if not color_on(stream):
        return text
    return f"\033[{CODES[color]}m{text}\033[0m"


def word(text: str, width: int = 0, stream=None) -> str:
    """A status word (ERROR, OK, NEEDS YOU, ...) in its colour, padded to `width`."""
    padded = text.ljust(width)
    color = WORDS.get(text.strip())
    return paint(padded, color, stream) if color else padded


def error(prefix: str, message: str) -> str:
    """'fit: ERROR <message>' with ERROR in red."""
    return f"{prefix}: {word('ERROR')} {message}"


def rel(path: Path | str | None, *bases: Path | None) -> str:
    """The path relative to the first base that contains it (the workspace, the data folder), else as it is."""
    if path is None:
        return ""
    p = Path(path)
    for base in bases:
        if base is None:
            continue
        try:
            return str(p.resolve().relative_to(Path(base).resolve()))
        except (ValueError, OSError):
            continue
    return str(p)


class Steps:
    """Numbered step lines: "[1/2] intake ... done 3s"."""

    def __init__(self, total: int, out=None):
        self.total, self.n, self.out = total, 0, out or sys.stdout
        self.started = 0.0

    def start(self, what: str) -> None:
        self.n += 1
        self.started = time.monotonic()
        print(f"[{self.n}/{self.total}] {what} ...", end=" ", flush=True, file=self.out)

    def done(self, note: str = "done") -> None:
        seconds = time.monotonic() - self.started
        print(f"{note} {seconds:.0f}s", flush=True, file=self.out)

    def failed(self) -> None:
        print(word("FAIL"), flush=True, file=self.out)
