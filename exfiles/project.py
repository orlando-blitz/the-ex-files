"""Project folders: The Ex-Files' serverless, shared-drive storage.

A project folder lives on a shared drive and holds everything a team needs:

    MyProject/
      exfiles-project.json      project id, name, where the collection is, who created it
      config.toml              rounds and rules, shared by everyone on the project
      users.json               staff accounts and PIN hashes; only the project admin edits it
      catalog.db               the scan results (written only by whoever runs a scan)
      derivatives/             thumbnails, previews, OCR text
      decisions/0001.jsonl     one append-only decision log per person

Nobody ever writes to the same file as anyone else at the same time, which is what
makes this safe on SMB / network drives where SQLite locking can't be trusted.
Each computer keeps a local working copy (a cache) of the catalogue and merges
everyone's decision logs into it.

Each log line carries a hash of the previous line, so edits or deletions to a log
are detected and reported, even though they can't be prevented.
"""

from __future__ import annotations

import hashlib
import json
import os
import secrets
import shutil
import tempfile
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import select

from .auth import hash_password, verify_password
from .config import DEFAULT_CONFIG, Settings, load_settings
from contextlib import contextmanager

from .db import make_session_factory
from .models import Collection, Decision, FileRecord, User

PROJECT_FILE = "exfiles-project.json"
import logging
log = logging.getLogger("exfiles.project")
ROLES = ("reviewer", "admin")
MIN_PIN = 4


def app_home() -> Path:
    base = os.environ.get("EXFILES_HOME")
    if base:
        return Path(base)
    if os.name == "nt":
        return Path(os.environ.get("LOCALAPPDATA", Path.home())) / "The Ex-Files"
    return Path.home() / ".exfiles"


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _write_json_atomic(path: Path, data) -> None:
    tmp = path.with_name(f".{path.name}.{secrets.token_hex(4)}.tmp")
    tmp.write_text(json.dumps(data, indent=2))
    os.replace(tmp, path)


def _line_hash(prev: str, body: dict) -> str:
    return hashlib.sha256((prev + json.dumps(body, sort_keys=True, separators=(",", ":"))).encode()).hexdigest()


class ProjectError(Exception):
    pass


class Project:
    def __init__(self, folder: Path):
        self.folder = Path(folder).resolve()
        meta_path = self.folder / PROJECT_FILE
        if not meta_path.exists():
            raise ProjectError(f"No Ex-Files project in {self.folder}")
        self.meta = json.loads(meta_path.read_text())
        self.id = self.meta["id"]
        self.cache = app_home() / "projects" / self.id
        self.cache.mkdir(parents=True, exist_ok=True)
        (self.folder / "decisions").mkdir(exist_ok=True)
        self.settings = self._settings()
        self._lock = threading.RLock()
        self._last_sync = 0.0
        self.warnings: list[str] = []
        log.info("Opened project '%s' at %s", self.meta["name"], self.folder)
        log.debug("Local working copy: %s", self.cache)
        self.scan_status = {"running": False, "message": ""}
        self.export_status = {"running": False, "message": "", "result": None}
        self._open_state_db()

    # ---------- creation ----------
    @classmethod
    def create(cls, folder: Path, name: str, source: Path, admin_username: str,
               admin_pin: str, admin_name: str = "") -> tuple["Project", str]:
        """Create a project. Returns (project, recovery_code)."""
        folder, source = Path(folder).resolve(), Path(source).resolve()
        if (folder / PROJECT_FILE).exists():
            raise ProjectError("That folder already contains an Ex-Files project")
        if not source.is_dir():
            raise ProjectError(f"Collection folder not found: {source}")
        if folder == source or folder.is_relative_to(source):
            raise ProjectError("Put the project folder outside the collection folder")
        _check_pin(admin_pin)
        _check_username(admin_username)
        folder.mkdir(parents=True, exist_ok=True)
        for sub in ("decisions", "derivatives"):
            (folder / sub).mkdir(exist_ok=True)
        recovery = "-".join(secrets.token_hex(2).upper() for _ in range(4))
        meta = {
            "format": 1, "id": str(uuid.uuid4()), "name": name.strip() or folder.name,
            "created_at": now_iso(), "created_by": admin_username,
            "source_absolute": str(source),
            "source_relative": _relpath(source, folder),
            "recovery_hash": hash_password(recovery),
        }
        _write_json_atomic(folder / PROJECT_FILE, meta)
        shutil.copy(DEFAULT_CONFIG, folder / "config.toml")
        users = {"next_id": 2, "users": [{
            "id": 1, "username": admin_username, "display_name": admin_name or admin_username,
            "role": "admin", "pin_hash": hash_password(admin_pin), "active": True,
            "created_at": now_iso(), "created_by": admin_username}]}
        _write_json_atomic(folder / "users.json", users)
        log.info("Created project '%s' in %s (admin: %s; collection: %s)", meta["name"], folder, admin_username, source)
        proj = cls(folder)
        proj.log_event(1, "project_created", meta["name"])
        return proj, recovery

    # ---------- settings & local cache ----------
    def _settings(self) -> Settings:
        cfg = self.folder / "config.toml"
        s = load_settings(cfg if cfg.exists() else None)
        s.database_url = f"sqlite:///{(self.cache / 'state.db').as_posix()}"
        s.derivatives_dir = self.folder / "derivatives"
        return s

    def _catalog_stamp(self) -> str:
        cat = self.folder / "catalog.db"
        if not cat.exists():
            return ""
        st = cat.stat()
        return f"{st.st_size}:{st.st_mtime_ns}"

    def _open_state_db(self) -> None:
        """(Re)build the local working copy if the shared catalogue has changed."""
        stamp_file = self.cache / "catalog.stamp"
        stamp = self._catalog_stamp()
        state = self.cache / "state.db"
        self._dispose()  # release the old working copy before replacing it (required on Windows)
        if not state.exists() or not stamp_file.exists() or stamp_file.read_text() != stamp:
            for f in self.cache.glob("state.db*"):
                f.unlink()
            if stamp:
                shutil.copy(self.folder / "catalog.db", state)
            stamp_file.write_text(stamp)
            (self.cache / "offsets.json").unlink(missing_ok=True)
        self._engine, self._Session = make_session_factory(self.settings.database_url)
        self.sync(force=True)

    def _dispose(self) -> None:
        if getattr(self, "_engine", None) is not None:
            self._engine.dispose()
            self._engine = None

    @contextmanager
    def session_scope(self):
        s = self._Session()
        try:
            yield s
            s.commit()
        except Exception:
            s.rollback()
            raise
        finally:
            s.close()

    def new_session(self):
        return self._Session()

    # ---------- users ----------
    def users(self) -> list[dict]:
        return json.loads((self.folder / "users.json").read_text())["users"]

    def user(self, uid: int) -> dict | None:
        return next((u for u in self.users() if u["id"] == uid), None)

    def authenticate(self, username: str, pin: str) -> dict | None:
        u = next((u for u in self.users() if u["username"].lower() == username.strip().lower()), None)
        if u and u["active"] and verify_password(pin, u["pin_hash"]):
            log.info("%s logged in", u["username"])
            return u
        log.warning("Failed login for '%s' (%s)", username.strip()[:40],
                    "unknown user" if not u else ("disabled" if not u["active"] else "wrong PIN"))
        return None

    def _edit_users(self, actor_id: int, fn) -> dict:
        actor = self.user(actor_id)
        if not actor or actor["role"] != "admin" or not actor["active"]:
            raise ProjectError("Only a project admin can manage people")
        with self._lock:
            path = self.folder / "users.json"
            data = json.loads(path.read_text())
            result = fn(data)
            _write_json_atomic(path, data)
        self._mirror_users()
        return result

    def add_user(self, actor_id: int, username: str, pin: str, display_name: str = "",
                 role: str = "reviewer") -> dict:
        _check_username(username)
        _check_pin(pin)
        if role not in ROLES:
            raise ProjectError(f"Role must be one of {', '.join(ROLES)}")

        def fn(data):
            if any(u["username"].lower() == username.lower() for u in data["users"]):
                raise ProjectError(f"{username} already exists")
            u = {"id": data["next_id"], "username": username, "display_name": display_name or username,
                 "role": role, "pin_hash": hash_password(pin), "active": True,
                 "created_at": now_iso(), "created_by": self.user(actor_id)["username"]}
            data["next_id"] += 1
            data["users"].append(u)
            return u
        u = self._edit_users(actor_id, fn)
        log.info("Added %s as %s", username, role)
        self.log_event(actor_id, "user_added", f"{username} ({role})")
        return u

    def update_user(self, actor_id: int, uid: int, *, pin: str | None = None,
                    active: bool | None = None, role: str | None = None) -> None:
        if pin is not None:
            _check_pin(pin)
        if role is not None and role not in ROLES:
            raise ProjectError("Unknown role")

        def fn(data):
            u = next((x for x in data["users"] if x["id"] == uid), None)
            if not u:
                raise ProjectError("No such person")
            if pin is not None:
                u["pin_hash"] = hash_password(pin)
            if active is not None:
                u["active"] = active
            if role is not None:
                u["role"] = role
            admins = [x for x in data["users"] if x["role"] == "admin" and x["active"]]
            if not admins:
                raise ProjectError("A project needs at least one active admin")
        self._edit_users(actor_id, fn)
        what = ", ".join(k for k, v in (("PIN reset", pin), ("active", active), ("role", role)) if v is not None)
        log.info("Changed person %s: %s", uid, what)
        self.log_event(actor_id, "user_changed", f"user {uid}: {what}")

    def recover_admin(self, recovery_code: str, username: str, new_pin: str) -> None:
        """Reset an admin's PIN with the recovery code shown when the project was created."""
        if not verify_password(recovery_code.strip().upper(), self.meta["recovery_hash"]):
            log.warning("Admin recovery attempted with a wrong code (for '%s')", username[:40])
            raise ProjectError("Recovery code not recognised")
        log.info("Admin PIN reset with recovery code for %s", username)
        _check_pin(new_pin)
        path = self.folder / "users.json"
        data = json.loads(path.read_text())
        u = next((x for x in data["users"] if x["username"].lower() == username.lower()), None)
        if not u or u["role"] != "admin":
            raise ProjectError("That person isn't an admin of this project")
        u["pin_hash"], u["active"] = hash_password(new_pin), True
        _write_json_atomic(path, data)
        self.log_event(u["id"], "admin_recovered", username)

    def _mirror_users(self) -> None:
        with self.session_scope() as s:
            for u in self.users():
                row = s.get(User, u["id"]) or User(id=u["id"], password_hash="")
                row.username, row.display_name = u["username"], u["display_name"]
                row.role, row.active = u["role"], u["active"]
                s.merge(row)

    # ---------- collection location ----------
    def source_dir(self) -> Path | None:
        """Where the collection is on *this* computer (drive letters differ between machines)."""
        override = self.cache / "source_override.txt"
        candidates = []
        if override.exists():
            candidates.append(Path(override.read_text().strip()))
        if self.meta.get("source_relative"):
            candidates.append((self.folder / self.meta["source_relative"]).resolve())
        candidates.append(Path(self.meta["source_absolute"]))
        return next((c for c in candidates if c.is_dir()), None)

    def set_source_override(self, path: Path) -> None:
        if not Path(path).is_dir():
            raise ProjectError("Folder not found")
        (self.cache / "source_override.txt").write_text(str(Path(path).resolve()))

    # ---------- decision logs ----------
    def _log_path(self, uid: int) -> Path:
        return self.folder / "decisions" / f"{uid:04d}.jsonl"

    def _last_hash(self, path: Path) -> str:
        if not path.exists():
            return ""
        last = ""
        with path.open("rb") as fh:
            for line in fh:
                if line.endswith(b"\n"):
                    last = line
        return json.loads(last)["hash"] if last else ""

    def append(self, uid: int, entries: list[dict]) -> None:
        """Append entries to this person's log. Raises if the shared drive can't be written."""
        path = self._log_path(uid)
        with self._lock:
            prev = self._last_hash(path)
            lines = []
            for body in entries:
                body = {"v": 1, "user": uid, **body}
                h = _line_hash(prev, body)
                lines.append(json.dumps({**body, "prev": prev, "hash": h}, separators=(",", ":")))
                prev = h
            with path.open("a", encoding="utf-8") as fh:
                fh.write("\n".join(lines) + "\n")
                fh.flush()
                os.fsync(fh.fileno())

    def log_event(self, uid: int, action: str, detail: str = "") -> None:
        self.append(uid, [{"type": "event", "uid": str(uuid.uuid4()), "action": action,
                           "detail": detail, "at": now_iso()}])

    def record_decisions(self, uid: int, recs: list[FileRecord], round_no: int, decision: str,
                         note: str, bulk: bool) -> list[dict]:
        at, batch = now_iso(), str(uuid.uuid4())
        entries = [{"type": "decision", "uid": str(uuid.uuid4()), "file_id": r.id, "path": r.rel_path,
                    "sha256": r.sha256, "round": round_no, "decision": decision, "note": note,
                    "bulk": bulk, "batch": batch, "at": at} for r in recs]
        self.append(uid, entries)
        log.info("%s: Round %s %s × %d%s", (self.user(uid) or {}).get("username", uid), round_no, decision,
                 len(recs), f" ({recs[0].rel_path})" if len(recs) == 1 else "")
        self.sync(force=True)
        return entries

    def undo_last(self, uid: int, round_no: int) -> dict | None:
        """Undo this person's most recent decision (or batch of decisions) in a round.

        Nothing is deleted: an 'undo' entry is added to their log, and the decisions it
        reverses stay in the history marked as undone.
        """
        self.sync(force=True)
        with self.session_scope() as s:
            last = s.scalars(select(Decision).where(Decision.user_id == uid, Decision.round == round_no,
                                                    Decision.undone.is_(False))
                             .order_by(Decision.created_at.desc(), Decision.id.desc()).limit(1)).first()
            if last is None:
                return None
            q = select(Decision).where(Decision.undone.is_(False), Decision.user_id == uid)
            q = q.where(Decision.batch == last.batch) if last.batch else q.where(Decision.id == last.id)
            targets = list(s.scalars(q))
            info = {"decision": last.decision, "file_ids": [d.file_id for d in targets],
                    "uids": [d.uid for d in targets]}
            paths = [s.get(FileRecord, d.file_id).rel_path for d in targets[:1]]
        self.append(uid, [{"type": "undo", "uid": str(uuid.uuid4()), "targets": info["uids"],
                           "round": round_no, "at": now_iso()}])
        log.info("%s: undid Round %s %s × %d%s", (self.user(uid) or {}).get("username", uid), round_no,
                 info["decision"], len(info["uids"]), f" ({paths[0]})" if len(info["uids"]) == 1 else "")
        self.sync(force=True)
        return info

    def sync(self, force: bool = False) -> int:
        """Merge new lines from everyone's logs into the local cache. Returns lines imported."""
        with self._lock:
            if not force and time.monotonic() - self._last_sync < 3:
                return 0
            self._last_sync = time.monotonic()
            if self._catalog_stamp() != (self.cache / "catalog.stamp").read_text():
                self._open_state_db()  # someone re-scanned: rebuild and re-import everything
                return -1
            self._mirror_users()
            off_path = self.cache / "offsets.json"
            offsets = json.loads(off_path.read_text()) if off_path.exists() else {}
            imported, touched = 0, set()
            warnings = []
            from .triage import recompute
            with self.session_scope() as s:
                known_files = set(s.scalars(select(FileRecord.id)))
                known_uids = set(s.scalars(select(Decision.uid)))
                undo_targets: set[str] = set()
                for logfile in sorted((self.folder / "decisions").glob("*.jsonl")):
                    st = offsets.get(logfile.name, {"pos": 0, "prev": ""})
                    with logfile.open("rb") as fh:
                        fh.seek(st["pos"])
                        data = fh.read()
                    end = data.rfind(b"\n") + 1  # ignore a half-written last line
                    prev = st["prev"]
                    for raw in data[:end].splitlines():
                        if not raw.strip():
                            continue
                        try:
                            entry = json.loads(raw)
                        except json.JSONDecodeError:
                            warnings.append(f"Unreadable line in {logfile.name}")
                            continue
                        body = {k: v for k, v in entry.items() if k not in ("prev", "hash")}
                        if entry.get("prev") != prev or _line_hash(prev, body) != entry.get("hash"):
                            warnings.append(f"Decision log {logfile.name} has been altered or was written "
                                            f"from two computers at once (near {entry.get('at', '?')})")
                        prev = entry.get("hash", "")
                        if entry.get("type") == "undo":  # safe to re-apply, so no bookkeeping needed
                            undo_targets.update(entry.get("targets", []))
                            imported += 1
                            continue
                        if entry.get("type") != "decision" or entry.get("file_id") not in known_files:
                            continue
                        if entry["uid"] in known_uids:
                            continue
                        known_uids.add(entry["uid"])
                        s.add(Decision(uid=entry["uid"], file_id=entry["file_id"], round=entry["round"],
                                       decision=entry["decision"], note=entry.get("note", ""),
                                       user_id=entry["user"], bulk=entry.get("bulk", False),
                                       batch=entry.get("batch"),
                                       created_at=datetime.fromisoformat(entry["at"])))
                        touched.add(entry["file_id"])
                        imported += 1
                    offsets[logfile.name] = {"pos": st["pos"] + end, "prev": prev}
                s.flush()
                if undo_targets:
                    for d in s.scalars(select(Decision).where(Decision.uid.in_(undo_targets),
                                                              Decision.undone.is_(False))):
                        d.undone = True
                        touched.add(d.file_id)
                    s.flush()
                if touched:
                    recs = list(s.scalars(select(FileRecord).where(FileRecord.id.in_(touched))))
                    recompute(s, recs, self.settings)
            off_path.write_text(json.dumps(offsets))
            for w in set(warnings) - set(self.warnings):
                log.warning(w)
            self.warnings = sorted(set(self.warnings + warnings))
            if imported:
                log.debug("Synced %d decisions from the project folder", imported)
            return imported

    # ---------- scanning ----------
    def scan(self, uid: int, progress=lambda m: None, workers: int = 4) -> dict:
        """Scan the collection into a local copy of the catalogue, then publish it atomically."""
        from .ingest import ingest
        src = self.source_dir()
        if src is None:
            raise ProjectError("Can't find the collection folder from this computer")
        with tempfile.TemporaryDirectory(dir=self.cache) as tmp:
            work = Path(tmp) / "catalog.db"
            if (self.folder / "catalog.db").exists():
                shutil.copy(self.folder / "catalog.db", work)
            engine, Session_ = make_session_factory(f"sqlite:///{work.as_posix()}")
            try:
                with Session_() as s:
                    col = s.get(Collection, 1)
                    if col is None:
                        col = Collection(id=1, name=self.meta["name"], source_path=str(src))
                        s.add(col)
                        s.flush()
                    col.source_path = str(src)
                    summary = ingest(s, col, self.settings, user_id=uid, progress=progress, workers=workers)
                    col.status = "ready"
                    s.query(Decision).delete()  # decisions live in the logs, never in the catalogue
                    s.commit()
            finally:
                engine.dispose()
            staged = self.folder / f".catalog.{secrets.token_hex(4)}.tmp"
            shutil.copy(work, staged)
            os.replace(staged, self.folder / "catalog.db")
        self.log_event(uid, "scan", json.dumps(summary))
        self._open_state_db()
        return summary

    def start_scan(self, uid: int) -> None:
        if self.scan_status["running"] or self.export_status["running"]:
            raise ProjectError("A scan or export is already running")
        self.scan_status = {"running": True, "message": "Starting"}

        def run():
            try:
                summary = self.scan(uid, progress=lambda m: self.scan_status.update(message=m))
                self.scan_status = {"running": False, "message": f"Scan finished: {summary['new_files']} new files"}
            except Exception as exc:
                log.exception("Scan failed")
                self.scan_status = {"running": False, "message": f"Scan failed: {exc}"}
        threading.Thread(target=run, daemon=True).start()

    # ---------- export (admin sign-off) ----------
    def exports(self) -> list[dict]:
        p = self.folder / "exports.json"
        return json.loads(p.read_text()) if p.exists() else []

    def export_plan(self, one_copy_of_duplicates: bool = False):
        from .export import plan_export
        with self.session_scope() as s:
            plan = plan_export(s, one_copy_of_duplicates)
            s.expunge_all()
        return plan

    def start_export(self, uid: int, pin: str, dest: Path, name: str, *, bag: bool = True,
                     one_copy_of_duplicates: bool = False, note: str = "", wait: bool = False) -> None:
        """Admin approves (re-entering their PIN) and the copy runs."""
        from .export import run_export
        from .triage import report_csv
        user = self.user(uid)
        if not user or user["role"] != "admin" or not user["active"]:
            raise ProjectError("Only a project admin can approve an export")
        if not verify_password(pin, user["pin_hash"]):
            raise ProjectError("PIN not recognised. The export was not approved.")
        if self.export_status["running"] or self.scan_status["running"]:
            raise ProjectError("Wait for the current scan or export to finish")
        src = self.source_dir()
        if src is None:
            raise ProjectError("Can't find the collection folder from this computer")
        dest = Path(dest)
        if not dest.is_dir():
            raise ProjectError(f"Export folder not found: {dest}")
        name = name.strip()
        if not name or any(c in name for c in '\\/:*?"<>|'):
            raise ProjectError("Give the export a folder name without \\ / : * ? \" < > |")
        if (dest / name).exists():
            raise ProjectError(f"{dest / name} already exists")
        self.sync(force=True)
        plan = self.export_plan(one_copy_of_duplicates)
        if plan.pending:
            raise ProjectError(f"{plan.pending} files still need a decision. Finish every round first.")
        if not plan.files:
            raise ProjectError("No files have been kept, so there's nothing to export")
        with self.session_scope() as s:
            report = report_csv(s, 1, self.settings)
        self.log_event(uid, "export_approved", json.dumps(
            {"files": len(plan.files), "bytes": plan.total_bytes, "destination": str(dest / name),
             "bag": bag, "note": note}))
        log.info("Export approved by %s: %d files (%d bytes) to %s", user["username"], len(plan.files),
                 plan.total_bytes, dest / name)
        self.export_status = {"running": True, "message": "Approved. Starting copy", "result": None}

        def run():
            try:
                result = run_export(plan, src, dest, name, bag=bag, approved_by=user["display_name"],
                                    approval_note=note, report_csv=report, project_name=self.meta["name"],
                                    progress=lambda m: (log.info(m), self.export_status.update(message=m)))
                self.log_event(uid, "export_finished", json.dumps(
                    {k: result[k] for k in ("folder", "files", "bytes", "verified", "manifest_sha256")}
                    | {"failures": len(result["failures"])}))
                with self._lock:
                    hist = self.exports()
                    hist.insert(0, {k: v for k, v in result.items() if k != "failures"}
                                | {"failure_count": len(result["failures"])})
                    _write_json_atomic(self.folder / "exports.json", hist)
                ok = not result["failures"]
                for f in result["failures"]:
                    log.error("Export problem: %s: %s", f["path"], f["problem"])
                log.info("Export finished: %s of %s files verified, %d problems. Folder: %s",
                         result["verified"], result["files"], len(result["failures"]), result["folder"])
                self.export_status = {"running": False, "result": result, "message":
                                      f"Export complete: {result['verified']} of {result['files']} files verified"
                                      + ("" if ok else f", {len(result['failures'])} problems")}
            except Exception as exc:
                log.exception("Export failed")
                self.export_status = {"running": False, "result": None, "message": f"Export failed: {exc}"}
        if wait:
            run()
        else:
            threading.Thread(target=run, daemon=True).start()

    def has_catalog(self) -> bool:
        return (self.folder / "catalog.db").exists()


def _relpath(target: Path, start: Path) -> str:
    try:
        return os.path.relpath(target, start)
    except ValueError:  # different drives on Windows
        return ""


def _check_pin(pin: str) -> None:
    if len(pin) < MIN_PIN:
        raise ProjectError(f"PIN must be at least {MIN_PIN} characters")


def _check_username(name: str) -> None:
    if not name or not all(c.isalnum() or c in "._-" for c in name) or len(name) > 40:
        raise ProjectError("Usernames can use letters, numbers, dot, dash and underscore")


# ---------- recently opened projects (per computer) ----------
def recent_projects() -> list[dict]:
    p = app_home() / "recent.json"
    try:
        items = json.loads(p.read_text())
    except (OSError, json.JSONDecodeError):
        return []
    return [i for i in items if Path(i["path"], PROJECT_FILE).exists()]


def remember_project(proj: Project) -> None:
    p = app_home() / "recent.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    items = [i for i in recent_projects() if i["path"] != str(proj.folder)]
    items.insert(0, {"path": str(proj.folder), "name": proj.meta["name"]})
    p.write_text(json.dumps(items[:10], indent=2))
