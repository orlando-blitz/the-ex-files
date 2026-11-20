"""Load settings from a TOML file (EXFILES_CONFIG) and environment variables."""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

DEFAULT_CONFIG = Path(__file__).resolve().parent / "default_config.toml"


@dataclass
class RoundDef:
    number: int
    name: str
    choices: list[str]


@dataclass
class Settings:
    database_url: str
    secret_key: str
    derivatives_dir: Path
    thumbnail_size: int = 320
    make_thumbnails: bool = True
    convert_office: bool = False
    ocr_pdfs: bool = True
    ocr_max_pages: int = 5
    ocr_language: str = "eng"
    text_excerpt_chars: int = 20000
    flag_zero_byte: bool = True
    flag_duplicates: bool = True
    junk_patterns: list[str] = field(default_factory=list)
    known_hash_list: str = ""
    rounds: list[RoundDef] = field(default_factory=list)

    def round(self, number: int) -> RoundDef | None:
        return next((r for r in self.rounds if r.number == number), None)


def load_settings(path: str | os.PathLike | None = None) -> Settings:
    path = Path(path or os.environ.get("EXFILES_CONFIG") or DEFAULT_CONFIG)
    data = tomllib.loads(path.read_text()) if path.exists() else {}
    storage = data.get("storage", {})
    ingest = data.get("ingest", {})
    r0 = data.get("round0", {})
    rounds = [RoundDef(**r) for r in data.get("rounds", [])] or [
        RoundDef(1, "First pass", ["keep", "discard"]),
        RoundDef(2, "Considered review", ["keep", "maybe", "discard"]),
    ]
    rounds.sort(key=lambda r: r.number)
    return Settings(
        database_url=os.environ.get("DATABASE_URL", "sqlite:///data/exfiles.db"),
        secret_key=os.environ.get("EXFILES_SECRET", "dev-only-change-me"),
        derivatives_dir=Path(os.environ.get("EXFILES_DERIVATIVES", storage.get("derivatives_dir", "data/derivatives"))),
        thumbnail_size=ingest.get("thumbnail_size", 320),
        make_thumbnails=ingest.get("make_thumbnails", True),
        convert_office=ingest.get("convert_office", False),
        ocr_pdfs=ingest.get("ocr_pdfs", True),
        ocr_max_pages=ingest.get("ocr_max_pages", 5),
        ocr_language=ingest.get("ocr_language", "eng"),
        text_excerpt_chars=ingest.get("text_excerpt_chars", 20000),
        flag_zero_byte=r0.get("flag_zero_byte", True),
        flag_duplicates=r0.get("flag_duplicates", True),
        junk_patterns=r0.get("junk_patterns", []),
        known_hash_list=r0.get("known_hash_list", ""),
        rounds=rounds,
    )


@lru_cache
def get_settings() -> Settings:
    return load_settings()
