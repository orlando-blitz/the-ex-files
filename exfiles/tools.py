"""Helper programs: where they come from and whether they work.

  PDF thumbnails   built in (pypdfium2, a Python package)
  Audio / video    ffmpeg, supplied by the imageio-ffmpeg Python package (or one on PATH)
  OCR              Tesseract, bundled with the desktop app (or one on PATH)
  Format ID        Siegfried, bundled with the desktop app (or one on PATH)
  Office previews  LibreOffice, optional, never bundled

The packaged app ships Tesseract and Siegfried in a `tools/` folder; this puts that folder
at the front of PATH so the bundled copies are used in preference to anything installed.
"""

from __future__ import annotations

import os
import shutil
import sys
from functools import lru_cache
from pathlib import Path


def bundled_tools_dirs() -> list[Path]:
    roots = []
    if getattr(sys, "frozen", False):
        roots += [Path(getattr(sys, "_MEIPASS", "")), Path(sys.executable).parent,
                  Path(sys.executable).parent.parent / "Resources"]  # macOS .app layout
    roots.append(Path(__file__).resolve().parent.parent)
    dirs = []
    for r in roots:
        t = r / "tools"
        if t.is_dir():
            dirs.append(t)
            dirs += [d for d in t.iterdir() if d.is_dir()]  # e.g. tools/tesseract, tools/siegfried
            dirs += [d / "bin" for d in t.iterdir() if (d / "bin").is_dir()]
    return dirs


TOOLS = {"pdf": "PDF thumbnails", "tesseract": "OCR", "ffmpeg": "Audio & video previews",
         "sf": "Siegfried format ID", "soffice": "Office previews (optional)"}


@lru_cache
def ffmpeg_exe() -> str | None:
    """The copy of ffmpeg that comes with the imageio-ffmpeg package (known to work),
    else one on PATH."""
    try:
        import imageio_ffmpeg
        exe = imageio_ffmpeg.get_ffmpeg_exe()
        if exe and Path(exe).exists():
            return exe
    except Exception:
        pass
    return shutil.which("ffmpeg")


def pdf_renderer_ok() -> bool:
    try:
        import pypdfium2  # noqa: F401
        return True
    except Exception:
        return False


def tool_status() -> dict[str, bool]:
    return {"pdf": pdf_renderer_ok(), "tesseract": shutil.which("tesseract") is not None,
            "ffmpeg": ffmpeg_exe() is not None, "sf": shutil.which("sf") is not None,
            "soffice": (shutil.which("soffice") or shutil.which("libreoffice")) is not None}


def use_bundled_tools() -> None:
    dirs = bundled_tools_dirs()
    extra = [str(d) for d in dirs]
    if sys.platform == "darwin":  # apps opened from Finder don't see Homebrew's PATH
        extra += [d for d in ("/opt/homebrew/bin", "/usr/local/bin",
                              "/Applications/LibreOffice.app/Contents/MacOS") if Path(d).is_dir()]
    if extra:
        os.environ["PATH"] = os.pathsep.join(extra + [os.environ.get("PATH", "")])
    tessdata = next((d / "tessdata" for d in dirs if (d / "tessdata").is_dir()), None)
    if tessdata and "TESSDATA_PREFIX" not in os.environ:
        os.environ["TESSDATA_PREFIX"] = str(tessdata)
    sf_home = next((d for d in dirs if (d / "default.sig").is_file()), None)
    if sf_home and "EXFILES_SF_HOME" not in os.environ:
        os.environ["EXFILES_SF_HOME"] = str(sf_home)
    ffmpeg_exe.cache_clear()
