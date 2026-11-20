"""Round 0: automatic flags. Flags are proposals only; staff confirm or rescue them."""

from __future__ import annotations

import fnmatch
from pathlib import Path

from .config import Settings

FLAG_LABELS = {
    "zero_byte": "Empty (0-byte) file",
    "duplicate": "Exact duplicate of another file",
    "junk": "System or temporary file",
    "known_software": "Known software file (hash list)",
}


def load_known_hashes(settings: Settings) -> set[str]:
    if not settings.known_hash_list:
        return set()
    p = Path(settings.known_hash_list)
    if not p.exists():
        return set()
    hashes = set()
    with p.open() as fh:
        for line in fh:
            h = line.strip().split(",")[0].strip('"').lower()
            if len(h) in (32, 64):
                hashes.add(h)
    return hashes


def junk_match(rel_path: str, patterns: list[str]) -> bool:
    parts = Path(rel_path).parts
    for pat in patterns:
        pat_l = pat.lower()
        for part in parts:
            if fnmatch.fnmatch(part.lower(), pat_l):
                return True
    return False


def static_flags(rel_path: str, size: int, sha256: str, md5: str,
                 settings: Settings, known: set[str]) -> list[str]:
    """Flags that depend only on the file itself (duplicates are added after the scan)."""
    flags = []
    if settings.flag_zero_byte and size == 0:
        flags.append("zero_byte")
    if junk_match(rel_path, settings.junk_patterns):
        flags.append("junk")
    if known and (sha256 in known or md5 in known):
        flags.append("known_software")
    return flags
