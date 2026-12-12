"""Scripted agents and a fake Task 1 server: tests run in seconds, without network or cost."""

from __future__ import annotations

import json
import re
from collections.abc import Callable

import httpx

from scoper.agents import PROMPT_FILES, Team, prompt
from scoper.knowledge import KnowledgeClient
from scoper.llm import LLMResult

KICKOFF = """Sam: Welcome Ana, tell me what you need from the new website please.
Ana: I want people to search by city, that is the main thing for us.
Sam: Anything else that is important to you?
Ana: We need a booking calendar for every studio, like at the hairdresser.
Ana: And maybe one day an app, but no, forget the app.
Sam: Clear, thank you very much for your time today."""

FOLLOWUP = """Sam: Hello again Ana, you said there are some changes to the plan.
Ana: The search should also work by postcode, not only by city.
Ana: And please add gift cards, people can buy them for friends.
Ana: We do not want the booking calendar any more, take it out.
Sam: Good, I will update the document and send it to you."""


def item(title: str, covers: list[str]) -> dict[str, object]:
    return {"title": title, "need": f"Need {title}", "acceptance": ["It works"], "priority": "must",
            "product_questions": [f"How do I set up {title}?"], "covers": covers}


def task(likely: float = 2) -> dict[str, object]:
    return {"title": "Set it up", "low": likely / 2, "likely": likely, "high": likely * 2, "basis": "similar work"}


def req(title: str, turn: int, quote: str, status: str = "requested") -> dict[str, object]:
    return {"title": title, "detail": title, "turn": turn, "quote": quote, "status": status}


def ids_in(text: str, letter: str) -> list[str]:
    return list(dict.fromkeys(re.findall(rf"^({letter}\d+) ", text, re.M)))


def default_replies() -> dict[str, Callable[[str], object]]:
    def reader(p: str) -> object:
        if "gift cards" in p:
            return {"requests": [
                req("Postcode search", 2, "The search should also work by postcode"),
                req("Gift cards", 2, "please add gift cards"),
                req("No booking", 2, "We do not want the booking calendar any more"),
            ], "facts": []}
        return {"requests": [
            req("City search", 2, "I want people to search by city"),
            req("Booking", 4, "We need a booking calendar for every studio"),
            req("App", 4, "forget the app", "dropped"),
        ], "facts": [{"text": "Ana runs studios", "turn": 4}]}

    return {
        "reader": reader,
        "consultant": lambda p: {
            "summary": "Ana wants a studio directory.",
            "items": [item("City search", ["Q1"]), item("Booking calendar", ["Q2"])],
            "questions": [{"question": "How many studios?", "why": "Import size", "covers": []}],
            "assumptions": ["Texts come from the client"],
            "out_of_scope": [{"title": "App", "reason": "Dropped by the client", "covers": ["Q3"]}],
        },
        "change": lambda p: {
            "summary": "More search, gift cards, no booking.",
            "changes": [
                {"kind": "changed", "baseline_item": "R1", "what_changed": "Search also by postcode", "covers": ["Q1"],
                 "item": item("City and postcode search", ["Q1"])},
                {"kind": "new", "baseline_item": None, "what_changed": "Sell gift cards", "covers": ["Q2"], "item": item("Gift cards", ["Q2"])},
                {"kind": "removed", "baseline_item": "R2", "what_changed": "No booking calendar", "covers": ["Q3"], "item": None},
            ],
            "questions": [], "out_of_scope": [],
        },
        "checker": lambda p: {"verdicts": [
            {"item_id": i, "solution": "existing_setting" if "search" in p.split(f"{i} ")[1][:30].lower() else "custom", "explanation": "From the help center."}
            for i in ids_in(p, "R")
        ]},
        "estimator": lambda p: {"estimates": [{"item_id": i, "tasks": [task(3 if "postcode" in p else 2)]} for i in ids_in(p.split("LESSONS")[0], "R")]},
        "reviewer": lambda p: {"issues": []},
        "writer": lambda p: {
            "intro": "You want a better directory.", "next_steps": "Please answer the questions.",
            "items": [{"item_id": i, "client_text": f"You get {i}."} for i in ids_in(p, "R")],
        },
    }


class FakeLLM:
    model = "fake"

    def __init__(self, **replies: Callable[[str], object]) -> None:
        self.replies = {**default_replies(), **replies}
        self.calls: list[tuple[str, str]] = []
        self._agents = {prompt(a): a for a in PROMPT_FILES}

    async def generate(self, system: str, prompt: str) -> LLMResult:
        agent = self._agents[system]
        self.calls.append((agent, prompt))
        reply = self.replies[agent](prompt)
        return LLMResult(reply if isinstance(reply, str) else json.dumps(reply), self.model, 10, 5)

    def count(self, agent: str) -> int:
        return sum(a == agent for a, _ in self.calls)


def kb(status: str = "answered", http_status: int = 200) -> KnowledgeClient:
    def handle(request: httpx.Request) -> httpx.Response:
        assert json.loads(request.content)["create_escalation"] is False
        sources = [] if status == "insufficient_evidence" else [{"article_id": "1", "title": "Search", "url": "https://help.example/1"}]
        return httpx.Response(http_status, json={"status": status, "answer": "Go to Settings.", "missing": None, "sources": sources})

    return KnowledgeClient("http://kb.test", retry_wait=0, transport=httpx.MockTransport(handle))


def team(llm: FakeLLM, knowledge: KnowledgeClient | None = None) -> Team:
    return Team(lambda _: llm, knowledge or kb())
