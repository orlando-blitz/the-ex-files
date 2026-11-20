"""Scan a directory into a collection: checksums, format ID, Round 0 flags, derivatives.

The source directory is only ever read. Re-running ingest on the same collection
picks up new files and skips ones already recorded.
"""

from __future__ import annotations

import hashlib
import logging
import os
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from sqlalchemy import select
from sqlalchemy.orm import Session

from .config import Settings
from .derivatives import make_derivatives
from .identify import kind_for, run_siegfried, siegfried_available, sniff
from .models import AuditEvent, Collection, FileRecord, utcnow
from .rules import load_known_hashes, static_flags

CHUNK = 1024 * 1024
log = logging.getLogger("exfiles.scan")


def hash_file(path: Path) -> tuple[str, str]:
    sha, md5 = hashlib.sha256(), hashlib.md5()
    with open(path, "rb") as fh:
        while chunk := fh.read(CHUNK):
            sha.update(chunk)
            md5.update(chunk)
    return sha.hexdigest(), md5.hexdigest()


def walk(root: Path):
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        dirnames.sort()
        for fn in sorted(filenames):
            p = Path(dirpath) / fn
            if p.is_file() and not p.is_symlink():
                yield p


def ingest(s: Session, collection: Collection, settings: Settings, user_id: int | None = None,
           progress: Callable[[str], None] = lambda msg: None, workers: int = 4) -> dict:
    _progress = progress

    def progress(msg: str) -> None:
        log.info(msg)
        _progress(msg)

    root = Path(collection.source_path).resolve()
    log.info("Scanning %s", root)
    if not root.is_dir():
        raise FileNotFoundError(f"Source directory not found: {root}")

    existing = set(s.scalars(select(FileRecord.rel_path).where(FileRecord.collection_id == collection.id)))
    known = load_known_hashes(settings)
    progress("Identifying formats " + ("with Siegfried" if siegfried_available()
                                        else "by signature (install Siegfried for PRONOM IDs)"))
    sf = run_siegfried(root)

    new_records: list[tuple[FileRecord, Path]] = []
    for i, path in enumerate(walk(root), 1):
        rel = path.relative_to(root).as_posix()
        if rel in existing:
            continue
        try:
            st = path.stat()
            sha, md5 = hash_file(path)
        except OSError as e:
            log.error("Couldn't read %s: %s (skipped; rescan to retry)", rel, e)
            continue
        fmt = sf.get(str(path.resolve()))
        if fmt and fmt.get("mime"):
            mime, fmt_name, fmt_id = fmt["mime"], fmt["format"], fmt["id"]
        else:
            mime, fmt_name = sniff(path)
            fmt_id = fmt["id"] if fmt else ""
            fmt_name = (fmt or {}).get("format") or fmt_name
        parts = Path(rel).parts
        rec = FileRecord(
            collection_id=collection.id, rel_path=rel,
            folder=Path(rel).parent.as_posix() if len(parts) > 1 else "",
            top_folder=parts[0] if len(parts) > 1 else "",
            name=path.name, extension=path.suffix.lower(), size=st.st_size,
            mtime=datetime.fromtimestamp(st.st_mtime, tz=timezone.utc),
            sha256=sha, md5=md5, mime=mime, format_id=fmt_id, format_name=fmt_name,
            kind=kind_for(mime, path.suffix),
            flags=",".join(static_flags(rel, st.st_size, sha, md5, settings, known)),
        )
        s.add(rec)
        new_records.append((rec, path))
        log.debug("%s  %s  %s  %s", rel, rec.kind, st.st_size, rec.flags or "-")
        if i % 500 == 0:
            s.flush()
            progress(f"Scanned {i} files")
    s.flush()
    progress(f"Scanned {len(new_records)} new files")

    dupes = mark_duplicates(s, collection, settings)
    progress(f"Marked {dupes} duplicates")
    from .triage import recompute
    recompute(s, list(s.scalars(select(FileRecord).where(FileRecord.collection_id == collection.id))), settings)
    s.flush()

    # Derivatives: subprocess-heavy, so a small thread pool helps.
    # no previews for empty files or system junk (e.g. macOS "._" files): saves time and log noise
    todo = [(r, p) for r, p in new_records if r.size > 0 and "junk" not in r.flag_list]
    done = 0
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {pool.submit(make_derivatives, p, r.sha256, r.kind, r.size, settings): r for r, p in todo}
        for fut in as_completed(futures):
            rec = futures[fut]
            try:
                d = fut.result()
                rec.thumb, rec.preview, rec.text, rec.text_source = d.thumb, d.preview, d.text, d.text_source
            except Exception:  # one bad file shouldn't stop the scan
                log.exception("Previews failed for %s", rec.rel_path)
            done += 1
            if done % 100 == 0:
                progress(f"Derivatives {done}/{len(todo)}")
                s.flush()

    collection.ingested_at = utcnow()
    summary = {"new_files": len(new_records), "duplicates": dupes,
               "flagged": sum(1 for r, _ in new_records if r.flags)}
    s.add(AuditEvent(user_id=user_id, action="ingest",
                     detail=f"collection={collection.id} {summary}"))
    s.flush()
    return summary


def mark_duplicates(s: Session, collection: Collection, settings: Settings) -> int:
    """The first path (alphabetically) in each identical-hash group is treated as the original."""
    if not settings.flag_duplicates:
        return 0
    rows = s.scalars(select(FileRecord).where(FileRecord.collection_id == collection.id,
                                              FileRecord.size > 0)
                     .order_by(FileRecord.sha256, FileRecord.rel_path)).all()
    count, original = 0, None
    for rec in rows:
        if original is None or rec.sha256 != original.sha256:
            original = rec
            continue
        rec.duplicate_of_id = original.id
        if "duplicate" not in rec.flag_list:
            rec.flags = ",".join(rec.flag_list + ["duplicate"])
        count += 1
    return count
