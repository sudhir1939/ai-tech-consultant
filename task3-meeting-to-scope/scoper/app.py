"""Web pages and JSON API.   python -m scoper   ->  http://127.0.0.1:8003

Server-rendered HTML forms, no JavaScript. API docs at /docs.
Only /p/<secret> is meant for clients, and it exists only for approved versions.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import quote, urlparse

from fastapi import FastAPI, HTTPException, Request, Response, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, Field, ValidationError

from . import review
from .agents import Team
from .config import TASK_DIR, Settings, settings
from .knowledge import KnowledgeClient
from .llm import LLM, ReliableLLM, create_llm
from .models import Scope
from .pipeline import Pipeline
from .store import NotAllowed, Store
from .transcript import TranscriptError, parse_transcript

templates = Jinja2Templates(directory=str(Path(__file__).parent / "templates"))
SOLUTION_LABELS = {
    "existing_setting": "Existing setting",
    "setting_plus_custom": "Setting + custom work",
    "custom": "Custom code",
    "service": "Service (people's work)",
    "not_checked": "Not checked",
}

# Made-up meetings that fill the form with one click: file, project, client, meeting name
EXAMPLES = {
    "pets": ("01_pet_directory_kickoff.txt", "Happy Paws directory", "Happy Paws", "First meeting"),
    "pets_followup": ("02_pet_directory_followup.txt", "", "", ""),
    "clinics": ("03_clinic_directory.vtt", "Physio clinic finder", "Physio association", "First meeting"),
}


def example_text(key: str | None) -> str:
    return (TASK_DIR / "samples" / EXAMPLES[key][0]).read_text(encoding="utf8") if key in EXAMPLES else ""


def build_team(cfg: Settings) -> Team:
    models: dict[tuple[str, str], LLM] = {}

    def model_for(agent: str) -> LLM:
        key = cfg.model_for(agent)
        if key not in models:
            models[key] = ReliableLLM(create_llm(*key), cfg.llm_requests_per_minute)
        return models[key]

    knowledge = KnowledgeClient(
        cfg.knowledge_url, cfg.knowledge_api_key, cfg.knowledge_timeout_seconds, cfg.knowledge_concurrency
    )
    return Team(model_for, knowledge, cfg.chunk_words, cfg.chunk_overlap_turns)


class NewProject(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    client: str = Field(min_length=1, max_length=200)


class NewMeeting(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    transcript: str


class Decision(BaseModel):
    approve: bool
    name: str
    reason: str = ""
    read_warnings: bool = False


def create_app(store: Store | None = None, team: Team | None = None, cfg: Settings = settings) -> FastAPI:
    db = store or Store(cfg.db_path)
    pipeline = Pipeline(db, team or build_team(cfg))
    running: set[asyncio.Task[None]] = set()  # keeps a reference, or Python may drop the task

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        db.pause_interrupted()
        yield
        for task in running:
            task.cancel()

    app = FastAPI(title="Meeting to Scope", version="1.0.0", lifespan=lifespan)
    app.state.running = running

    def launch(run_id: int) -> None:
        task = asyncio.create_task(pipeline.run(run_id))
        running.add(task)
        task.add_done_callback(running.discard)

    def page(request: Request, name: str, status: int = 200, **ctx: object) -> HTMLResponse:
        base = {"msg": request.query_params.get("msg", ""), "labels": SOLUTION_LABELS, "price": review.price}
        return templates.TemplateResponse(request, name, {**base, **ctx}, status_code=status)

    def go(url: str, msg: str = "") -> RedirectResponse:
        return RedirectResponse(url + (f"?msg={quote(msg)}" if msg else ""), status_code=303)

    def project_or_404(project_id: int) -> object:
        row = db.one("SELECT * FROM projects WHERE id=?", project_id)
        if row is None:
            raise HTTPException(404, "No such project")
        return row

    def version_or_404(project_id: int, version: int) -> tuple[object, Scope]:
        try:
            return db.version(project_id, version)
        except KeyError:
            raise HTTPException(404, "No such version") from None

    def add_meeting(project_id: int, title: str, transcript: str) -> int:
        parse_transcript(transcript, cfg.max_transcript_chars)  # refuse unusable text before anything is stored
        return db.add_meeting(project_id, title.strip()[:200] or "Meeting", transcript)

    @app.middleware("http")
    async def protect(request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
        """Another website must not be able to press our buttons (approve!) in the user's browser."""
        origin = request.headers.get("origin")
        if request.method == "POST" and origin and urlparse(origin).netloc != request.headers.get("host"):
            return JSONResponse({"detail": "cross-origin request refused"}, status_code=403)
        response = await call_next(request)
        if not request.url.path.startswith(("/docs", "/openapi")):
            response.headers["Content-Security-Policy"] = "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; frame-ancestors 'none'"
        response.headers["Referrer-Policy"] = "same-origin"  # never leaks the secret client link
        return response

    # ---------- Pages ----------
    @app.get("/", response_class=HTMLResponse, include_in_schema=False)
    async def home(request: Request, example: str | None = None) -> HTMLResponse:
        projects = db.rows(
            "SELECT p.*, (SELECT COUNT(*) FROM meetings m WHERE m.project_id=p.id) AS meetings, "
            "(SELECT v.version || ' (' || v.status || ')' FROM versions v WHERE v.project_id=p.id ORDER BY v.version DESC LIMIT 1) AS latest, "
            "(SELECT r.status FROM runs r WHERE r.project_id=p.id ORDER BY r.id DESC LIMIT 1) AS run FROM projects p ORDER BY p.id DESC"
        )
        form = {}
        if text := example_text(example):
            _, name, client, title = EXAMPLES[str(example)]
            form = {"name": name, "client": client, "title": title, "transcript": text}
        return page(request, "home.html", projects=projects, form=form, example=bool(form))

    async def transcript_from(form: dict[str, object]) -> str:
        upload = form.get("file")
        if isinstance(upload, UploadFile) or hasattr(upload, "read"):
            data = await upload.read(cfg.max_transcript_chars * 4 + 1)  # type: ignore[union-attr]
            if data:
                try:
                    return data.decode("utf-8-sig")  # type: ignore[no-any-return]
                except UnicodeDecodeError:
                    raise TranscriptError("The file is not plain text. Export the transcript as .txt, .vtt or .srt.") from None
        return str(form.get("transcript") or "")

    @app.post("/projects", include_in_schema=False)
    async def create_project(request: Request) -> Response:
        form = dict(await request.form())
        try:
            new = NewProject(name=str(form.get("name") or "").strip(), client=str(form.get("client") or "").strip())
            text = await transcript_from(form)
            parse_transcript(text, cfg.max_transcript_chars)
        except (ValidationError, TranscriptError) as exc:
            error = str(exc) if isinstance(exc, TranscriptError) else "Please fill in the project and client name."
            return page(request, "home.html", 422, projects=[], form=form, error=error)
        project_id = db.add_project(new.name, new.client)
        add_meeting(project_id, str(form.get("title") or "First meeting"), text)
        launch(db.start_run(project_id))
        return go(f"/projects/{project_id}")

    @app.get("/projects/{project_id}", response_class=HTMLResponse, include_in_schema=False)
    async def project_page(request: Request, project_id: int, example: str | None = None) -> HTMLResponse:
        project = project_or_404(project_id)
        run = db.one("SELECT * FROM runs WHERE project_id=? ORDER BY id DESC LIMIT 1", project_id)
        return page(
            request, "project.html", project=project, run=run,
            steps=db.rows("SELECT * FROM steps WHERE run_id=? ORDER BY created_at, name", run["id"]) if run else [],
            meetings=db.rows("SELECT id, title, created_at, length(transcript) AS size FROM meetings WHERE project_id=? ORDER BY id", project_id),
            versions=db.rows("SELECT version, status, created_at, decided_by, decided_at, reason, client_token FROM versions WHERE project_id=? ORDER BY version DESC", project_id),
            audit=db.rows("SELECT * FROM audit WHERE project_id=? ORDER BY id DESC LIMIT 30", project_id),
            refresh=bool(run and run["status"] == "running"), example=example_text(example),
        )

    @app.post("/projects/{project_id}/meetings", include_in_schema=False)
    async def meeting_form(request: Request, project_id: int) -> Response:
        project_or_404(project_id)
        form = dict(await request.form())
        try:
            add_meeting(project_id, str(form.get("title") or ""), await transcript_from(form))
            launch(db.start_run(project_id))
        except (TranscriptError, NotAllowed) as exc:
            return go(f"/projects/{project_id}", str(exc))
        return go(f"/projects/{project_id}")

    @app.post("/projects/{project_id}/run", include_in_schema=False)
    async def run_again(project_id: int) -> Response:
        project_or_404(project_id)
        try:
            launch(db.start_run(project_id))
        except NotAllowed as exc:
            return go(f"/projects/{project_id}", str(exc))
        return go(f"/projects/{project_id}")

    @app.post("/projects/{project_id}/runs/{run_id}/resume", include_in_schema=False)
    async def resume(project_id: int, run_id: int) -> Response:
        if not db.one("SELECT 1 FROM runs WHERE id=? AND project_id=?", run_id, project_id):
            raise HTTPException(404, "No such run")
        try:
            db.resume_run(run_id)
        except NotAllowed as exc:
            return go(f"/projects/{project_id}", str(exc))
        launch(run_id)
        return go(f"/projects/{project_id}")

    @app.get("/meetings/{meeting_id}", response_class=HTMLResponse, include_in_schema=False)
    async def meeting_page(request: Request, meeting_id: int) -> HTMLResponse:
        meeting = db.one("SELECT * FROM meetings WHERE id=?", meeting_id)
        if meeting is None:
            raise HTTPException(404, "No such meeting")
        return page(request, "meeting.html", meeting=meeting, turns=parse_transcript(meeting["transcript"]))

    @app.get("/projects/{project_id}/versions/{version}", response_class=HTMLResponse, include_in_schema=False)
    async def version_page(request: Request, project_id: int, version: int) -> HTMLResponse:
        row, scope = version_or_404(project_id, version)
        return page(request, "version.html", project=project_or_404(project_id), v=row, scope=scope, changes=review.group_changes(scope))

    @app.post("/projects/{project_id}/versions/{version}", include_in_schema=False)
    async def version_action(request: Request, project_id: int, version: int) -> Response:
        """One form, three buttons. Approve also saves what is in the fields: you approve what you see."""
        _, scope = version_or_404(project_id, version)
        form = {k: str(v) for k, v in (await request.form()).items()}
        here = f"/projects/{project_id}/versions/{version}"
        action, name = form.get("action"), form.get("name", "").strip()
        try:
            if action == "reject":
                review.reject(db, project_id, version, name, form.get("reject_reason", ""))
                return go(f"/projects/{project_id}", f"Version {version} rejected.")
            review.save_edit(db, project_id, version, form_to_edit(form, scope), name or "reviewer")
            if action == "approve":
                review.approve(db, project_id, version, name, form.get("read_warnings") == "on")
                return go(here, "Approved. The client link below works now.")
        except NotAllowed as exc:
            return go(here, str(exc))
        except (ValidationError, ValueError):
            return go(here, "Not saved: check the numbers (hours above 0, rate empty or above 0, three-letter currency) and that no text is empty.")
        return go(here, "Saved.")

    @app.get("/projects/{project_id}/versions/{version}/proposal", response_class=HTMLResponse, include_in_schema=False)
    async def preview(request: Request, project_id: int, version: int) -> HTMLResponse:
        row, scope = version_or_404(project_id, version)
        return page(request, "proposal.html", project=project_or_404(project_id), v=row, scope=scope, changes=review.group_changes(scope), preview=True)

    @app.get("/p/{token}", response_class=HTMLResponse, include_in_schema=False)
    async def client_page(request: Request, token: str) -> HTMLResponse:
        row = db.one("SELECT * FROM versions WHERE client_token=? AND status='approved'", token)
        if row is None:
            raise HTTPException(404, "Not found")
        scope = Scope.model_validate_json(row["doc"])
        return page(request, "proposal.html", project=project_or_404(row["project_id"]), v=row, scope=scope, changes=review.group_changes(scope), preview=False)

    @app.get("/learning", response_class=HTMLResponse, include_in_schema=False)
    async def learning(request: Request) -> HTMLResponse:
        lessons = db.rows(
            "SELECT l.*, v.status AS version_status FROM lessons l JOIN versions v ON v.project_id=l.project_id AND v.version=l.version ORDER BY l.id DESC"
        )
        return page(request, "learning.html", lessons=lessons, history=review.correction_history(db))

    @app.post("/learning/{lesson_id}", include_in_schema=False)
    async def switch_lesson(request: Request, lesson_id: int) -> Response:
        active = (await request.form()).get("active") == "1"
        db.switch_lesson(lesson_id, active)
        return go("/learning", f"Lesson {lesson_id} is now {'on' if active else 'off'}.")

    # ---------- JSON API ----------
    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok", "model": ":".join(cfg.model_for("reader"))}

    @app.post("/api/projects", status_code=201)
    async def api_project(body: NewProject) -> dict[str, int]:
        return {"project_id": db.add_project(body.name, body.client)}

    @app.post("/api/projects/{project_id}/meetings", status_code=202)
    async def api_meeting(project_id: int, body: NewMeeting) -> dict[str, int]:
        """Add a transcript and start the team. Poll GET /api/runs/{run_id} until it is done."""
        project_or_404(project_id)
        try:
            meeting_id = add_meeting(project_id, body.title, body.transcript)
            run_id = db.start_run(project_id)
        except TranscriptError as exc:
            raise HTTPException(422, str(exc)) from None
        except NotAllowed as exc:
            raise HTTPException(409, str(exc)) from None
        launch(run_id)
        return {"meeting_id": meeting_id, "run_id": run_id}

    @app.get("/api/runs/{run_id}")
    async def api_run(run_id: int) -> dict[str, object]:
        run = db.one("SELECT * FROM runs WHERE id=?", run_id)
        if run is None:
            raise HTTPException(404, "No such run")
        steps = db.rows("SELECT name, model, calls, input_tokens, output_tokens, latency_ms FROM steps WHERE run_id=? ORDER BY created_at, name", run_id)
        return {**dict(run), "steps": [dict(s) for s in steps]}

    @app.get("/api/projects/{project_id}/versions/{version}")
    async def api_version(project_id: int, version: int) -> dict[str, object]:
        row, scope = version_or_404(project_id, version)
        return {
            "version": version, "status": row["status"], "scope": scope.model_dump(), "total_hours": scope.total.model_dump(),  # type: ignore[index]
            "extra_hours": scope.extra.model_dump(), "changes": review.group_changes(scope) if scope.baseline_version else None,
        }

    @app.post("/api/projects/{project_id}/versions/{version}/decision")
    async def api_decision(project_id: int, version: int, body: Decision) -> dict[str, str]:
        version_or_404(project_id, version)
        try:
            if not body.approve:
                review.reject(db, project_id, version, body.name, body.reason)
                return {"status": "rejected"}
            return {"status": "approved", "client_path": f"/p/{review.approve(db, project_id, version, body.name, body.read_warnings)}"}
        except NotAllowed as exc:
            raise HTTPException(409, str(exc)) from None

    return app


def form_to_edit(form: dict[str, str], scope: Scope) -> review.DraftEdit:
    """HTML field names -> typed edit. Removed items have no fields and stay as they are."""
    shown = [i for i in scope.items if f"text:{i.id}" in form]
    return review.DraftEdit(
        intro=form.get("intro", ""),
        next_steps=form.get("next_steps", ""),
        hourly_rate=float(form["rate"]) if form.get("rate", "").strip() else None,
        currency=form.get("currency", "USD").strip().upper(),
        items={
            i.id: review.ItemEdit(
                included=form.get(f"in:{i.id}") == "on", client_text=form[f"text:{i.id}"], reason=form.get(f"why:{i.id}", "")
            )
            for i in shown
        },
        tasks={
            t.id: review.TaskEdit(
                low=float(form[f"low:{t.id}"]), likely=float(form[f"likely:{t.id}"]), high=float(form[f"high:{t.id}"])
            )
            for i in shown for t in i.tasks
        },
    )
