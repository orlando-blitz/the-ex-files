"""File format identification.

Uses Siegfried (PRONOM) when the `sf` binary is installed, running it once over the
whole collection. Falls back to file signatures and extensions otherwise.
"""

from __future__ import annotations

import json
import mimetypes
import os
import shutil
import subprocess
from pathlib import Path

# (magic bytes, offset, mime, name)
SIGNATURES = [
    (b"%PDF", 0, "application/pdf", "Portable Document Format"),
    (b"\xff\xd8\xff", 0, "image/jpeg", "JPEG"),
    (b"\x89PNG\r\n\x1a\n", 0, "image/png", "Portable Network Graphics"),
    (b"GIF8", 0, "image/gif", "Graphics Interchange Format"),
    (b"II*\x00", 0, "image/tiff", "Tagged Image File Format"),
    (b"MM\x00*", 0, "image/tiff", "Tagged Image File Format"),
    (b"BM", 0, "image/bmp", "Windows Bitmap"),
    (b"RIFF", 0, None, None),  # resolved below (WAV / AVI / WEBP)
    (b"ID3", 0, "audio/mpeg", "MPEG Audio (MP3)"),
    (b"fLaC", 0, "audio/flac", "FLAC"),
    (b"OggS", 0, "audio/ogg", "Ogg"),
    (b"ftyp", 4, "video/mp4", "MPEG-4 / QuickTime"),
    (b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1", 0, "application/x-ole-storage", "OLE2 compound file (legacy Office)"),
    (b"PK\x03\x04", 0, "application/zip", "ZIP-based"),
    (b"{\\rtf", 0, "application/rtf", "Rich Text Format"),
    (b"MZ", 0, "application/x-msdownload", "Windows executable"),
]

OFFICE_EXT = {".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx", ".odt", ".ods", ".odp",
              ".rtf", ".wpd", ".wps", ".pub"}
TEXT_EXT = {".txt", ".csv", ".tsv", ".md", ".log", ".ini", ".xml", ".html", ".htm", ".json",
            ".css", ".js", ".bat", ".inf", ".nfo", ".srt"}


def siegfried_available() -> bool:
    return shutil.which("sf") is not None


def run_siegfried(root: Path) -> dict[str, dict]:
    """Return {absolute path: {"id", "format", "mime"}} for every file under root."""
    if not siegfried_available():
        return {}
    try:
        cmd = ["sf", "-json", "-multi", "8"]
        if os.environ.get("EXFILES_SF_HOME"):  # signature file bundled with the app
            cmd += ["-home", os.environ["EXFILES_SF_HOME"]]
        out = subprocess.run(cmd + [str(root)],
                             capture_output=True, timeout=60 * 60 * 6, check=True).stdout
        data = json.loads(out)
    except (subprocess.SubprocessError, json.JSONDecodeError):
        return {}
    result = {}
    for f in data.get("files", []):
        m = (f.get("matches") or [{}])[0]
        result[str(Path(f["filename"]).resolve())] = {
            "id": m.get("id", "") if m.get("id") != "UNKNOWN" else "",
            "format": m.get("format", ""),
            "mime": m.get("mime", ""),
        }
    return result


def sniff(path: Path) -> tuple[str, str]:
    """Best-effort (mime, format name) from signatures, then extension."""
    try:
        with open(path, "rb") as fh:
            head = fh.read(16)
    except OSError:
        head = b""
    for magic, offset, mime, name in SIGNATURES:
        if head[offset:offset + len(magic)] == magic:
            if magic == b"RIFF":
                sub = head[8:12]
                if sub == b"WAVE":
                    return "audio/wav", "Waveform Audio"
                if sub == b"AVI ":
                    return "video/x-msvideo", "Audio Video Interleave"
                if sub == b"WEBP":
                    return "image/webp", "WebP"
                continue
            if mime in ("application/zip", "application/x-ole-storage"):
                guess = mimetypes.guess_type(path.name)[0]
                if guess:
                    return guess, name
            return mime, name
    guess = mimetypes.guess_type(path.name)[0]
    if guess:
        return guess, ""
    if path.suffix.lower() in TEXT_EXT:
        return "text/plain", "Text"
    return "application/octet-stream", ""


def kind_for(mime: str, ext: str) -> str:
    ext = ext.lower()
    if mime == "application/pdf" or ext == ".pdf":
        return "pdf"
    if mime.startswith("image/"):
        return "image"
    if mime.startswith("audio/"):
        return "audio"
    if mime.startswith("video/"):
        return "video"
    if ext in OFFICE_EXT or "officedocument" in mime or mime in ("application/msword", "application/rtf"):
        return "office"
    if mime.startswith("text/") or ext in TEXT_EXT or mime in ("application/json", "application/xml"):
        return "text"
    return "other"
