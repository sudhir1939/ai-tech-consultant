from __future__ import annotations

import re
import time
from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient

from scoper.app import create_app
from scoper.store import Store

from .fakes import FOLLOWUP, KICKOFF, FakeLLM, team


@pytest.fixture
def client() -> Iterator[TestClient]:
    with TestClient(create_app(Store(":memory:"), team(FakeLLM()))) as c:
        yield c


def wait_done(client: TestClient, run_id: int) -> dict:  # type: ignore[type-arg]
    for _ in range(200):
        run = client.get(f"/api/runs/{run_id}").json()
        if run["status"] != "running":
            return run
        time.sleep(0.01)
    raise AssertionError("run did not finish")


def create(client: TestClient, name: str = "Studios", transcript: str = KICKOFF) -> None:
    r = client.post("/projects", data={"name": name, "client": "Ana", "transcript": transcript}, follow_redirects=False)
    assert r.status_code == 303
    assert wait_done(client, 1)["status"] == "done"


def fields(html: str) -> dict[str, str]:
    """What a browser would send back for the review form."""
    data = {m[1]: m[2] for m in re.finditer(r'<input type="(?:number|text)"[^>]*? name="([^"]+)"[^>]*? value="([^"]*)"', html)}
    data |= {m[1]: m[2] for m in re.finditer(r'<textarea[^>]* name="([^"]+)"[^>]*>([^<]*)</textarea>', html)}
    return data | {m[1]: "on" for m in re.finditer(r'name="(in:[^"]+)" checked', html)}


def test_whole_flow_in_the_browser(client: TestClient) -> None:
    create(client)
    url = "/projects/1/versions/1"
    html = client.get(url).text
    assert "City search" in html and "Existing setting" in html

    form = fields(html) | {"likely:R1.1": "3", "high:R1.1": "4", "rate": "50", "name": "Lee", "action": "approve"}
    page = client.post(url, data=form).text
    token = re.search(r'href="(/p/[^"]+)"', page)
    assert "Approved by Lee" in page and token
    proposal = client.get(token[1]).text
    assert "USD 250" in proposal  # (3 + 2) hours x 50
    assert "Ana runs studios" in html and "Ana runs studios" not in proposal  # notes stay internal
    assert "Internal preview" not in proposal and "The agent said" not in proposal and "/learning" not in proposal

    client.post("/projects/1/meetings", data={"title": "Follow-up", "transcript": FOLLOWUP})
    assert wait_done(client, 2)["status"] == "done"
    html = client.get("/projects/1/versions/2").text
    assert "outside the agreed scope" in html and "Gift cards" in html and "To be quoted extra" in html
    assert "Set it up" in client.get("/learning").text


def test_nothing_reaches_the_client_before_approval(client: TestClient) -> None:
    create(client)
    assert "/p/" not in client.get("/projects/1").text
    for guess in ("None", "null", "1", ""):
        assert client.get(f"/p/{guess}").status_code == 404
    client.post("/projects/1/versions/1", data={"action": "reject", "name": "Lee", "reject_reason": "Too vague"})
    assert client.get("/api/projects/1/versions/1").json()["status"] == "rejected"
    assert "/p/" not in client.get("/projects/1").text


def test_bad_input(client: TestClient) -> None:
    r = client.post("/projects", data={"name": "X", "client": "Y", "transcript": "hi"})
    assert r.status_code == 422 and "too short" in r.text
    r = client.post("/projects", data={"name": "X", "client": "Y"}, files={"file": ("a.docx", b"PK\x03\x04\xff\xfe\x00")})
    assert r.status_code == 422 and "not plain text" in r.text
    assert client.get("/projects/99").status_code == 404
    create(client)
    form = fields(client.get("/projects/1/versions/1").text) | {"likely:R1.1": "abc", "action": "save"}
    assert "Not saved" in client.post("/projects/1/versions/1", data=form).text


def test_html_in_a_transcript_is_escaped(client: TestClient) -> None:
    create(client, "<script>alert(1)</script>", KICKOFF + "\nAna: <img src=x onerror=alert(1)> is what I typed")
    for url in ("/", "/projects/1", "/meetings/1", "/projects/1/versions/1"):
        html = client.get(url).text
        assert "<script>alert" not in html and "<img src=x" not in html


def test_other_websites_cannot_press_our_buttons(client: TestClient) -> None:
    create(client)
    r = client.post("/projects/1/versions/1", data={"action": "approve", "name": "Eve"}, headers={"origin": "https://evil.example"})
    assert r.status_code == 403
    assert client.get("/api/projects/1/versions/1").json()["status"] == "draft"


def test_json_api(client: TestClient) -> None:
    pid = client.post("/api/projects", json={"name": "S", "client": "Ana"}).json()["project_id"]
    assert client.post(f"/api/projects/{pid}/meetings", json={"title": "K", "transcript": "x"}).status_code == 422
    run_id = client.post(f"/api/projects/{pid}/meetings", json={"title": "K", "transcript": KICKOFF}).json()["run_id"]
    assert wait_done(client, run_id)["version"] == 1
    assert client.post(f"/api/projects/{pid}/versions/1/decision", json={"approve": True, "name": ""}).status_code == 409
    done = client.post(f"/api/projects/{pid}/versions/1/decision", json={"approve": True, "name": "Lee"}).json()
    assert client.get(done["client_path"]).status_code == 200


def test_examples_fill_the_form_but_start_nothing(client: TestClient) -> None:
    html = client.get("/?example=pets").text
    assert "Happy Paws directory" in html and "SYNTHETIC SAMPLE" in html
    assert client.get("/?example=../../.env").status_code == 200  # unknown names are ignored, never opened
    assert client.get("/projects/1").status_code == 404
