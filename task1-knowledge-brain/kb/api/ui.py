"""Web pages for people (support staff and experts). Server-rendered HTML forms, no JavaScript.

  /          Ask      - type a question, see the answer, its sources and screenshots
  /experts   Experts  - questions the system could not answer; answer or dismiss them
  /status    Status   - what is indexed, last updates, button to update now
"""

from __future__ import annotations

from datetime import date
from pathlib import Path

from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from pydantic import ValidationError

from ..ingestion.pipeline import last_runs
from ..qa.escalations import list_escalations, resolve_escalation
from ..qa.models import QueryRequest
from .services import Services

EXAMPLES = [
    "How do I block an IP address from my website?",
    "How do I offer a free trial on a membership plan?",
    "Can members repeat an event every week?",
    "Can my website sell gift cards?",  # not in the help center: shows the honest "I don't know"
]

router = APIRouter(include_in_schema=False)
templates = Jinja2Templates(directory=str(Path(__file__).parent / "templates"))


def _svc(request: Request) -> Services:
    return request.app.state.services  # type: ignore[no-any-return]


def _page(request: Request, name: str, ctx: dict[str, object], status: int = 200) -> HTMLResponse:
    waiting = _svc(request).conn.execute("SELECT COUNT(*) FROM escalations WHERE status='open'").fetchone()[0]
    return templates.TemplateResponse(request, name, {"waiting": waiting, "examples": EXAMPLES, **ctx}, status_code=status)


@router.get("/", response_class=HTMLResponse)
async def ask_page(request: Request) -> HTMLResponse:
    return _page(request, "ask.html", {"page": "ask"})


@router.post("/", response_class=HTMLResponse)
async def ask_submit(request: Request, question: str = Form("")) -> HTMLResponse:
    svc = _svc(request)
    ctx: dict[str, object] = {"page": "ask", "question": question}
    try:
        req = QueryRequest(question=question)
    except ValidationError:
        ctx["error"] = "Please type a question (3 to 2,000 characters)."
        return _page(request, "ask.html", ctx, 422)
    if svc.answers is None:
        ctx["error"] = f"Knowledge service unavailable: the answer model is not configured ({svc.llm_error})."
        return _page(request, "ask.html", ctx, 503)
    try:
        ctx["result"] = await svc.answers.answer(req)
    except Exception as exc:
        ctx["error"] = f"Knowledge service unavailable right now ({type(exc).__name__}). No answer was guessed. Please try again."
        if "PerDay" in str(exc):
            ctx["error"] = ("Knowledge service unavailable: today's free AI requests are used up. They come back "
                            "once a day. No answer was guessed.")
        return _page(request, "ask.html", ctx, 503)
    return _page(request, "ask.html", ctx)


@router.get("/experts", response_class=HTMLResponse)
async def experts_page(request: Request, msg: str = "") -> HTMLResponse:
    svc = _svc(request)
    ctx = {
        "page": "experts", "msg": msg, "open": list_escalations(svc.conn, "open"),
        "resolved": list_escalations(svc.conn, "resolved")[:10],
    }
    return _page(request, "experts.html", ctx)


@router.post("/experts/{escalation_id}/resolve")
async def experts_resolve(
    request: Request,
    escalation_id: int,
    answer: str = Form(""),
    scope: str = Form("general"),
    author: str = Form("support-expert"),
    expires_on: str = Form(""),
) -> RedirectResponse:
    svc = _svc(request)
    if len(answer.strip()) < 3 or scope not in ("general", "customer_specific"):
        return RedirectResponse(f"/experts?msg=Answer+for+%23{escalation_id}+was+empty", status_code=303)
    expiry = date.fromisoformat(expires_on) if expires_on else None
    resolve_escalation(svc.conn, escalation_id, answer, scope, author or "support-expert", expires_on=expiry)  # type: ignore[arg-type]
    await svc.refresh_index()
    note = "now+searchable" if scope == "general" else "saved+for+this+customer+only"
    return RedirectResponse(f"/experts?msg=Saved+answer+for+%23{escalation_id}:+{note}", status_code=303)


@router.post("/experts/{escalation_id}/dismiss")
async def experts_dismiss(request: Request, escalation_id: int) -> RedirectResponse:
    svc = _svc(request)
    with svc.conn:
        svc.conn.execute("UPDATE escalations SET status='dismissed' WHERE id=?", (escalation_id,))
    return RedirectResponse(f"/experts?msg=Dismissed+%23{escalation_id}", status_code=303)


@router.get("/status", response_class=HTMLResponse)
async def status_page(request: Request, msg: str = "") -> HTMLResponse:
    svc = _svc(request)
    c = svc.conn
    n = lambda sql: int(c.execute(sql).fetchone()[0])  # noqa: E731
    ctx = {
        "page": "status", "msg": msg, "job": svc.job, "runs": last_runs(c),
        "articles": n("SELECT COUNT(*) FROM articles WHERE active=1"),
        "chunks": n("SELECT COUNT(*) FROM chunks"),
        "described": n("SELECT COUNT(*) FROM images WHERE description IS NOT NULL"),
        "images": n("SELECT COUNT(*) FROM images"),
        "open_escalations": n("SELECT COUNT(*) FROM escalations WHERE status='open'"),
        "pages": list(c.execute("SELECT status, COUNT(*) AS n FROM pages WHERE kind='article' GROUP BY status")),
        "model": getattr(svc.llm, "model", None), "model_error": svc.llm_error,
        "daily_hour": svc.settings.daily_update_hour, "refresh": svc.job.running,
    }
    return _page(request, "status.html", ctx)


@router.post("/status/run")
async def status_run(request: Request) -> RedirectResponse:
    started = _svc(request).start_update()
    msg = "Update+started" if started else "An+update+is+already+running"
    return RedirectResponse(f"/status?msg={msg}", status_code=303)
