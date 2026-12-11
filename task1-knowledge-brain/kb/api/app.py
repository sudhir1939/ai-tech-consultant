"""Knowledge Brain HTTP API. Tasks 2 and 3 use only this, never the Python code directly.

Start:  python -m kb.api            (from task1-knowledge-brain/)
Docs:   http://127.0.0.1:8001/docs  (generated from the typed models below)

Every error has the same shape:
    {"error": {"code": "...", "message": "...", "request_id": "..."}}
Codes: invalid_request (422), unauthorized (401), not_found (404), conflict (409),
       model_unavailable (503), timeout (504).
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from datetime import date
from typing import Literal

from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from ..config import Settings, settings as default_settings
from ..ingestion.pipeline import last_runs
from ..llm import LLM, get_llm
from ..qa.escalations import create_escalation, list_escalations, resolve_escalation
from ..qa.models import QueryRequest, QueryResponse
from .services import Services

API_VERSION = "1.0.0"


# ---- request / response shapes -----------------------------------------------------------
class ErrorBody(BaseModel):
    code: str
    message: str
    request_id: str


class ErrorResponse(BaseModel):
    error: ErrorBody


class HealthResponse(BaseModel):
    status: Literal["ok", "degraded"]
    version: str
    articles: int
    chunks: int
    screenshots_described: int
    screenshots_total: int
    model_ready: bool
    model_error: str | None
    update_running: bool


class EscalationCreate(BaseModel):
    question: str = Field(min_length=3, max_length=2000)
    reason: str = Field(default="raised by client", max_length=500)


class Escalation(BaseModel):
    id: int
    question: str
    reason: str
    status: Literal["open", "resolved", "dismissed"]
    created_at: str
    resolved_at: str | None


class EscalationResolve(BaseModel):
    answer: str = Field(min_length=3, max_length=5000)
    scope: Literal["general", "customer_specific"] = Field(
        description="general = true for every customer (becomes searchable); "
        "customer_specific = only this case (stored, never shown to others)."
    )
    author: str = Field(min_length=1, max_length=100)
    source_urls: list[str] = Field(default_factory=list, max_length=10)
    expires_on: date | None = Field(default=None, description="After this date the answer is not used.")


class ResolveResult(BaseModel):
    expert_answer_id: int
    index: str


class UpdateStart(BaseModel):
    describe_limit: int | None = Field(default=None, ge=0, le=5000,
                                       description="Max screenshots to describe this run.")


class UpdateStatus(BaseModel):
    running: bool
    started_at: str | None
    last_report: dict[str, object] | None
    pages: dict[str, int] = Field(description="Article pages by status: done, pending, failed, gone, removed.")
    recent_runs: list[dict[str, object]]


# ---- app -----------------------------------------------------------------------------------
def create_app(settings: Settings = default_settings, llm_factory: Callable[[], LLM] = get_llm,
               start_scheduler: bool = True) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        services = Services(settings, llm_factory)
        app.state.services = services
        if start_scheduler:
            services.start_scheduler()
        yield
        await services.close()

    app = FastAPI(
        title="Knowledge Brain API",
        version=API_VERSION,
        description="Answers product questions from the Brilliant Directories help center with "
        "citations, and routes unanswered questions to human experts. Used by the Inbox Agent "
        "(Task 2) and Meeting-to-Scope (Task 3).",
        lifespan=lifespan,
        responses={401: {"model": ErrorResponse}, 422: {"model": ErrorResponse}},
    )

    # --- request id + uniform errors ---
    @app.middleware("http")
    async def add_request_id(request: Request, call_next):  # type: ignore[no-untyped-def]
        request.state.request_id = request.headers.get("X-Request-ID") or uuid.uuid4().hex[:12]
        response = await call_next(request)
        response.headers["X-Request-ID"] = request.state.request_id
        return response

    def error(request: Request, status: int, code: str, message: str) -> JSONResponse:
        body = {"error": {"code": code, "message": message, "request_id": request.state.request_id}}
        return JSONResponse(status_code=status, content=body)

    codes = {400: "invalid_request", 401: "unauthorized", 404: "not_found", 409: "conflict",
             503: "model_unavailable", 504: "timeout"}

    @app.exception_handler(HTTPException)
    async def http_error(request: Request, exc: HTTPException) -> JSONResponse:
        return error(request, exc.status_code, codes.get(exc.status_code, "error"), str(exc.detail))

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
        first = exc.errors()[0] if exc.errors() else {}
        where = ".".join(str(p) for p in first.get("loc", []) if p != "body")
        return error(request, 422, "invalid_request", f"{where}: {first.get('msg', 'invalid input')}")

    def require_key(x_api_key: str | None = Header(default=None)) -> None:
        if settings.api_key and x_api_key != settings.api_key:
            raise HTTPException(401, "Missing or wrong X-API-Key header.")

    def services(request: Request) -> Services:
        return request.app.state.services  # type: ignore[no-any-return]

    # --- endpoints ---
    @app.get("/health", response_model=HealthResponse, tags=["system"])
    async def health(svc: Services = Depends(services)) -> HealthResponse:
        """Public. Is the service up, how much is indexed, and can it answer?"""
        c = svc.conn
        n = lambda sql: int(c.execute(sql).fetchone()[0])  # noqa: E731
        return HealthResponse(
            status="ok" if svc.answers else "degraded", version=API_VERSION,
            articles=n("SELECT COUNT(*) FROM articles WHERE active=1"),
            chunks=n("SELECT COUNT(*) FROM chunks"),
            screenshots_described=n("SELECT COUNT(*) FROM images WHERE description IS NOT NULL"),
            screenshots_total=n("SELECT COUNT(*) FROM images"),
            model_ready=svc.answers is not None, model_error=svc.llm_error,
            update_running=svc.job.running,
        )

    @app.post("/query", response_model=QueryResponse, tags=["answers"], dependencies=[Depends(require_key)],
              responses={503: {"model": ErrorResponse}, 504: {"model": ErrorResponse}})
    async def query(body: QueryRequest, svc: Services = Depends(services)) -> QueryResponse:
        """Answer a question from the help center.

        - `status="answered"`: every fact is backed by a cited source in `sources`.
        - `status="partial"`: part answered; `missing` says what is not covered; `needs_human=true`.
        - `status="insufficient_evidence"`: no answer is given; an escalation is opened unless
          `create_escalation=false`. Clients must not invent an answer in this case.
        """
        if svc.answers is None:
            raise HTTPException(503, f"Answer model is not configured: {svc.llm_error}")
        try:
            return await asyncio.wait_for(svc.answers.answer(body), svc.settings.query_timeout_seconds)
        except TimeoutError as exc:
            raise HTTPException(504, "The answer took too long. Try again.") from exc
        except Exception as exc:  # provider outage, quota, network
            raise HTTPException(503, f"Answer model failed: {type(exc).__name__}: {str(exc)[:200]}") from exc

    @app.get("/escalations", response_model=list[Escalation], tags=["experts"], dependencies=[Depends(require_key)])
    async def get_escalations(status: Literal["open", "resolved", "dismissed"] | None = "open",
                              svc: Services = Depends(services)) -> list[Escalation]:
        """Questions waiting for (or answered by) a human expert."""
        return [Escalation.model_validate(r) for r in list_escalations(svc.conn, status)]

    @app.post("/escalations", response_model=Escalation, status_code=201, tags=["experts"],
              dependencies=[Depends(require_key)])
    async def post_escalation(body: EscalationCreate, svc: Services = Depends(services)) -> Escalation:
        """Open an escalation directly (e.g. a client app found the answer insufficient)."""
        esc_id = create_escalation(svc.conn, body.question, body.reason, [])
        row = svc.conn.execute("SELECT * FROM escalations WHERE id=?", (esc_id,)).fetchone()
        return Escalation.model_validate(dict(row))

    @app.post("/escalations/{escalation_id}/resolve", response_model=ResolveResult, tags=["experts"],
              dependencies=[Depends(require_key)], responses={404: {"model": ErrorResponse}})
    async def resolve(escalation_id: int, body: EscalationResolve, svc: Services = Depends(services)) -> ResolveResult:
        """Record an expert answer. `general` answers become searchable right away."""
        try:
            answer_id = resolve_escalation(svc.conn, escalation_id, body.answer, body.scope, body.author,
                                           body.source_urls, body.expires_on)
        except KeyError as exc:
            raise HTTPException(404, f"Escalation {escalation_id} not found") from exc
        return ResolveResult(expert_answer_id=answer_id, index=await svc.refresh_index())

    @app.post("/escalations/{escalation_id}/dismiss", response_model=Escalation, tags=["experts"],
              dependencies=[Depends(require_key)], responses={404: {"model": ErrorResponse}})
    async def dismiss(escalation_id: int, svc: Services = Depends(services)) -> Escalation:
        """Close an escalation without an answer (spam, off-topic)."""
        with svc.conn:
            cur = svc.conn.execute("UPDATE escalations SET status='dismissed' WHERE id=?", (escalation_id,))
        if cur.rowcount == 0:
            raise HTTPException(404, f"Escalation {escalation_id} not found")
        row = svc.conn.execute("SELECT * FROM escalations WHERE id=?", (escalation_id,)).fetchone()
        return Escalation.model_validate(dict(row))

    @app.post("/ingestion/run", status_code=202, response_model=UpdateStatus, tags=["ingestion"],
              dependencies=[Depends(require_key)], responses={409: {"model": ErrorResponse}})
    async def run_ingestion(body: UpdateStart | None = None, svc: Services = Depends(services)) -> UpdateStatus:
        """Start an update now (sitemap -> download changes -> screenshots -> index). Runs in the background."""
        if not svc.start_update(body.describe_limit if body else None):
            raise HTTPException(409, "An update is already running.")
        return _status(svc)

    @app.get("/ingestion/status", response_model=UpdateStatus, tags=["ingestion"], dependencies=[Depends(require_key)])
    async def ingestion_status(svc: Services = Depends(services)) -> UpdateStatus:
        """Progress of the current or last update, and recent runs."""
        return _status(svc)

    def _status(svc: Services) -> UpdateStatus:
        pages = {r[0]: int(r[1]) for r in svc.conn.execute(
            "SELECT status, COUNT(*) FROM pages WHERE kind='article' GROUP BY status")}
        return UpdateStatus(running=svc.job.running, started_at=svc.job.started_at,
                            last_report=svc.job.last_report, pages=pages, recent_runs=last_runs(svc.conn))

    from .ui import router as ui_router  # the web pages for people

    app.include_router(ui_router)
    return app
