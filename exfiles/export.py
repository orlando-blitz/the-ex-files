"""Export stage: copy the files kept through every round, after admin sign-off.

- Keeps the original folder structure
- Never overwrites: the export goes into a new folder
- Preserves modified dates; verifies each copy's SHA-256 against the scan
- Packages as a BagIt bag (RFC 8493) by default, or as a plain folder
- Includes the appraisal report and an export record naming who approved it
"""

from __future__ import annotations

import hashlib
import json
import shutil
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath

from sqlalchemy import select
from sqlalchemy.orm import Session

from . import __version__
from .ingest import hash_file
from .models import FileRecord


@dataclass
class ExportPlan:
    files: list[FileRecord]
    skipped_duplicates: list[tuple[FileRecord, FileRecord]]  # (skipped, the copy that is exported)
    pending: int
    total_bytes: int = field(init=False)

    def __post_init__(self):
        self.total_bytes = sum(f.size for f in self.files)


def plan_export(s: Session, one_copy_of_duplicates: bool) -> ExportPlan:
    kept = list(s.scalars(select(FileRecord).where(FileRecord.state == "kept").order_by(FileRecord.rel_path)))
    pending = s.query(FileRecord).filter(FileRecord.state == "pending").count()
    skipped = []
    if one_copy_of_duplicates:
        first: dict[str, FileRecord] = {}
        files = []
        for f in kept:
            if f.size > 0 and f.sha256 in first:
                skipped.append((f, first[f.sha256]))
            else:
                first.setdefault(f.sha256, f)
                files.append(f)
        kept = files
    return ExportPlan(kept, skipped, pending)


def _bag_path(rel: str) -> str:
    """Encode a payload path for a BagIt manifest line."""
    return rel.replace("%", "%25").replace("\n", "%0A").replace("\r", "%0D")


def _safe_target(base: Path, rel: str) -> Path:
    parts = PurePosixPath(rel).parts
    if any(p in ("..", "") for p in parts) or PurePosixPath(rel).is_absolute():
        raise ValueError(f"Unsafe path in catalogue: {rel}")
    return base.joinpath(*parts)


def _sha256_text(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def run_export(plan: ExportPlan, source: Path, dest_root: Path, name: str, *, bag: bool,
               approved_by: str, approval_note: str, report_csv: str, project_name: str,
               progress=lambda m: None) -> dict:
    target = dest_root / name
    if target.exists():
        raise FileExistsError(f"{target} already exists. Choose another name or folder.")
    source = source.resolve()
    if target.resolve().is_relative_to(source):
        raise ValueError("The export can't go inside the collection folder")
    payload = target / "data" if bag else target / "files"
    payload.mkdir(parents=True)

    manifest, failures = [], []
    started = datetime.now(timezone.utc)
    for i, f in enumerate(plan.files, 1):
        src = _safe_target(source, f.rel_path)
        dst = _safe_target(payload, f.rel_path)
        try:
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
            sha, _ = hash_file(dst)
            if sha != f.sha256:
                failures.append((f.rel_path, "checksum differs from the scan (the original may have changed)"))
            manifest.append((sha, f.rel_path))
        except OSError as e:
            failures.append((f.rel_path, str(e)))
        if i % 50 == 0 or i == len(plan.files):
            progress(f"Copied and verified {i} of {len(plan.files)} files")

    finished = datetime.now(timezone.utc)
    prefix = "data/" if bag else "files/"
    manifest_name = "manifest-sha256.txt"
    (target / manifest_name).write_text("".join(f"{sha}  {prefix}{_bag_path(rel)}\n" for sha, rel in manifest),
                                        encoding="utf-8")
    (target / "appraisal-report.csv").write_text(report_csv, encoding="utf-8")
    if plan.skipped_duplicates:
        (target / "duplicates-not-copied.txt").write_text(
            "Identical copies not exported (path → exported copy)\n" +
            "".join(f"{d.rel_path}\t{k.rel_path}\n" for d, k in plan.skipped_duplicates), encoding="utf-8")
    record = {
        "project": project_name, "approved_by": approved_by, "approval_note": approval_note,
        "approved_at": started.isoformat(), "finished_at": finished.isoformat(),
        "source": str(source), "files": len(plan.files), "bytes": plan.total_bytes,
        "verified": len(manifest) - len([f for f in failures if "checksum" in f[1]]),
        "failures": [{"path": p, "problem": why} for p, why in failures],
        "duplicates_not_copied": len(plan.skipped_duplicates),
        "software": f"The Ex-Files {__version__}",
    }
    (target / "export-record.json").write_text(json.dumps(record, indent=2), encoding="utf-8")

    if bag:
        (target / "bagit.txt").write_text("BagIt-Version: 1.0\nTag-File-Character-Encoding: UTF-8\n", encoding="utf-8")
        info = {
            "Bagging-Date": finished.date().isoformat(),
            "Bag-Software-Agent": f"The Ex-Files {__version__}",
            "External-Description": f"Files kept after staged appraisal of '{project_name}'",
            "Internal-Sender-Identifier": project_name,
            "Payload-Oxum": f"{plan.total_bytes}.{len(plan.files)}",
            "ExFiles-Approved-By": approved_by,
            "ExFiles-Approved-At": started.isoformat(),
        }
        (target / "bag-info.txt").write_text("".join(f"{k}: {v}\n" for k, v in info.items()), encoding="utf-8")
        tags = ["bagit.txt", "bag-info.txt", manifest_name, "appraisal-report.csv", "export-record.json"]
        if plan.skipped_duplicates:
            tags.append("duplicates-not-copied.txt")
        (target / "tagmanifest-sha256.txt").write_text(
            "".join(f"{_sha256_text(target / t)}  {t}\n" for t in tags), encoding="utf-8")

    return {**record, "folder": str(target), "manifest_sha256": _sha256_text(target / manifest_name)}


def validate_bag(target: Path) -> list[str]:
    """Re-check a bag's payload and tag manifests. Returns a list of problems (empty = valid)."""
    problems = []
    for mf in ("manifest-sha256.txt", "tagmanifest-sha256.txt"):
        p = target / mf
        if not p.exists():
            problems.append(f"missing {mf}")
            continue
        for line in p.read_text(encoding="utf-8").splitlines():
            sha, rel = line.split("  ", 1)
            rel = rel.replace("%0A", "\n").replace("%0D", "\r").replace("%25", "%")
            f = target.joinpath(*PurePosixPath(rel).parts)
            if not f.exists():
                problems.append(f"missing {rel}")
            elif hash_file(f)[0] != sha:
                problems.append(f"checksum mismatch {rel}")
    return problems
