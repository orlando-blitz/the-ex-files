"""The Ex-Files desktop app: a local web interface for one project folder at a time.

Runs on 127.0.0.1 on each person's own computer. Shared state lives in the project
folder on the network drive (see project.py); nothing needs a server.
"""

from __future__ import annotations

import logging
import secrets
import subprocess
import sys
import time
from pathlib import Path

from fastapi import Depends, FastAPI, Form, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel
from sqlalchemy import and_, case, func, or_, select
from sqlalchemy.orm import Session
from starlette.middleware.sessions import SessionMiddleware

from . import __version__
from .models import Collection, Decision, FileRecord, User
from .project import ROLES, Project, ProjectError, recent_projects, remember_project
from .rules import FLAG_LABELS
from .tools import TOOLS, tool_status
from .triage import allowed_choices, eligible, overall, report_csv, round_stats

HERE = Path(__file__).resolve().parent
log = logging.getLogger("exfiles.app")
templates = Jinja2Templates(directory=HERE / "templates")
templates.env.globals["version"] = __version__
CID = 1  # one collection per project

# Collection content is untrusted: only these types are served inline; everything else
# is served as plain text or a download, inside a sandbox CSP.
SAFE_INLINE = ("image/jpeg", "image/png", "image/gif", "image/webp", "image/bmp",
               "application/pdf", "audio/", "video/")


def human_size(n: int) -> str:
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return str(n)


templates.env.filters["size"] = human_size


class DecideBody(BaseModel):
    file_ids: list[int]
    round: int
    decision: str
    note: str = ""
    bulk: bool = False


class UndoBody(BaseModel):
    round: int


class NeedsProject(Exception):
    pass


class NeedsLogin(Exception):
    pass


def create_app(secret_key: str | None = None) -> FastAPI:
    app = FastAPI(title="The Ex-Files", version=__version__)
    app.state.project = None
    app.add_middleware(SessionMiddleware, secret_key=secret_key or secrets.token_hex(32),
                       same_site="strict", max_age=60 * 60 * 12)
    app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")

    @app.middleware("http")
    async def log_requests(request: Request, call_next):
        t0 = time.perf_counter()
        try:
            response = await call_next(request)
        except Exception:
            log.exception("Error handling %s %s", request.method, request.url.path)
            from .log import log_dir
            return templates.TemplateResponse(request, "error.html", {"user": None, "project": app.state.project,
                                              "logfile": log_dir() / "exfiles.log"}, status_code=500)
        ms = (time.perf_counter() - t0) * 1000
        if not request.url.path.startswith("/static"):
            lvl = logging.WARNING if response.status_code >= 500 else logging.DEBUG
            log.log(lvl, "%s %s -> %s (%.0f ms)", request.method, request.url.path, response.status_code, ms)
        return response

    @app.post("/api/client-log")
    async def client_log(request: Request):
        """Errors from the browser side, so they end up in the same log."""
        try:
            data = await request.json()
        except Exception:
            data = {}
        log.error("Browser error on %s: %s %s", str(data.get("page", "?"))[:200],
                  str(data.get("message", ""))[:500], str(data.get("where", ""))[:200])
        return {"ok": True}

    def proj() -> Project:
        if app.state.project is None:
            raise NeedsProject()
        return app.state.project

    def get_session():
        s = proj().new_session()
        try:
            yield s
        finally:
            s.close()

    def open_project(p: Project):
        app.state.project = p
        remember_project(p)

    # ---------- auth ----------
    def current_user(request: Request) -> User:
        p = proj()
        uid = request.session.get("uid")
        if not uid or request.session.get("project") != p.id:
            raise NeedsLogin()
        u = p.user(uid)
        if not u or not u["active"]:
            request.session.clear()
            raise NeedsLogin()
        p.sync()
        return User(id=u["id"], username=u["username"], display_name=u["display_name"],
                    role=u["role"], active=True, password_hash="")

    def admin_only(user: User = Depends(current_user)) -> User:
        if user.role != "admin":
            raise HTTPException(403, "Only a project admin can do that")
        return user

    @app.exception_handler(NeedsProject)
    async def _np(request: Request, exc):
        if request.url.path.startswith("/api/"):
            return JSONResponse({"detail": "No project open"}, status_code=401)
        return RedirectResponse("/start", status_code=303)

    @app.exception_handler(NeedsLogin)
    async def _nl(request: Request, exc):
        if request.url.path.startswith("/api/"):
            return JSONResponse({"detail": "Not logged in"}, status_code=401)
        return RedirectResponse("/login", status_code=303)

    def page(request: Request, name: str, user: User | None = None, **ctx):
        return templates.TemplateResponse(request, name, {"user": user, "project": app.state.project, **ctx})

    # ---------- start: create / open a project ----------
    @app.get("/")
    def home(user: User = Depends(current_user)):
        return RedirectResponse(f"/c/{CID}", status_code=303)

    @app.get("/start")
    def start(request: Request):
        return page(request, "start.html", recent=recent_projects(), error=None, form={})

    @app.post("/start/open")
    def start_open(request: Request, path: str = Form(...)):
        try:
            open_project(Project(Path(path.strip().strip('"'))))
        except (ProjectError, OSError) as e:
            log.warning("Couldn't open project %s: %s", path, e)
            return page(request, "start.html", recent=recent_projects(), error=str(e), form={"path": path})
        request.session.clear()
        return RedirectResponse("/login", status_code=303)

    @app.post("/start/create")
    def start_create(request: Request, folder: str = Form(...), source: str = Form(...), name: str = Form(""),
                     username: str = Form(...), display_name: str = Form(""), pin: str = Form(...),
                     pin2: str = Form(...)):
        form = dict(folder=folder, source=source, name=name, username=username, display_name=display_name)
        try:
            if pin != pin2:
                raise ProjectError("The two PINs don't match")
            p, recovery = Project.create(Path(folder.strip().strip('"')), name, Path(source.strip().strip('"')),
                                         username.strip(), pin, display_name.strip())
        except (ProjectError, OSError) as e:
            log.warning("Couldn't create project: %s", e)
            return page(request, "start.html", recent=recent_projects(), error=str(e), form=form, mode="create")
        open_project(p)
        admin = p.users()[0]
        request.session.clear()
        request.session.update(uid=admin["id"], project=p.id)
        return page(request, "created.html", recovery=recovery)

    @app.post("/api/pick-folder")
    def pick_folder():
        """Open the computer's own folder chooser (this app runs locally)."""
        cmd = [sys.executable, "--pick-folder"] if getattr(sys, "frozen", False) \
            else [sys.executable, "-m", "exfiles", "pick-folder"]
        try:
            out = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                                 timeout=600).stdout.strip()
        except (subprocess.SubprocessError, OSError):
            out = ""
        return {"path": out}

    @app.post("/close-project")
    def close_project(request: Request):
        request.session.clear()
        app.state.project = None
        return RedirectResponse("/start", status_code=303)

    # ---------- login ----------
    @app.get("/login")
    def login_form(request: Request):
        proj()
        return page(request, "login.html", error=None)

    @app.post("/login")
    def login(request: Request, username: str = Form(...), pin: str = Form(...)):
        p = proj()
        u = p.authenticate(username, pin)
        if not u:
            return page(request, "login.html", error="Username or PIN not recognised")
        request.session.clear()
        request.session.update(uid=u["id"], project=p.id)
        p.log_event(u["id"], "login")
        return RedirectResponse("/", status_code=303)

    @app.post("/logout")
    def logout(request: Request):
        request.session.clear()
        return RedirectResponse("/login", status_code=303)

    @app.get("/recover")
    def recover_form(request: Request):
        proj()
        return page(request, "recover.html", error=None)

    @app.post("/recover")
    def recover(request: Request, code: str = Form(...), username: str = Form(...),
                pin: str = Form(...), pin2: str = Form(...)):
        try:
            if pin != pin2:
                raise ProjectError("The two PINs don't match")
            proj().recover_admin(code, username, pin)
        except ProjectError as e:
            return page(request, "recover.html", error=str(e))
        return RedirectResponse("/login", status_code=303)

    # ---------- project overview ----------
    @app.get("/c/{cid}")
    def collection_page(cid: int, request: Request, user: User = Depends(current_user),
                        s: Session = Depends(get_session)):
        p = proj()
        col = s.get(Collection, CID)
        folders = s.execute(
            select(FileRecord.top_folder, func.count(), func.sum(FileRecord.size),
                   func.sum(case((FileRecord.state == "kept", 1), else_=0)),
                   func.sum(case((FileRecord.state == "discarded", 1), else_=0)))
            .group_by(FileRecord.top_folder).order_by(FileRecord.top_folder)).all()
        kinds = s.execute(select(FileRecord.kind, func.count(), func.sum(FileRecord.size))
                          .group_by(FileRecord.kind).order_by(func.count().desc())).all()
        return page(request, "collection.html", user, col=col, stats=round_stats(s, CID, p.settings),
                    totals=overall(s, CID), folders=folders, kinds=kinds, source=p.source_dir(),
                    scan=p.scan_status, warnings=p.warnings,
                    tools=tool_status(), tool_labels=TOOLS)

    @app.post("/project/scan")
    def scan(user: User = Depends(admin_only)):
        try:
            proj().start_scan(user.id)
        except ProjectError as e:
            raise HTTPException(400, str(e))
        return RedirectResponse(f"/c/{CID}", status_code=303)

    @app.get("/api/scan-status")
    def scan_status(user: User = Depends(current_user)):
        return proj().scan_status

    @app.post("/project/locate")
    def locate(path: str = Form(...), user: User = Depends(current_user)):
        try:
            proj().set_source_override(Path(path.strip().strip('"')))
        except ProjectError as e:
            raise HTTPException(400, str(e))
        return RedirectResponse(f"/c/{CID}", status_code=303)

    # ---------- export (admin sign-off) ----------
    @app.get("/export")
    def export_page(request: Request, one_copy: int = 0, user: User = Depends(current_user)):
        p = proj()
        plan = p.export_plan(bool(one_copy))
        kept_dupes = len(p.export_plan(True).skipped_duplicates)
        from datetime import date
        default_name = "".join(ch if ch.isalnum() or ch in "-_ " else "_" for ch in p.meta["name"]) \
            + f" export {date.today().isoformat()}"
        return page(request, "export.html", user, plan=plan, kept_dupes=kept_dupes, one_copy=one_copy,
                    status=p.export_status, history=p.exports(), default_name=default_name,
                    source=p.source_dir(), error=None, form=None)

    @app.post("/export")
    def export_run(request: Request, dest: str = Form(...), name: str = Form(...), pin: str = Form(...),
                   note: str = Form(""), bag: str = Form(""), one_copy: str = Form(""),
                   confirm: str = Form(""), user: User = Depends(admin_only)):
        p = proj()
        try:
            if not confirm:
                raise ProjectError("Tick the box to confirm you've reviewed the decisions")
            p.start_export(user.id, pin, Path(dest.strip().strip('"')), name, bag=bool(bag),
                           one_copy_of_duplicates=bool(one_copy), note=note.strip()[:2000])
        except ProjectError as e:
            plan = p.export_plan(bool(one_copy))
            return page(request, "export.html", user, plan=plan, kept_dupes=len(p.export_plan(True).skipped_duplicates),
                        one_copy=1 if one_copy else 0, status=p.export_status, history=p.exports(),
                        default_name=name, source=p.source_dir(), error=str(e),
                        form={"dest": dest, "note": note})
        return RedirectResponse("/export", status_code=303)

    @app.get("/api/export-status")
    def export_status(user: User = Depends(current_user)):
        st = proj().export_status
        return {"running": st["running"], "message": st["message"]}

    @app.get("/c/{cid}/round/{rnd}")
    def triage_page(cid: int, rnd: int, request: Request, user: User = Depends(current_user),
                    s: Session = Depends(get_session)):
        p = proj()
        col = s.get(Collection, CID)
        if col is None:
            return RedirectResponse(f"/c/{CID}", status_code=303)
        if rnd != 0 and not p.settings.round(rnd):
            _404()
        name = "Automatic flags" if rnd == 0 else p.settings.round(rnd).name
        nums = [0] + [r.number for r in p.settings.rounds]
        return page(request, "triage.html", user, col=col, rnd=rnd, round_name=name,
                    choices=allowed_choices(p.settings, rnd), flag_labels=FLAG_LABELS, rounds=nums)

    @app.get("/c/{cid}/report.csv")
    def report(cid: int, user: User = Depends(current_user), s: Session = Depends(get_session)):
        p = proj()
        p.log_event(user.id, "report")
        fname = "".join(ch if ch.isalnum() else "_" for ch in p.meta["name"])
        return Response(report_csv(s, CID, p.settings), media_type="text/csv",
                        headers={"Content-Disposition": f'attachment; filename="{fname}_appraisal.csv"'})

    # ---------- JSON API ----------
    @app.get("/api/sync")
    def api_sync(user: User = Depends(current_user)):
        p = proj()
        return {"imported": p.sync(force=True), "warnings": p.warnings}

    @app.get("/api/c/{cid}/round/{rnd}/files")
    def list_files(cid: int, rnd: int, folder: str = "", kind: str = "", status: str = "undecided",
                   flag: str = "", q: str = "", offset: int = 0, limit: int = 300, ids_only: int = 0,
                   user: User = Depends(current_user), s: Session = Depends(get_session)):
        limit = max(1, min(limit, 1000))
        latest = (select(func.max(Decision.id)).where(Decision.round == rnd, Decision.undone.is_(False))
                  .group_by(Decision.file_id)).scalar_subquery()
        ld = select(Decision.file_id, Decision.decision).where(Decision.id.in_(latest)).subquery()
        base = [FileRecord.collection_id == CID, FileRecord.reached >= rnd]
        if rnd == 0:
            base.append(FileRecord.flags != "")

        filters = list(base)
        if folder:
            filters.append(FileRecord.folder == "" if folder == "(top level)"
                           else or_(FileRecord.folder == folder, FileRecord.folder.startswith(folder + "/")))
        if kind:
            filters.append(FileRecord.kind == kind)
        if flag:
            filters.append(FileRecord.flags.contains(flag))
        if q:
            like = f"%{q}%"
            filters.append(or_(FileRecord.rel_path.ilike(like), FileRecord.text.ilike(like)))
        if status == "undecided":
            filters.append(ld.c.decision.is_(None))
        elif status in ("keep", "maybe", "discard"):
            filters.append(ld.c.decision == status)

        stmt = (select(FileRecord, ld.c.decision).outerjoin(ld, ld.c.file_id == FileRecord.id)
                .where(and_(*filters)))
        if ids_only:  # for "apply to everything in this view"
            ids = s.scalars(select(FileRecord.id).outerjoin(ld, ld.c.file_id == FileRecord.id)
                            .where(and_(*filters)).limit(5000)).all()
            return {"ids": ids}
        total = s.scalar(select(func.count()).select_from(stmt.subquery()))
        rows = s.execute(stmt.order_by(FileRecord.rel_path).offset(offset).limit(limit)).all()

        undecided = case((ld.c.decision.is_(None), 1), else_=0)
        fq = (select(FileRecord.top_folder, func.count(), func.sum(undecided))
              .outerjoin(ld, ld.c.file_id == FileRecord.id).where(and_(*base))
              .group_by(FileRecord.top_folder).order_by(FileRecord.top_folder))
        kq = (select(FileRecord.kind, func.count()).where(and_(*base)).group_by(FileRecord.kind))
        facets = {
            "folders": [{"name": f or "(top level)", "total": t, "undecided": int(u or 0)}
                        for f, t, u in s.execute(fq)],
            "kinds": [{"name": k, "total": t} for k, t in s.execute(kq)],
        }
        if rnd == 0:
            facets["flags"] = [{"name": key, "label": label,
                                "total": s.scalar(select(func.count()).where(and_(*base),
                                                  FileRecord.flags.contains(key)))}
                               for key, label in FLAG_LABELS.items()]
        return {"total": total, "offset": offset,
                "files": [_file_json(r, d) for r, d in rows], "facets": facets}

    @app.get("/api/file/{fid}")
    def file_detail(fid: int, user: User = Depends(current_user), s: Session = Depends(get_session)):
        r = s.get(FileRecord, fid) or _404()
        hist = s.execute(select(Decision, User.display_name).join(User, User.id == Decision.user_id)
                         .where(Decision.file_id == fid).order_by(Decision.created_at.desc(),
                                                                  Decision.id.desc())).all()
        copies = s.scalars(select(FileRecord.rel_path).where(
            FileRecord.sha256 == r.sha256, FileRecord.id != r.id, FileRecord.size > 0).limit(50)).all()
        return {**_file_json(r, None), "sha256": r.sha256, "md5": r.md5,
                "mtime": r.mtime.isoformat() if r.mtime else None, "format_id": r.format_id,
                "text": (r.text or "")[:8000], "text_source": r.text_source,
                "has_preview": bool(r.preview), "state": r.state, "reached": r.reached,
                "identical_copies": copies, "original_available": proj().source_dir() is not None,
                "history": [{"round": d.round, "decision": d.decision, "by": name, "note": d.note,
                             "bulk": d.bulk, "undone": d.undone, "at": d.created_at.isoformat()}
                            for d, name in hist]}

    @app.post("/api/decide")
    def api_decide(body: DecideBody, user: User = Depends(current_user), s: Session = Depends(get_session)):
        if not body.file_ids:
            return {"updated": []}
        if len(body.file_ids) > 5000:
            raise HTTPException(400, "Too many files in one request")
        p = proj()
        try:
            recs = eligible(s, body.file_ids, body.round, body.decision, p.settings)
        except ValueError as e:
            raise HTTPException(400, str(e))
        ids = [r.id for r in recs]
        s.close()
        try:
            p.record_decisions(user.id, recs, body.round, body.decision, body.note[:2000],
                               bulk=body.bulk or len(body.file_ids) > 1)
        except OSError as e:
            log.error("Couldn't save decisions to the project folder: %s", e)
            raise HTTPException(503, f"Couldn't save to the project folder: {e}. Check the shared drive.")
        return {"updated": [{"id": i, "decision": body.decision} for i in ids]}

    @app.post("/api/undo")
    def api_undo(body: UndoBody, user: User = Depends(current_user), s: Session = Depends(get_session)):
        p = proj()
        s.close()
        try:
            info = p.undo_last(user.id, body.round)
        except OSError as e:
            log.error("Couldn't save the undo to the project folder: %s", e)
            raise HTTPException(503, f"Couldn't save to the project folder: {e}. Check the shared drive.")
        if not info:
            return {"undone": False}
        name = None
        if len(info["file_ids"]) == 1:
            with p.session_scope() as s2:
                r = s2.get(FileRecord, info["file_ids"][0])
                name = r.name if r else None
        return {"undone": True, "decision": info["decision"], "file_ids": info["file_ids"], "name": name}

    # ---------- file content ----------
    @app.get("/file/{fid}/thumb")
    def thumb(fid: int, user: User = Depends(current_user), s: Session = Depends(get_session)):
        r = s.get(FileRecord, fid) or _404()
        if not r.thumb:
            _404()
        return FileResponse(proj().settings.derivatives_dir / r.thumb, media_type="image/jpeg",
                            headers={"Cache-Control": "private, max-age=86400"})

    @app.get("/file/{fid}/preview")
    def preview(fid: int, user: User = Depends(current_user), s: Session = Depends(get_session)):
        r = s.get(FileRecord, fid) or _404()
        if not r.preview:
            _404()
        return FileResponse(proj().settings.derivatives_dir / r.preview, media_type="application/pdf",
                            headers={"Content-Disposition": "inline", "X-Content-Type-Options": "nosniff"})

    @app.get("/file/{fid}/original")
    def original(fid: int, download: int = 0, user: User = Depends(current_user),
                 s: Session = Depends(get_session)):
        r = s.get(FileRecord, fid) or _404()
        root = proj().source_dir()
        if root is None:
            _404()
        root = root.resolve()
        path = (root / r.rel_path).resolve()
        if not path.is_relative_to(root) or not path.is_file():
            _404()
        inline = not download and any(r.mime.startswith(t) for t in SAFE_INLINE)
        if inline:
            media = r.mime
        elif not download and r.kind == "text":
            media = "text/plain; charset=utf-8"
            inline = True
        else:
            media = "application/octet-stream"
        return FileResponse(path, media_type=media, filename=r.name,
                            content_disposition_type="inline" if inline else "attachment",
                            headers={"X-Content-Type-Options": "nosniff",
                                     "Content-Security-Policy": "sandbox; default-src 'none'; "
                                     "img-src 'self'; media-src 'self'; object-src 'self'"})

    # ---------- people (project admin) ----------
    def users_page_ctx(s: Session):
        counts = dict(s.execute(select(Decision.user_id, func.count()).where(Decision.undone.is_(False))
                                .group_by(Decision.user_id)).all())
        return dict(users=proj().users(), counts=counts, roles=ROLES)

    @app.get("/admin/users")
    def users_page(request: Request, user: User = Depends(admin_only), s: Session = Depends(get_session)):
        return page(request, "users.html", user, error=None, **users_page_ctx(s))

    @app.post("/admin/users")
    def users_create(request: Request, username: str = Form(...), display_name: str = Form(""),
                     pin: str = Form(...), role: str = Form("reviewer"),
                     user: User = Depends(admin_only), s: Session = Depends(get_session)):
        try:
            proj().add_user(user.id, username.strip(), pin, display_name.strip(), role)
        except ProjectError as e:
            return page(request, "users.html", user, error=str(e), **users_page_ctx(s))
        return RedirectResponse("/admin/users", status_code=303)

    @app.post("/admin/users/{uid}")
    def users_update(request: Request, uid: int, action: str = Form(...), pin: str = Form(""),
                     role: str = Form(""), user: User = Depends(admin_only), s: Session = Depends(get_session)):
        p = proj()
        try:
            target = p.user(uid) or _404()
            if action == "pin":
                p.update_user(user.id, uid, pin=pin)
            elif action == "toggle":
                p.update_user(user.id, uid, active=not target["active"])
            elif action == "role":
                p.update_user(user.id, uid, role=role)
        except ProjectError as e:
            return page(request, "users.html", user, error=str(e), **users_page_ctx(s))
        return RedirectResponse("/admin/users", status_code=303)

    return app


def _404():
    raise HTTPException(status_code=404)


def _file_json(r: FileRecord, decision: str | None) -> dict:
    return {"id": r.id, "name": r.name, "path": r.rel_path, "folder": r.folder, "size": r.size,
            "size_h": human_size(r.size), "kind": r.kind, "mime": r.mime, "format": r.format_name,
            "flags": r.flag_list, "thumb": bool(r.thumb), "decision": decision,
            "duplicate_of": r.duplicate_of_id, "has_text": bool(r.text)}
