"""`exfiles self-test`: check that every helper actually works on this computer.

Used by the build to prove a package is complete before it's published, and by people
to check their own install. Exit code 1 if anything required is missing (with --strict).
"""

from __future__ import annotations

import math
import shutil
import struct
import subprocess
import sys
import tempfile
import wave
from pathlib import Path

from . import __version__
from .config import load_settings
from .derivatives import ocr_pdf, thumb_audio, thumb_pdf, thumb_text, thumb_video
from .identify import run_siegfried
from .tools import TOOLS, ffmpeg_exe

REQUIRED = ("pdf", "tesseract", "ffmpeg", "sf")  # LibreOffice is optional


def _text_page_pdf(path: Path) -> None:
    from PIL import Image, ImageDraw, ImageFont
    im = Image.new("L", (1240, 1754), 255)
    d = ImageDraw.Draw(im)
    try:
        font = ImageFont.load_default(size=44)
    except TypeError:
        font = ImageFont.load_default()
    for i, line in enumerate(["THE COMMITTEE RESOLVED", "TO PROCEED WITH THE", "DIGITISATION PROGRAMME"]):
        d.text((120, 200 + i * 90), line, fill=0, font=font)
    im.convert("RGB").save(path, "PDF", resolution=150)


def _tone(path: Path) -> None:
    rate = 8000
    with wave.open(str(path), "w") as w:
        w.setnchannels(1), w.setsampwidth(2), w.setframerate(rate)
        w.writeframes(b"".join(struct.pack("<h", int(9000 * math.sin(i / 8))) for i in range(rate)))


def run(strict: bool = False) -> int:
    results: dict[str, tuple[bool, str]] = {}
    settings = load_settings()
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        pdf, out = tmp / "scan.pdf", tmp / "out.jpg"
        _text_page_pdf(pdf)

        ok = thumb_pdf(pdf, out, 320) and out.exists()
        results["pdf"] = (ok, "rendered a PDF page" if ok else "couldn't render a PDF page")

        if shutil.which("tesseract"):
            text = ocr_pdf(pdf, settings).upper()
            ok = "COMMITTEE" in text or "DIGITISATION" in text
            results["tesseract"] = (ok, "read text from a scanned page" if ok else f"OCR ran but read: {text[:60]!r}")
        else:
            results["tesseract"] = (False, "Tesseract not found")

        ff = ffmpeg_exe()
        if ff:
            wav, vid = tmp / "tone.wav", tmp / "clip.mp4"
            _tone(wav)
            a_ok = thumb_audio(wav, tmp / "wave.jpg", 320)
            subprocess.run([ff, "-y", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc=duration=1:size=160x120:rate=5",
                            "-pix_fmt", "yuv420p", str(vid)], capture_output=True, timeout=120)
            v_ok = vid.exists() and thumb_video(vid, tmp / "frame.jpg", 320)
            results["ffmpeg"] = (a_ok and v_ok, f"audio waveform {'✓' if a_ok else '✗'}, video frame {'✓' if v_ok else '✗'} ({ff})")
        else:
            results["ffmpeg"] = (False, "ffmpeg not found")

        if shutil.which("sf"):
            found = run_siegfried(tmp)
            puid = found.get(str(pdf.resolve()), {}).get("id", "")
            results["sf"] = (puid.startswith("fmt/"), f"identified a PDF as {puid}" if puid else "ran, but identified nothing")
        else:
            results["sf"] = (False, "Siegfried not found")

        txt = tmp / "notes.txt"
        txt.write_text("Notes for disc 1.\nContact the archive.\n")
        results["text"] = (thumb_text(txt, tmp / "t.jpg", 320), "text file preview")

        office = shutil.which("soffice") or shutil.which("libreoffice")
        results["soffice"] = (bool(office), "found (optional)" if office else "not installed (optional)")

    print(f"The Ex-Files {__version__} self-test ({sys.platform})")
    labels = {**TOOLS, "text": "Text file previews"}
    for key, (ok, detail) in results.items():
        mark = "✓" if ok else ("–" if key == "soffice" else "✗")
        print(f"  {mark} {labels.get(key, key):28} {detail}")
    failed = [k for k in REQUIRED + ("text",) if not results[k][0]]
    if failed:
        print(f"Missing or not working: {', '.join(labels[k] for k in failed)}")
    else:
        print("Everything needed is working.")
    return 1 if (strict and failed) else 0
