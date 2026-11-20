"""Staged triage logic.

Round 0  - automatic flags (empty, duplicate, junk, known software). Staff confirm
           a flag (discard) or rescue the file (keep). Unflagged files skip Round 0.
Round 1+ - configured rounds. A file enters round N if it was kept (or "maybe") in
           the round before. A discard at any round removes it from later rounds.
           Changing an earlier decision re-flows the file through the later rounds.
"""

from __future__ import annotations

import csv
import io
from collections import defaultdict

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .config import Settings
from .models import Decision, FileRecord, User

PASSING = {"keep", "maybe"}


def latest_decisions(s: Session, file_ids: list[int]) -> dict[int, dict[int, Decision]]:
    """{file_id: {round: latest Decision}}"""
    out: dict[int, dict[int, Decision]] = defaultdict(dict)
    if not file_ids:
        return out
    for i in range(0, len(file_ids), 900):
        chunk = file_ids[i:i + 900]
        sub = (select(func.max(Decision.id)).where(Decision.file_id.in_(chunk), Decision.undone.is_(False))
               .group_by(Decision.file_id, Decision.round))
        for d in s.scalars(select(Decision).where(Decision.id.in_(sub))):
            out[d.file_id][d.round] = d
    return out


def compute_position(rec: FileRecord, decisions: dict[int, Decision], settings: Settings) -> tuple[int, str]:
    if rec.flags:
        d0 = decisions.get(0)
        if d0 is None:
            return 0, "pending"
        if d0.decision not in PASSING:
            return 0, "discarded"
    last = 0
    for rnd in settings.rounds:
        last = rnd.number
        d = decisions.get(rnd.number)
        if d is None:
            return rnd.number, "pending"
        if d.decision not in PASSING:
            return rnd.number, "discarded"
    return last, "kept"


def recompute(s: Session, recs: list[FileRecord], settings: Settings) -> None:
    latest = latest_decisions(s, [r.id for r in recs])
    for r in recs:
        r.reached, r.state = compute_position(r, latest.get(r.id, {}), settings)


def allowed_choices(settings: Settings, round_no: int) -> list[str]:
    if round_no == 0:
        return ["keep", "discard"]
    rnd = settings.round(round_no)
    return rnd.choices if rnd else []


def eligible(s: Session, file_ids: list[int], round_no: int, decision: str,
             settings: Settings) -> list[FileRecord]:
    """Validate a decision and return the files it can apply to in this round."""
    if decision not in allowed_choices(settings, round_no):
        raise ValueError(f"'{decision}' is not a valid choice for round {round_no}")
    recs = s.scalars(select(FileRecord).where(FileRecord.id.in_(file_ids))).all()
    return [r for r in recs if r.reached >= round_no and (round_no > 0 or r.flags)]


def decide(s: Session, user: User, file_ids: list[int], round_no: int, decision: str,
           settings: Settings, note: str = "", bulk: bool = False) -> list[FileRecord]:
    """Record decisions directly in a database (used by tests and single-machine tools)."""
    eligible_recs = eligible(s, file_ids, round_no, decision, settings)
    for r in eligible_recs:
        s.add(Decision(file_id=r.id, round=round_no, decision=decision, note=note,
                       user_id=user.id, bulk=bulk))
    s.flush()
    recompute(s, eligible_recs, settings)
    s.flush()
    return eligible_recs


def round_stats(s: Session, collection_id: int, settings: Settings) -> list[dict]:
    """Per round: how many files are in it, and how many are decided each way."""
    rows = s.execute(select(FileRecord.reached, FileRecord.state, func.count())
                     .where(FileRecord.collection_id == collection_id)
                     .group_by(FileRecord.reached, FileRecord.state)).all()
    total_flagged = s.scalar(select(func.count()).where(FileRecord.collection_id == collection_id,
                                                         FileRecord.flags != "")) or 0
    rounds = [(0, "Automatic flags")] + [(r.number, r.name) for r in settings.rounds]
    stats = []
    for num, name in rounds:
        in_round = pending = discarded = 0
        for reached, state, n in rows:
            if num == 0:
                continue
            if reached >= num:
                in_round += n
                if reached == num and state == "pending":
                    pending += n
                if reached == num and state == "discarded":
                    discarded += n
        if num == 0:
            in_round = total_flagged
            pending = sum(n for reached, st, n in rows if reached == 0 and st == "pending")
            discarded = sum(n for reached, st, n in rows if reached == 0 and st == "discarded")
        stats.append({"number": num, "name": name, "total": in_round, "pending": pending,
                      "discarded": discarded, "passed": in_round - pending - discarded,
                      "choices": allowed_choices(settings, num)})
    return stats


def overall(s: Session, collection_id: int) -> dict:
    rows = s.execute(select(FileRecord.state, func.count(), func.coalesce(func.sum(FileRecord.size), 0))
                     .where(FileRecord.collection_id == collection_id)
                     .group_by(FileRecord.state)).all()
    out = {"pending": [0, 0], "discarded": [0, 0], "kept": [0, 0]}
    for st, n, size in rows:
        out[st] = [n, int(size)]
    out["total"] = [sum(v[0] for v in out.values()), sum(v[1] for v in out.values())]
    return out


def report_csv(s: Session, collection_id: int, settings: Settings) -> str:
    recs = s.scalars(select(FileRecord).where(FileRecord.collection_id == collection_id)
                     .order_by(FileRecord.rel_path)).all()
    latest = latest_decisions(s, [r.id for r in recs])
    users = {u.id: u.username for u in s.scalars(select(User))}
    rounds = [0] + [r.number for r in settings.rounds]
    buf = io.StringIO()
    w = csv.writer(buf)
    header = ["path", "size", "sha256", "md5", "format_id", "format_name", "mime", "flags",
              "duplicate_of", "final_state", "decided_at_round"]
    for n in rounds:
        header += [f"r{n}_decision", f"r{n}_by", f"r{n}_at", f"r{n}_note"]
    w.writerow(header)
    by_id = {r.id: r.rel_path for r in recs}
    for r in recs:
        row = [r.rel_path, r.size, r.sha256, r.md5, r.format_id, r.format_name, r.mime, r.flags,
               by_id.get(r.duplicate_of_id, ""), r.state, r.reached]
        for n in rounds:
            d = latest.get(r.id, {}).get(n)
            row += [d.decision, users.get(d.user_id, ""), d.created_at.isoformat(), d.note] if d else ["", "", "", ""]
        w.writerow(row)
    return buf.getvalue()
