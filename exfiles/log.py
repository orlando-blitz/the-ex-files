"""Logging: a readable running log in the Terminal window, plus a detailed log file.

Terminal:  INFO by default (what's happening), DEBUG with --verbose (everything)
Log file:  always DEBUG, with full error tracebacks; rotates at 5 MB, keeps 5 files
"""

from __future__ import annotations

import logging
import logging.handlers
import platform
import sys
from pathlib import Path

log = logging.getLogger("exfiles")


class _Console(logging.Formatter):
    COLORS = {"DEBUG": "\033[90m", "INFO": "", "WARNING": "\033[33m", "ERROR": "\033[31m", "CRITICAL": "\033[31m"}

    def __init__(self, color: bool):
        super().__init__("%(asctime)s  %(levelname)-7s %(message)s", "%H:%M:%S")
        self.color = color

    def format(self, record):
        msg = super().format(record)
        if self.color and self.COLORS.get(record.levelname):
            return f"{self.COLORS[record.levelname]}{msg}\033[0m"
        return msg


def log_dir() -> Path:
    from .project import app_home
    return app_home() / "logs"


def setup_logging(verbose: bool = False) -> Path:
    d = log_dir()
    d.mkdir(parents=True, exist_ok=True)
    path = d / "exfiles.log"

    root = logging.getLogger()
    root.handlers.clear()
    root.setLevel(logging.DEBUG)

    console = logging.StreamHandler(sys.stdout)
    console.setLevel(logging.DEBUG if verbose else logging.INFO)
    console.setFormatter(_Console(color=sys.stdout.isatty()))
    root.addHandler(console)

    file = logging.handlers.RotatingFileHandler(path, maxBytes=5_000_000, backupCount=5, encoding="utf-8")
    file.setLevel(logging.DEBUG)
    file.setFormatter(logging.Formatter("%(asctime)s %(levelname)-7s [%(name)s] %(message)s"))
    root.addHandler(file)

    # keep third-party chatter out of the terminal unless verbose
    for noisy in ("uvicorn.access", "uvicorn.error", "multipart", "PIL", "asyncio"):
        logging.getLogger(noisy).setLevel(logging.DEBUG if verbose else logging.WARNING)
    logging.getLogger("sqlalchemy").setLevel(logging.WARNING)

    sys.excepthook = lambda t, v, tb: log.critical("Unhandled error", exc_info=(t, v, tb))
    return path


def log_startup(version: str, url: str | None, logfile: Path) -> None:
    from .tools import TOOLS, tool_status
    log.info("The Ex-Files %s on %s, Python %s", version, platform.platform(), platform.python_version())
    log.info("Log file: %s", logfile)
    found = tool_status()
    log.info("Helper programs: %s", ", ".join(f"{TOOLS[k]} {'✓' if ok else '✗ (not found)'}" for k, ok in found.items()))
    if url:
        log.info("Running at %s  (keep this window open; press Ctrl+C to quit)", url)
