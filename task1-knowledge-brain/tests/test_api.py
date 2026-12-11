"""API and page tests: a real FastAPI app with a temporary database, fake model and fake embedder."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from kb.api.app import create_app
from kb.config import Settings
from kb.db import connect
from kb.qa import escalations as esc_mod
from kb.retrieval import index as index_mod
from kb.retrieval import search as search_mod
from tests.test_answer import FakeLLM, reply
from tests.test_retrieval import fake_embed


class BrokenLLM:
    async def generate(self, *args: object, **kwargs: object) -> object:
        raise ConnectionError("provider down")


def make_settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, api_key: str = "") -> Settings:
    monkeypatch.setattr(index_mod, "embed_passages", fake_embed)
    monkeypatch.setattr(search_mod, "embed_query", lambda q: fake_embed([q])[0])
    monkeypatch.setattr(esc_mod, "EVAL_FILE", tmp_path / "escalated.jsonl")
    monkeypatch.setattr("kb.qa.answer.MIN_RELEVANCE", -1.0)
    settings = replace(Settings(), data_dir=tmp_path, api_key=api_key, daily_update_hour="")
    conn = connect(settings.db_path)
    conn.execute(
        "INSERT INTO articles (article_id, url, title, body_text, content_hash, ingested_at, active)"
        " VALUES ('1', 'https://help.example.com/1', 'Refund a payment', ?, 'h', 'now', 1)",
        ("Open Stripe and refund the payment. " * 10,),
    )
    conn.commit()
    index_mod.refresh_index(conn)
    conn.close()
    return settings


def client_for(settings: Settings, llm: object) -> TestClient:
    return TestClient(create_app(settings, llm_factory=lambda: llm, start_scheduler=False))  # type: ignore[arg-type,return-value]


def test_health_is_public_and_reports_counts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with client_for(make_settings(tmp_path, monkeypatch, api_key="secret"), FakeLLM([])) as c:
        r = c.get("/health")
    assert r.status_code == 200
    assert r.json()["articles"] == 1 and r.json()["model_ready"] is True


def test_query_returns_cited_answer_and_request_id(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    llm = FakeLLM([reply("answered", "Use Stripe [S1].", ["S1"])])
    with client_for(make_settings(tmp_path, monkeypatch), llm) as c:
        r = c.post("/query", json={"question": "How do I refund a payment?"}, headers={"X-Request-ID": "abc"})
    body = r.json()
    assert r.status_code == 200 and r.headers["X-Request-ID"] == "abc"
    assert body["status"] == "answered" and body["sources"][0]["url"] == "https://help.example.com/1"


def test_api_key_is_enforced_when_configured(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    llm = FakeLLM([reply("answered", "Use Stripe [S1].", ["S1"])])
    with client_for(make_settings(tmp_path, monkeypatch, api_key="secret"), llm) as c:
        denied = c.post("/query", json={"question": "refund payment?"})
        allowed = c.post("/query", json={"question": "refund payment?"}, headers={"X-API-Key": "secret"})
    assert denied.status_code == 401 and denied.json()["error"]["code"] == "unauthorized"
    assert allowed.status_code == 200


def test_bad_input_gets_clear_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with client_for(make_settings(tmp_path, monkeypatch), FakeLLM([])) as c:
        r = c.post("/query", json={"question": "", "k": 500})
    err = r.json()["error"]
    assert r.status_code == 422 and err["code"] == "invalid_request" and "question" in err["message"]


def test_model_outage_returns_503_not_a_made_up_answer(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with client_for(make_settings(tmp_path, monkeypatch), BrokenLLM()) as c:
        api = c.post("/query", json={"question": "How do I refund a payment?"})
        page = c.post("/", data={"question": "How do I refund a payment?"})
    assert api.status_code == 503 and api.json()["error"]["code"] == "model_unavailable"
    assert page.status_code == 503 and "Knowledge service unavailable" in page.text


def test_missing_model_key_degrades_but_health_still_works(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def no_key() -> object:
        raise RuntimeError("GEMINI_API_KEY is missing from .env")

    app = create_app(make_settings(tmp_path, monkeypatch), llm_factory=no_key, start_scheduler=False)  # type: ignore[arg-type]
    with TestClient(app) as c:
        assert c.get("/health").json()["status"] == "degraded"
        assert c.post("/query", json={"question": "refund?"}).status_code == 503


def test_escalation_flow_over_http(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    llm = FakeLLM([reply("insufficient_evidence", "n/a", []), reply("answered", "Yes, to the card [S1].", ["S1"])])
    with client_for(make_settings(tmp_path, monkeypatch), llm) as c:
        first = c.post("/query", json={"question": "Do refunds go back to the original card?"}).json()
        esc_id = first["escalation_id"]
        assert first["needs_human"] and esc_id
        assert [e["id"] for e in c.get("/escalations").json()] == [esc_id]

        r = c.post(f"/escalations/{esc_id}/resolve",
                   json={"answer": "Yes, refunds go back to the original card.", "scope": "general", "author": "ana"})
        assert r.status_code == 200 and "indexed=1" in r.json()["index"]
        assert c.get("/escalations").json() == []

        second = c.post("/query", json={"question": "Do refunds go back to the original card?"}).json()
        assert second["status"] == "answered"
        assert c.post("/escalations/999/resolve", json={"answer": "abc", "scope": "general", "author": "a"}).status_code == 404


def test_pages_render(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    llm = FakeLLM([reply("answered", "Use Stripe [S1].", ["S1"])])
    with client_for(make_settings(tmp_path, monkeypatch), llm) as c:
        assert "Ask the help center" in c.get("/").text
        answer_page = c.post("/", data={"question": "How do I refund a payment?"}).text
        assert "Answered" in answer_page and "Refund a payment" in answer_page
        assert "Expert queue" in c.get("/experts").text
        assert "searchable sections" in c.get("/status").text
        schema = c.get("/openapi.json").json()
        assert {"/query", "/escalations", "/ingestion/run", "/health"} <= set(schema["paths"])
        assert json.dumps(schema).count("QueryResponse") > 0
