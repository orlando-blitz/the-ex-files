"""Thumbnails, previews and text extraction (including OCR).

Every derivative is written to the derivatives directory, keyed by the file's SHA-256,
so duplicates share work and originals are never touched.
"""

from __future__ import annotations

import logging
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path

from .config import Settings
from .tools import ffmpeg_exe

TIMEOUT = 120
log = logging.getLogger("exfiles.previews")


@dataclass
class DerivativeResult:
    thumb: str | None = None
    preview: str | None = None
    text: str | None = None
    text_source: str | None = None


def _rel(settings: Settings, sha: str, suffix: str) -> tuple[Path, str]:
    rel = f"{sha[:2]}/{sha}{suffix}"
    full = settings.derivatives_dir / rel
    full.parent.mkdir(parents=True, exist_ok=True)
    return full, rel


def _run(cmd: list[str], quiet: bool = False) -> bool:
    """Run a helper program. quiet=True for attempts that are allowed to fail (there's a fallback)."""
    try:
        subprocess.run(cmd, capture_output=True, timeout=TIMEOUT, check=True)
        log.debug("ran %s", Path(cmd[0]).name)
        return True
    except subprocess.CalledProcessError as e:
        err = (e.stderr or b"").decode(errors="replace").strip().splitlines()[-3:]
        log.log(logging.DEBUG if quiet else logging.WARNING, "%s failed (exit %s) on %s: %s",
                Path(cmd[0]).name, e.returncode, _target(cmd), " | ".join(err))
    except subprocess.TimeoutExpired:
        log.warning("%s timed out after %ss on %s", Path(cmd[0]).name, TIMEOUT, _target(cmd))
    except FileNotFoundError:
        log.debug("%s is not installed", cmd[0])
    return False


def _target(cmd: list[str]) -> str:
    files = [c for c in cmd[1:] if "/" in c or "\\" in c]
    return Path(files[0]).name if files else "?"


def thumb_image(src: Path, dest: Path, size: int) -> bool:
    from PIL import Image, ImageOps
    try:
        with Image.open(src) as im:
            im.seek(0)
            im = ImageOps.exif_transpose(im)
            im.thumbnail((size, size))
            if im.mode not in ("RGB", "L"):
                im = im.convert("RGB")
            im.save(dest, "JPEG", quality=80)
        return True
    except Exception as e:
        log.warning("Couldn't make an image thumbnail for %s: %s", src.name, e)
        return False


def render_pdf_pages(src: Path, *, max_pages: int, longest_side: int | None = None, dpi: int = 200):
    """Yield PIL images of the first pages of a PDF, using the built-in PDF renderer."""
    import pypdfium2 as pdfium
    pdf = pdfium.PdfDocument(str(src))
    try:
        for i in range(min(len(pdf), max_pages)):
            page = pdf[i]
            w, h = page.get_size()  # points (1/72 inch)
            scale = longest_side / max(w, h) if longest_side else dpi / 72
            yield page.render(scale=scale).to_pil()
            page.close()
    finally:
        pdf.close()


def thumb_pdf(src: Path, dest: Path, size: int) -> bool:
    try:
        img = next(render_pdf_pages(src, max_pages=1, longest_side=size), None)
        if img is None:
            return False
        img.convert("RGB").save(dest, "JPEG", quality=82)
        return True
    except Exception as e:
        log.warning("Couldn't make a PDF thumbnail for %s: %s", src.name, e)
        return False


def thumb_video(src: Path, dest: Path, size: int) -> bool:
    ffmpeg = ffmpeg_exe()
    if not ffmpeg:
        return False
    # A frame 2 seconds in usually beats a black opening frame; very short clips fall back to the start.
    for ss, quiet in (("00:00:02", True), ("00:00:00", False)):
        dest.unlink(missing_ok=True)
        if _run([ffmpeg, "-y", "-loglevel", "error", "-ss", ss, "-i", str(src), "-frames:v", "1",
                 "-vf", f"scale={size}:-2", "-update", "1", str(dest)], quiet=quiet) \
                and dest.exists() and dest.stat().st_size > 0:
            return True
    return False


def thumb_audio(src: Path, dest: Path, size: int) -> bool:
    ffmpeg = ffmpeg_exe()
    if not ffmpeg:
        return False
    h = max(60, size // 3)
    return _run([ffmpeg, "-y", "-loglevel", "error", "-i", str(src), "-filter_complex",
                 f"aformat=channel_layouts=mono,showwavespic=s={size}x{h}:colors=#8a8d92",
                 "-frames:v", "1", "-update", "1", str(dest)]) and dest.exists()


def office_to_pdf(src: Path, dest: Path) -> bool:
    soffice = shutil.which("soffice") or shutil.which("libreoffice")
    if not soffice:
        return False
    with tempfile.TemporaryDirectory() as tmp:
        if not _run([soffice, "--headless", "--convert-to", "pdf", "--outdir", tmp, str(src)]):
            return False
        out = next(Path(tmp).glob("*.pdf"), None)
        if not out:
            return False
        shutil.move(str(out), dest)
    return True


def pdf_text(src: Path, limit: int) -> str:
    try:
        from pypdf import PdfReader
        reader = PdfReader(str(src))
        parts = []
        for page in reader.pages:
            parts.append(page.extract_text() or "")
            if sum(map(len, parts)) > limit:
                break
        return "\n".join(parts).strip()[:limit]
    except Exception:
        return ""


def ocr_pdf(src: Path, settings: Settings) -> str:
    """OCR a scanned PDF: render pages with the built-in renderer, read them with Tesseract.
    Uses ocrmypdf instead if it happens to be installed."""
    limit = settings.text_excerpt_chars
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        if shutil.which("ocrmypdf"):
            sidecar = tmp / "out.txt"
            pages = f"1-{settings.ocr_max_pages}"
            if _run(["ocrmypdf", "--skip-text", "--pages", pages, "-l", settings.ocr_language,
                     "--sidecar", str(sidecar), str(src), str(tmp / "out.pdf")]) and sidecar.exists():
                return sidecar.read_text(errors="replace").strip()[:limit]
        tesseract = shutil.which("tesseract")
        if tesseract:
            texts = []
            try:
                for i, page in enumerate(render_pdf_pages(src, max_pages=settings.ocr_max_pages, dpi=200)):
                    img = tmp / f"p{i:03d}.png"
                    page.convert("L").save(img)
                    r = subprocess.run([tesseract, str(img), "-", "-l", settings.ocr_language],
                                       capture_output=True, timeout=TIMEOUT)
                    if r.returncode != 0:
                        log.warning("Tesseract failed on %s page %d: %s", src.name, i + 1,
                                    r.stderr.decode(errors="replace").strip()[-300:])
                    texts.append(r.stdout.decode(errors="replace"))
            except Exception as e:
                log.warning("OCR failed for %s: %s", src.name, e)
            return "\n".join(texts).strip()[:limit]
    return ""


def read_text(src: Path, limit: int) -> str:
    try:
        raw = src.open("rb").read(limit * 4)
    except OSError:
        return ""
    for enc in ("utf-8", "cp1252", "latin-1"):
        try:
            return raw.decode(enc)[:limit]
        except UnicodeDecodeError:
            continue
    return ""


def thumb_text(src: Path, dest: Path, size: int) -> bool:
    """Render the start of a text file as a little page, so it has a preview."""
    from PIL import Image, ImageDraw, ImageFont
    text = read_text(src, 3000)
    if not text.strip():
        return False
    w, h = size, int(size * 1.3)
    try:
        font = ImageFont.load_default(size=max(9, size // 30))
    except TypeError:  # older Pillow
        font = ImageFont.load_default()
    im = Image.new("RGB", (w, h), "white")
    d = ImageDraw.Draw(im)
    margin, y = size // 12, size // 12
    line_h = int(max(9, size // 30) * 1.45)
    max_chars = int((w - 2 * margin) / (max(9, size // 30) * 0.55))
    for raw in text.splitlines():
        line = raw.expandtabs(4).rstrip()
        while True:
            d.text((margin, y), line[:max_chars], fill=(40, 40, 40), font=font)
            y += line_h
            line = line[max_chars:]
            if not line or y > h - margin:
                break
        if y > h - margin:
            break
    im.save(dest, "JPEG", quality=85)
    return True


def make_derivatives(src: Path, sha: str, kind: str, size: int, settings: Settings) -> DerivativeResult:
    res = DerivativeResult()
    if size == 0:
        return res
    tsize = settings.thumbnail_size
    thumb_path, thumb_rel = _rel(settings, sha, ".jpg")
    have_thumb = thumb_path.exists()  # already made for a duplicate
    pdf_for_text = src if kind == "pdf" else None

    if kind == "office" and settings.convert_office:
        prev_path, prev_rel = _rel(settings, sha, ".pdf")
        if prev_path.exists() or office_to_pdf(src, prev_path):
            res.preview = prev_rel
            pdf_for_text = prev_path

    if settings.make_thumbnails and not have_thumb:
        if kind == "image":
            have_thumb = thumb_image(src, thumb_path, tsize)
        elif pdf_for_text is not None:
            have_thumb = thumb_pdf(pdf_for_text, thumb_path, tsize)
        elif kind == "video":
            have_thumb = thumb_video(src, thumb_path, tsize)
        elif kind == "audio":
            have_thumb = thumb_audio(src, thumb_path, tsize)
        elif kind == "text":
            have_thumb = thumb_text(src, thumb_path, tsize)
    if have_thumb:
        res.thumb = thumb_rel

    limit = settings.text_excerpt_chars
    if kind == "text":
        res.text, res.text_source = read_text(src, limit), "embedded"
    elif pdf_for_text is not None:
        txt = pdf_text(pdf_for_text, limit)
        if len(txt) < 20 and kind == "pdf" and settings.ocr_pdfs:
            log.info("OCR: %s has no text layer, running OCR", src.name)
            ocr = ocr_pdf(src, settings)
            log.debug("OCR: %s -> %d characters", src.name, len(ocr))
            if ocr:
                res.text, res.text_source = ocr, "ocr"
        elif txt:
            res.text, res.text_source = txt, "embedded"
    return res
