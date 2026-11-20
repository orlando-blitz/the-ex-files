"""Command line and desktop launcher.

    exfiles                     start the app and open it in your browser
    exfiles scan PROJECT_FOLDER  scan from the command line (handy for overnight runs)
    exfiles report PROJECT_FOLDER [-o out.csv]
    exfiles pick-folder         (internal) show the system folder chooser
"""

from __future__ import annotations

import argparse
import getpass
import socket
import sys
import threading
import time
import webbrowser
from pathlib import Path


def pick_folder() -> int:
    try:
        import tkinter as tk
        from tkinter import filedialog
        root = tk.Tk()
        root.withdraw()
        root.attributes("-topmost", True)
        path = filedialog.askdirectory(title="Choose a folder")
        root.destroy()
    except Exception:
        path = ""
    print(path or "")
    return 0


def free_port(preferred: int = 8765) -> int:
    for port in (preferred, 0):
        with socket.socket() as s:
            try:
                s.bind(("127.0.0.1", port))
                return s.getsockname()[1]
            except OSError:
                continue
    raise RuntimeError("No free port")


def run_desktop(port: int | None = None, open_browser: bool = True, verbose: bool = False) -> int:
    import uvicorn
    from . import __version__
    from .app import create_app
    from .log import log_startup, setup_logging
    logfile = setup_logging(verbose)
    port = port or free_port()
    url = f"http://127.0.0.1:{port}/"
    log_startup(__version__, url, logfile)
    if open_browser:
        threading.Thread(target=lambda: (time.sleep(1.2), webbrowser.open(url)), daemon=True).start()
    uvicorn.run(create_app(), host="127.0.0.1", port=port, log_config=None,
                log_level="debug" if verbose else "warning")
    return 0


def use_utf8_output() -> None:
    """Windows consoles and build logs often default to an old character set (cp1252) that
    can't print symbols like ✓; switch output to UTF-8 so nothing crashes on printing."""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass


def main(argv: list[str] | None = None) -> int:
    use_utf8_output()
    from .tools import use_bundled_tools
    use_bundled_tools()
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ["--pick-folder"]:  # used by the bundled app
        return pick_folder()

    p = argparse.ArgumentParser(prog="exfiles", description="Staged appraisal of digital collections")
    p.add_argument("-v", "--verbose", action="store_true", help="show everything in the terminal")
    sub = p.add_subparsers(dest="cmd")
    sp = sub.add_parser("app", help="start the app (default)")
    sp.add_argument("--port", type=int)
    sp.add_argument("--no-browser", action="store_true")
    sp.add_argument("-v", "--verbose", action="store_true", dest="verbose_app")
    sub.add_parser("pick-folder")
    sp = sub.add_parser("scan", help="scan a project's collection")
    sp.add_argument("project")
    sp.add_argument("--username", required=True, help="an admin of the project")
    sp.add_argument("--workers", type=int, default=4)
    sp = sub.add_parser("self-test", help="check that OCR, previews and format ID work on this computer")
    sp.add_argument("--strict", action="store_true", help="exit with an error if anything required is missing")
    sp = sub.add_parser("report", help="write a project's appraisal CSV")
    sp.add_argument("project")
    sp.add_argument("-o", "--output", default="-")

    args = p.parse_args(argv)
    if args.cmd in (None, "app"):
        return run_desktop(getattr(args, "port", None), not getattr(args, "no_browser", False),
                           args.verbose or getattr(args, "verbose_app", False))
    if args.cmd == "pick-folder":
        return pick_folder()

    if args.cmd == "self-test":
        from .selftest import run
        return run(strict=args.strict)

    from . import __version__
    from .log import log, log_startup, setup_logging
    log_startup(__version__, None, setup_logging(args.verbose))

    from .project import Project
    proj = Project(Path(args.project))
    if args.cmd == "scan":
        u = proj.authenticate(args.username, getpass.getpass("PIN: "))
        if not u or u["role"] != "admin":
            log.error("Not an admin of this project, or wrong PIN")
            return 1
        summary = proj.scan(u["id"], workers=args.workers)
        log.info("Done: %s", summary)
    elif args.cmd == "report":
        from .triage import report_csv
        with proj.session_scope() as s:
            data = report_csv(s, 1, proj.settings)
        if args.output == "-":
            sys.stdout.write(data)
        else:
            Path(args.output).write_text(data)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
