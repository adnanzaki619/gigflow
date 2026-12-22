"""The FastAPI app of `gigflow serve`.

Every page is plain HTML (no external script, font or CDN). Actions are POST forms that redirect back to the
card, so a page reload never repeats an action. Approving calls `review.run_approve` (or the function given
to `create_app`), the same code as `gigflow approve`. Nothing here opens a browser, fills a form or submits.

The Leads tab lists what `gigflow discover` found; "Prepare this one" runs intake and the package in a background
thread (prepare.py), one run at a time, after a page that says it makes model calls.

The queue page opens with a short written briefing (briefing.py). Its audio is optional: showing a page never calls the
speech service, "Create audio" does, once, with the text that was on the page (speech.py).
"""

from __future__ import annotations

import hashlib
import json
import logging
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlsplit

from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.trustedhost import TrustedHostMiddleware

from .. import briefing, db, fill, records, review, speech
from ..build import Runner
from ..fit import FitError
from . import auth, data, icons, leads, prepare, view

log = logging.getLogger("gigflow.web")
HERE = Path(__file__).resolve().parent
NO_STORE = {"Cache-Control": "no-store"}
SECURITY_HEADERS = {
    "Content-Security-Policy": "default-src 'self'; img-src 'self' data:; style-src 'self'; script-src 'self'; "
                              "form-action 'self'; frame-ancestors 'none'; base-uri 'none'",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    # same-origin: no address goes to another site (the links to postings), and the dashboard's own forms keep their
    # Origin header (with no-referrer, browsers send "Origin: null" on a form post and the check above refused it).
    "Referrer-Policy": "same-origin",
}

Approver = Callable[..., Any]


@dataclass
class Dashboard:
    """What the app works on."""
    root: Path                       # the job-search workspace (PowerShell tools, applications\jobs\)
    db_path: Path
    token: str | None = None         # None: no token needed (loopback only)
    jobs_dir: Path | None = None
    approver: Approver = review.run_approve
    runner: Runner | None = None     # for the approve code: the PowerShell caller (tests give a fake)
    data_dir: Path | None = None     # the private data folder (Review 2 files); default: the folder of the database
    preparer: prepare.Preparer | None = None  # the background prepare of a lead; None: the button says how by hand
    flashes: dict[str, dict[str, Any]] = field(default_factory=dict)
    lock: threading.Lock = field(default_factory=threading.Lock)
    prep: prepare.PrepRun | None = None      # the last background prepare (one at a time)
    prep_lock: threading.Lock = field(default_factory=threading.Lock)
    speech: speech.Settings = field(default_factory=speech.Settings)  # the audio of the briefing; default: off
    speech_lock: threading.Lock = field(default_factory=threading.Lock)  # held while audio is made: one at a time
    speech_note: dict[str, str] | None = None  # why the last "Create audio" made none, for its text

    def __post_init__(self) -> None:
        self.root = Path(self.root)
        self.jobs_dir = Path(self.jobs_dir) if self.jobs_dir else self.root / "applications" / "jobs"
        self.data_dir = Path(self.data_dir) if self.data_dir else Path(self.db_path).parent

    def conn(self):
        return db.connect(self.db_path)


def create_app(dash: Dashboard, *, allowed_hosts: list[str] | None = None) -> FastAPI:
    app = FastAPI(title="gigflow", docs_url=None, redoc_url=None, openapi_url=None)
    templates = Jinja2Templates(directory=str(HERE / "templates"))
    templates.env.filters.update(source_pills=view.source_pills, source_label=view.source_label,
                                 flag_text=view.flag_text)
    templates.env.tests["match_profile"] = lambda value: str(value).startswith("profile:")
    templates.env.globals.update(build_summary=view.build_summary, rejected_text=view.rejected_text,
                                 stage_label=view.stage_label, keyword_summary=view.keyword_summary,
                                 fit_tones=view.FIT_TONES, short_date=view.short_date,
                                 outcome_labels=view.OUTCOME_LABELS, outcome_line=view.outcome_line,
                                 history_line=view.history_line, history_date=view.history_date)
    app.mount("/static", StaticFiles(directory=str(HERE / "static")), name="static")

    # --- guards: token, same-origin posts, headers, errors without data in the log ---------------

    @app.middleware("http")
    async def guard(request: Request, call_next):
        path = request.url.path
        if request.method == "POST":
            origin, site = request.headers.get("origin"), request.headers.get("sec-fetch-site", "")
            # A browser may send "Origin: null" for its own form (an older page with no-referrer, a privacy mode):
            # then only its Sec-Fetch-Site "same-origin" lets the post through.
            same = origin == "null" and site == "same-origin"
            if site == "cross-site" or (origin and not same and urlsplit(origin).netloc != request.headers.get("host", "")):
                return _plain(403, "Not allowed from another site.")
        if dash.token and not path.startswith(("/static/", "/icon/", "/login")) and path != "/apple-touch-icon.png":
            given = request.query_params.get("token")
            if given is not None:
                if not auth.token_matches(given, dash.token):
                    return _plain(401, "Access token not accepted.")
                if path == "/manifest.webmanifest":
                    return await _with_headers(call_next, request)
                response = RedirectResponse(path, status_code=303)  # the token leaves the address bar
                _set_cookie(response, request)
                return response
            if not auth.token_matches(request.cookies.get(auth.COOKIE), dash.token):
                if request.method == "GET" and "text/html" in request.headers.get("accept", ""):
                    return RedirectResponse("/login", status_code=303)
                return _plain(401, "Access token needed.")
        return await _with_headers(call_next, request)

    async def _with_headers(call_next, request: Request):
        try:
            response = await call_next(request)
        except Exception as e:  # noqa: BLE001 - logged by class only: a traceback could name a job
            log.error("request failed: %s", type(e).__name__)
            response = error_page(request, 500)
        for name, value in SECURITY_HEADERS.items():
            response.headers.setdefault(name, value)
        return response

    if allowed_hosts:  # added last: the outermost layer, so a foreign Host header is refused before anything else
        app.add_middleware(TrustedHostMiddleware, allowed_hosts=allowed_hosts)

    def _plain(status: int, text: str) -> Response:
        return Response(text, status_code=status, media_type="text/plain", headers={**SECURITY_HEADERS, **NO_STORE})

    def _set_cookie(response: Response, request: Request) -> None:
        response.set_cookie(auth.COOKIE, dash.token or "", max_age=365 * 24 * 3600, httponly=True, samesite="lax",
                            secure=request.url.scheme == "https", path="/")

    def page(request: Request, name: str, context: dict[str, Any], status: int = 200) -> Response:
        ctx = {"token_in_manifest": dash.token if dash.token else "", **context}
        response = templates.TemplateResponse(request, name, ctx, status_code=status)
        response.headers.update(NO_STORE)
        return response

    ERRORS = {
        404: ("Not found", "There is no page at this address."),
        500: ("Something went wrong", "The page could not be shown. The details stay out of the log on purpose; "
                                      "look at the console where `gigflow serve` runs, or try again."),
    }

    def error_page(request: Request, status: int, text: str = "") -> Response:
        """An HTML page with the way back to the queue (a plain text answer if even that fails)."""
        title, default = ERRORS.get(status, ("Not possible", "This request cannot be done."))
        try:
            return page(request, "error.html", {"status": status, "heading": title, "text": text or default}, status)
        except Exception:  # noqa: BLE001 - the last way out must not fail
            return _plain(status, f"{title}. {text or default}")

    @app.exception_handler(StarletteHTTPException)
    async def http_error(request: Request, exc: StarletteHTTPException):
        if exc.status_code in (401, 403):
            return _plain(exc.status_code, str(exc.detail))
        own = exc.status_code == 404 and isinstance(exc.detail, str) and exc.detail != "Not Found"
        return error_page(request, exc.status_code, exc.detail if own else "")

    def flash(app_id: str, kind: str, text: str, lines: list[str] | None = None, undo: str = "") -> None:
        dash.flashes[app_id] = {"kind": kind, "text": text, "lines": lines or [], "undo": undo}

    def leads_count() -> int:
        conn = dash.conn()
        try:
            return leads.counts(conn)["total"]
        finally:
            conn.close()

    def redirect(app_id: str) -> RedirectResponse:
        return RedirectResponse(f"/job/{app_id}", status_code=303)

    def need_job(app_id: str, *, tracking: bool = False) -> None:
        # Imported applications can have a tracker row but no files. Only the card and
        # tracking actions accept these. All file and approval routes still require a folder.
        if tracking and data.valid_id(app_id) and not (dash.jobs_dir / app_id).exists():
            conn = dash.conn()
            try:
                row = conn.execute("SELECT stage FROM applications WHERE id = ?", (app_id,)).fetchone()
                if row and row["stage"] in (records.APPLIED, *records.OUTCOMES):
                    return
            finally:
                conn.close()
        if not data.valid_id(app_id) or not (dash.jobs_dir / app_id).is_dir():
            raise HTTPException(404, "This job is not in your queue. The link may be old, or the job folder was removed.")

    # --- app files ------------------------------------------------------------------------------

    @app.get("/manifest.webmanifest")
    def manifest(request: Request):
        start = "/" + (f"?token={dash.token}" if dash.token else "")  # the home-screen app has its own cookies
        body = {
            "name": "GigFlow", "short_name": "GigFlow", "start_url": start, "scope": "/", "display": "standalone",
            "background_color": "#f4f5f7", "theme_color": "#1d4ed8",
            "icons": [{"src": f"/icon/{s}.png", "sizes": f"{s}x{s}", "type": "image/png"} for s in (192, 512)],
        }
        return JSONResponse(body, media_type="application/manifest+json", headers=NO_STORE)

    @app.get("/icon/{size}.png")
    def icon(size: int):
        if size not in icons.SIZES:
            raise HTTPException(404)
        return Response(icons.render(size), media_type="image/png", headers={"Cache-Control": "public, max-age=86400"})

    @app.get("/apple-touch-icon.png")
    def apple_icon():
        return icon(180)

    @app.get("/login", response_class=HTMLResponse)
    def login_form(request: Request):
        if not dash.token:
            return RedirectResponse("/", status_code=303)
        return page(request, "login.html", {"error": False})

    @app.post("/login")
    def login(request: Request, token: str = Form("")):
        if not auth.token_matches(token.strip(), dash.token):
            return page(request, "login.html", {"error": True}, status=401)
        response = RedirectResponse("/", status_code=303)
        _set_cookie(response, request)
        return response

    # --- pages -------------------------------------------------------------------------------------

    @app.get("/", response_class=HTMLResponse)
    def home(request: Request, show: str = ""):
        conn = dash.conn()
        try:
            jobs = data.list_jobs(conn, dash.jobs_dir, dash.data_dir)
            facts = briefing.from_jobs(jobs, leads.new_matches(conn))
        finally:
            conn.close()
        groups = data.queue_groups(jobs)
        show = show if show in {g["key"] for g in groups} else ""
        panel = briefing_panel(facts) if not show and (jobs or facts.high or facts.medium) else None
        return page(request, "home.html", {
            "groups": [g for g in groups if g["key"] == show] if show else groups, "all_groups": groups,
            "show": show, "total": len(jobs),
            "needs_count": sum(1 for j in jobs if j["group"] == "needs"),
            "archived": sum(1 for j in jobs if j["group"] == "archived"),
            "tab": "queue", "leads_total": leads_count(), "briefing": panel,
        })

    # --- the briefing ----------------------------------------------------------------------------------

    def briefing_panel(facts: briefing.Facts) -> dict[str, Any]:
        """The briefing as the page shows it. `state`: off (no key or voice), working, play (the audio of this text is
        there) or ready (it can be made). Reads files only."""
        panel: dict[str, Any] = {"lines": briefing.written(facts), "state": "off", "note": None,
                                 "problem": dash.speech.problem}
        if not dash.speech.ready:
            return panel
        text = briefing.spoken(facts, companies=dash.speech.companies)
        name = speech.audio_name(dash.speech, text)
        working = dash.speech_lock.locked()  # before the look at the files: audio made in between is found
        made = speech.find(dash.data_dir, name) is not None
        panel.update(text=text, name=name, companies=dash.speech.companies,
                     state="play" if made else "working" if working else "ready")
        if dash.speech_note and dash.speech_note["name"] == name and panel["state"] != "working":
            panel["note"] = dash.speech_note
        return panel

    @app.post("/briefing/audio")
    def create_audio(version: str = Form("")):
        """Make the audio of the text that was on the page. A second click or tab does not start a second request."""
        back = RedirectResponse("/#briefing", status_code=303)
        if not dash.speech.ready or not dash.speech_lock.acquire(blocking=False):
            return back  # the page says what is missing, or that the audio is being made
        try:
            conn = dash.conn()
            try:
                facts = briefing.collect(conn, dash.jobs_dir, dash.data_dir)
            finally:
                conn.close()
            text = briefing.spoken(facts, companies=dash.speech.companies)
            name = speech.audio_name(dash.speech, text)
            if version != name:  # only a text he has seen is sent
                dash.speech_note = {"name": name, "kind": "warn", "heading": "Nothing was sent",
                                    "text": "The briefing changed since the page loaded. Check the new text, then "
                                            "create the audio."}
                return back
            dash.speech_note = None
            try:
                speech.create(dash.speech, text, dash.data_dir)
            except speech.SpeechError as e:
                dash.speech_note = {"name": name, "kind": "error", "heading": "No audio", "text": str(e)}
            return back
        finally:
            dash.speech_lock.release()

    @app.get("/briefing/audio/{name}.mp3")
    def briefing_audio(name: str):
        path = speech.find(dash.data_dir, name)
        if path is None:
            raise HTTPException(404, "This audio is not there any more. Create it again on the queue page.")
        return FileResponse(path, media_type="audio/mpeg", headers={"Cache-Control": "private, no-cache"})

    # --- leads ---------------------------------------------------------------------------------------

    def leads_back(fit: str = "", kind: str = "", sort: str = "") -> RedirectResponse:
        query = "&".join(f"{k}={v}" for k, v in (("fit", fit), ("kind", kind), ("sort", sort)) if v)
        return RedirectResponse("/leads" + (f"?{query}" if query else ""), status_code=303)

    @app.get("/leads", response_class=HTMLResponse)
    def leads_page(request: Request, fit: str = "", kind: str = "", sort: str = "fit"):
        fit = fit if fit in leads.FITS else ""
        sort = sort if sort in leads.SORTS else "fit"
        conn = dash.conn()
        try:
            count = leads.counts(conn)
            kind = kind if kind in {k for k, _, _ in count["kinds"]} else ""
            rows = leads.list_leads(conn, fit=fit, kind=kind, sort=sort)
        finally:
            conn.close()
        prep = dash.prep
        show_prep = prep is not None and (prep.state == prepare.RUNNING or not prep.seen)
        if prep is not None and prep.state != prepare.RUNNING:
            prep.seen = True
        return page(request, "leads.html", {
            "leads": rows, "count": count, "fit": fit, "kind": kind, "sort": sort, "tab": "leads",
            "leads_total": count["total"], "fits": leads.FITS, "fit_labels": leads.FIT_LABELS, "sorts": leads.SORTS,
            "flash": dash.flashes.pop("leads", None), "prep": prep if show_prep else None,
            "can_prepare": dash.preparer is not None,
        })

    def need_lead(conn, lead_id: int) -> dict[str, Any]:
        try:
            return leads.get(conn, lead_id)
        except leads.LeadError as e:
            raise HTTPException(404, str(e)) from None

    @app.get("/leads/{lead_id}/prepare", response_class=HTMLResponse)
    def prepare_confirm(request: Request, lead_id: int):
        conn = dash.conn()
        try:
            lead = need_lead(conn, lead_id)
        finally:
            conn.close()
        busy_run = dash.prep if dash.prep is not None and dash.prep.state == prepare.RUNNING else None
        return page(request, "prepare.html", {"lead": lead, "busy_run": busy_run, "tab": "leads",
                                              "leads_total": leads_count(), "can_prepare": dash.preparer is not None})

    @app.post("/leads/{lead_id}/prepare")
    def prepare_start(lead_id: int):
        if dash.preparer is None:
            raise HTTPException(404, "Preparing from the dashboard is not set up here: run gigflow prepare --url <link>.")
        with dash.prep_lock:
            if dash.prep is not None and dash.prep.state == prepare.RUNNING:
                dash.flashes["leads"] = {"kind": "error", "text": f"Not started: {dash.prep.company} is still being "
                                         "prepared. One at a time: wait until it is ready.", "lines": []}
                return leads_back()
            conn = dash.conn()
            try:
                lead = need_lead(conn, lead_id)
            finally:
                conn.close()
            if not lead["open"] or not lead["link"]:
                dash.flashes["leads"] = {"kind": "error", "lines": [], "text": "Not started: this lead is not open any "
                                         "more, or it has no web link." if lead["link"] else
                                         "Not started: this lead has no web link to read the posting from."}
                return leads_back()
            prepare.start(dash, lead)
        return RedirectResponse("/leads/prepare", status_code=303)

    @app.get("/leads/prepare", response_class=HTMLResponse)
    def prepare_progress(request: Request):
        prep = dash.prep
        if prep is not None and prep.state != prepare.RUNNING:
            prep.seen = True
        return page(request, "progress.html", {"prep": prep, "tab": "leads", "leads_total": leads_count()})

    @app.post("/leads/{lead_id}/dismiss")
    def dismiss_lead(lead_id: int, fit: str = Form(""), kind: str = Form(""), sort: str = Form("")):
        conn = dash.conn()
        try:
            try:
                lead = leads.dismiss(conn, lead_id)
            except leads.LeadError as e:
                dash.flashes["leads"] = {"kind": "error", "text": f"Not changed: {e}", "lines": []}
            else:
                dash.flashes["leads"] = {"kind": "ok", "text": f"Not interested: {lead['company']}, {lead['title']}.",
                                         "lines": ["It leaves the list, and the next discover run keeps it out."],
                                         "undo": lead_id}
        finally:
            conn.close()
        return leads_back(fit, kind, sort)

    @app.post("/leads/{lead_id}/undismiss")
    def undismiss_lead(lead_id: int, fit: str = Form(""), kind: str = Form(""), sort: str = Form("")):
        conn = dash.conn()
        try:
            try:
                lead = leads.undismiss(conn, lead_id)
            except leads.LeadError as e:
                dash.flashes["leads"] = {"kind": "error", "text": f"Not changed: {e}", "lines": []}
            else:
                dash.flashes["leads"] = {"kind": "ok", "text": f"Back in the list: {lead['company']}, {lead['title']}.",
                                         "lines": []}
        finally:
            conn.close()
        return leads_back(fit, kind, sort)

    @app.get("/job/{app_id}", response_class=HTMLResponse)
    def card(request: Request, app_id: str):
        need_job(app_id, tracking=True)
        folder = dash.jobs_dir / app_id
        # Snapshot before loading the card. A concurrent edit must not silently
        # give this page the version of a newer package than the one it showed.
        version = review.approval_version(folder, _load_json(folder / "proposal.json")) if folder.is_dir() else ""
        conn = dash.conn()
        try:
            try:
                card_data = data.load_card(conn, dash.jobs_dir, app_id, data_dir=dash.data_dir)
                card_data["approval_version"] = version
                if card_data["live_stage"] == review.BUILT_STAGE:
                    card_data["pdf_version"] = pdf_version(app_id)
            except data.DataError as e:
                raise HTTPException(404, f"This job cannot be shown: {str(e)[:1].lower()}{str(e)[1:]}") from None
        finally:
            conn.close()
        return page(request, "card.html", {"c": card_data, "app_id": app_id, "flash": dash.flashes.pop(app_id, None)})

    def pdf_version(app_id: str) -> str:
        """Fingerprint exactly the two files served by the final-page links."""
        digests = []
        for kind in ("final-page", "final-pdf"):
            found = data.job_file(dash.jobs_dir, app_id, kind)
            if not found:
                return ""
            try:
                with found[0].open("rb") as f:
                    digests.append(hashlib.file_digest(f, "sha256").hexdigest())
            except OSError:
                return ""
        return "".join(digests)

    @app.get("/job/{app_id}/f/{kind}")
    def job_file(app_id: str, kind: str):
        need_job(app_id)
        found = data.job_file(dash.jobs_dir, app_id, kind)
        if not found:
            raise HTTPException(404, "That file is not in the job folder (yet).")
        path, media = found
        return FileResponse(path, media_type=media, headers={"Cache-Control": "private, no-cache"})

    @app.get("/job/{app_id}/r2/{n}.png")
    def review2_shot(app_id: str, n: int):
        need_job(app_id)
        path = fill.review_dir(dash.data_dir, app_id) / f"page-{n}.png"
        if n < 1 or not path.is_file():
            raise HTTPException(404, "That screenshot of the filled form is not there.")
        return FileResponse(path, media_type="image/png", headers={"Cache-Control": "private, no-cache"})

    # --- actions -------------------------------------------------------------------------------------

    def busy(app_id: str) -> RedirectResponse:
        flash(app_id, "error", "Another action is still running. Wait a moment and look again.")
        return redirect(app_id)

    @app.post("/job/{app_id}/approve")
    def approve(app_id: str, change: list[int] = Form(default=[]), offered: int = Form(-1), version: str = Form("")):
        """Approve exactly the ticked changes: every change that is not ticked is skipped, none ticked means none.

        Check the count and the package contents so a tick cannot land on a replacement change."""
        need_job(app_id)
        if not dash.lock.acquire(blocking=False):
            return busy(app_id)
        try:
            conn = dash.conn()
            try:
                package = _load_json(dash.jobs_dir / app_id / "proposal.json")
                numbers = list(range(1, len(package.get("changes", [])) + 1))
                if (offered != len(numbers) or not version
                        or version != review.approval_version(dash.jobs_dir / app_id, package)):
                    flash(app_id, "error", "Not approved: the package was made again since this page loaded "
                                           "or is out of sync. Review the changes and answers again.")
                    return redirect(app_id)
                chosen = sorted(set(change))
                unknown = [n for n in chosen if n not in numbers]
                if unknown:
                    flash(app_id, "error", f"Not approved: there is no change {unknown[0]}.")
                    return redirect(app_id)
                skipped = [n for n in numbers if n not in chosen]
                try:
                    result = dash.approver(conn, dash.root, app_id, changes=chosen or None, skip=skipped,
                                           jobs_dir=dash.jobs_dir, runner=dash.runner, expected_version=version)
                except (review.ReviewError, FitError) as e:
                    flash(app_id, "error", f"Not approved: {e}")
                    return redirect(app_id)
                except Exception as e:  # noqa: BLE001 - by class only, see the guard
                    log.error("approve failed: %s", type(e).__name__)
                    flash(app_id, "error", f"Not approved: the build stopped with {type(e).__name__}.")
                    return redirect(app_id)
                b = result.build
                if not result.ready:
                    flash(app_id, "error", "Not approved: the final PDF does not fit, so the resume text is back as "
                          "before.", [*getattr(b, "problems", []), getattr(b, "explanation", "")])
                else:
                    summary = view.build_summary({"ready": True, "pages": b.pages, "checks_pass": b.checks_pass,
                                                  "checks_fail": b.checks_fail})
                    flash(app_id, "ok", "Approved. The final PDF is built: check the page below, then approve it.", [
                        f"Changes applied: {_numbers(result.approved)}. Skipped: {_numbers(result.skipped)}.",
                        summary["headline"] + ".", *result.messages])
                return redirect(app_id)
            finally:
                conn.close()
        finally:
            dash.lock.release()

    @app.post("/job/{app_id}/pdf-ok")
    def pdf_ok(app_id: str, version: str = Form("")):
        need_job(app_id)
        if not dash.lock.acquire(blocking=False):
            return busy(app_id)
        try:
            conn = dash.conn()
            try:
                try:
                    if not version or version != pdf_version(app_id):
                        raise review.ReviewError("The final page or PDF changed or is missing. Check the current PDF first.")
                    notes = review.run_pdf_ok(conn, dash.root, app_id, jobs_dir=dash.jobs_dir)
                except (review.ReviewError, FitError) as e:
                    flash(app_id, "error", f"Not approved: {e}")
                    return redirect(app_id)
                flash(app_id, "ok", "PDF approved. The form can be filled next.", notes)
                return redirect(app_id)
            finally:
                conn.close()
        finally:
            dash.lock.release()

    @app.post("/job/{app_id}/submitted")
    def submitted(app_id: str):
        need_job(app_id)
        if not dash.lock.acquire(blocking=False):
            return busy(app_id)
        try:
            conn = dash.conn()
            try:
                try:
                    rec = records.run_submitted(conn, dash.jobs_dir, dash.data_dir, app_id)
                except records.RecordError as e:
                    flash(app_id, "error", f"Not recorded: {e}")
                    return redirect(app_id)
                flash(app_id, "ok", f"Recorded as sent. Follow-up on {rec.follow_up}.",
                      [f"Kept in {rec.folder.name}\\: {', '.join(rec.files) or 'nothing'}.", *rec.notes])
                return redirect(app_id)
            finally:
                conn.close()
        finally:
            dash.lock.release()

    @app.post("/job/{app_id}/applied")
    def applied(app_id: str, applied_on: str = Form(""), note: str = Form("")):
        """He applied by clicking Submit himself (with or without the form filler): the date and an optional note."""
        need_job(app_id)
        if not dash.lock.acquire(blocking=False):
            return busy(app_id)
        try:
            conn = dash.conn()
            try:
                try:
                    rec = records.mark_applied(conn, dash.jobs_dir, dash.data_dir, app_id, applied_on=applied_on,
                                               note=note)
                except records.RecordError as e:
                    flash(app_id, "error", f"Not recorded: {e}")
                    return redirect(app_id)
                lines = [f"Kept in {rec.folder.name}\\: {', '.join(rec.files)}."] if rec.files else []
                flash(app_id, "ok", f"Recorded as applied. Follow up on {view.short_date(rec.follow_up)}.",
                      [*lines, *rec.notes])
                return redirect(app_id)
            finally:
                conn.close()
        finally:
            dash.lock.release()

    @app.post("/job/{app_id}/follow-up")
    def follow_up(app_id: str, follow_up: str = Form(""), clear: str = Form("")):
        need_job(app_id, tracking=True)
        if not dash.lock.acquire(blocking=False):
            return busy(app_id)
        try:
            conn = dash.conn()
            try:
                try:
                    notes = records.set_follow_up(conn, dash.jobs_dir, app_id, None if clear else follow_up)
                except records.RecordError as e:
                    flash(app_id, "error", f"Not changed: {e}")
                    return redirect(app_id)
                flash(app_id, "ok", "No follow-up date now." if clear or not follow_up
                      else f"Follow up on {view.short_date(follow_up)}.", notes)
                return redirect(app_id)
            finally:
                conn.close()
        finally:
            dash.lock.release()

    @app.post("/job/{app_id}/outcome")
    def outcome(app_id: str, outcome: str = Form(""), on: str = Form("")):
        need_job(app_id, tracking=True)
        if not dash.lock.acquire(blocking=False):
            return busy(app_id)
        try:
            conn = dash.conn()
            try:
                try:
                    notes = records.set_outcome(conn, dash.jobs_dir, app_id, outcome, on or None)
                except records.RecordError as e:
                    flash(app_id, "error", f"Not changed: {e}")
                    return redirect(app_id)
                text = {"applied": "Back to Applied: no answer yet.",
                        "rejected": "Recorded: rejected. The job moves to Archived.",
                        "withdrawn": "Recorded: withdrawn. The job moves to Archived."}.get(
                    outcome, f"Recorded: {view.OUTCOME_LABELS.get(outcome, outcome).lower()}.")
                flash(app_id, "ok", text, notes)
                return redirect(app_id)
            finally:
                conn.close()
        finally:
            dash.lock.release()

    @app.post("/job/{app_id}/skip")
    def skip(app_id: str):
        need_job(app_id)
        if not dash.lock.acquire(blocking=False):
            return busy(app_id)
        try:
            # Intake can add the row just before the worker learns its id. Once
            # known, only this job must wait for the background writes to finish.
            prep = dash.prep
            if prep and prep.state == prepare.RUNNING and prep.app_id in ("", app_id):
                flash(app_id, "error", "Not skipped: preparation is still running. Try again when it finishes.")
                return redirect(app_id)
            conn = dash.conn()
            try:
                try:
                    notes = data.skip_job(conn, dash.root, dash.jobs_dir, app_id)
                except data.DataError as e:
                    flash(app_id, "error", str(e))
                    return redirect(app_id)
                flash(app_id, "ok", "Skipped. The job is closed and leaves the queue.", notes, undo="restore")
                return redirect(app_id)
            finally:
                conn.close()
        finally:
            dash.lock.release()

    @app.post("/job/{app_id}/restore")
    def restore(app_id: str):
        need_job(app_id)
        if not dash.lock.acquire(blocking=False):
            return busy(app_id)
        try:
            conn = dash.conn()
            try:
                try:
                    stage, notes = data.restore_job(conn, dash.jobs_dir, app_id)
                except data.DataError as e:
                    flash(app_id, "error", f"Not restored: {e}")
                    return redirect(app_id)
                flash(app_id, "ok", f"Restored to the queue: {view.stage_label(stage)}.", notes)
                return redirect(app_id)
            finally:
                conn.close()
        finally:
            dash.lock.release()

    @app.post("/job/{app_id}/back-to-review")
    def back_to_review(app_id: str):
        need_job(app_id)
        if not dash.lock.acquire(blocking=False):
            return busy(app_id)
        try:
            conn = dash.conn()
            try:
                try:
                    notes = review.run_back_to_review(conn, dash.root, app_id, jobs_dir=dash.jobs_dir)
                except (review.ReviewError, FitError) as e:
                    flash(app_id, "error", f"Not sent back: {e}")
                    return redirect(app_id)
                flash(app_id, "ok", "Back to Review changes. Tick the changes you want, then approve again.", notes)
                return redirect(app_id)
            finally:
                conn.close()
        finally:
            dash.lock.release()

    @app.post("/job/{app_id}/answer/{n}")
    def answer(app_id: str, n: int, text: str = Form("")):
        need_job(app_id)
        if not dash.lock.acquire(blocking=False):
            return busy(app_id)
        try:
            conn = dash.conn()
            try:
                try:
                    data.edit_answer(conn, dash.jobs_dir, app_id, n, text)
                except data.DataError as e:
                    flash(app_id, "error", str(e))
                    return redirect(app_id)
                flash(app_id, "ok", f"Answer {n} saved. It is your text now; the flags of the draft stay for you to see.")
                return RedirectResponse(f"/job/{app_id}#answer-{n}", status_code=303)
            finally:
                conn.close()
        finally:
            dash.lock.release()

    return app


def _numbers(values: list[int]) -> str:
    return ", ".join(map(str, values)) or "none"


def _load_json(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}
