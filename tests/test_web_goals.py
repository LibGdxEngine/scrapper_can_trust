"""Offline tests for the goal pages of the web app (M9): start, steps, approvals, leads, limits, isolation.

The app is built with `create_app()` on a temp database and a temp clients
folder. The goal runner gets a private registry and a scripted model through
`create_app(goal_options=...)` (GoalRunner keyword arguments). Goal 1 runs on
a mocked treg (httpx.MockTransport, through the runner's `services`) and a
Tavily stand-in behind the runner's `tool_wrapper`, exactly as
tests/test_goal_find_leads.py does; the toy goal `toy_posts` (tests/goal_toys.py)
has a `Deliver` point. No test reaches the network or a real model.
"""

import re
import sqlite3
import threading
import time
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient

from goal_toys import ANSWERS, ARABIC_ANSWERS, Models, Script, ToyTools, call, make_registry, posts_spec, say
from marketing.core import profile as profile_module
from marketing.core import runner as core_runner
from marketing.core.store import Store
from marketing.core.workspace import Workspace
from marketing.goals.definitions import content_plan, find_leads, market_research_report
from marketing.tools import leads as leads_tool
from marketing.web import app as web_app
from marketing.web import goal_forms
from marketing.web import jobs as web_jobs
from marketing.web.app import create_app
from marketing.web.db import Database
from test_goal_find_leads import WHY_AR, FakeTavily, FakeTreg, full_script
from test_web import FakeAgent, csrf_of, sign_up, wait_for

PASSWORD = "correct horse battery"
POSTS = ("Spring menu", "Cold brew", "Latte art")


@pytest.fixture(autouse=True)
def goal_env(monkeypatch):
    """Priced toy models for every role, treg as the lead source, plain-http cookies for the test client."""
    monkeypatch.setenv("GOAL_MODEL", "anthropic:claude-haiku-5-5")
    monkeypatch.setenv("GOAL_MODEL_FAST", "anthropic:claude-haiku-5-5")
    monkeypatch.setenv("GOAL_MAX_TOKENS", "1000")
    monkeypatch.setenv("LEADS_SOURCE", "treg")
    for name in ("GOAL_MODEL_WRITER", "GOAL_MODEL__FIND_LEADS", "GOAL_MODEL__TOY_POSTS",
                 "MARKETING_GOAL_MAX_BUDGET_USD", "MARKETING_MODEL_PRICES", "TAVILY_EXTRACT_DEPTH",
                 "TREG_MAX_COST_PER_CALL_USD"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(web_app, "SECURE_COOKIES", False)

    def no_default_client() -> Any:
        raise AssertionError("the lead tool built its default treg client instead of the runner's")

    monkeypatch.setattr(leads_tool, "treg_client", no_default_client)


class Web:
    """A web app on a temp database, with the goal registry, scripted models and fake providers it uses."""

    def __init__(self, tmp_path, *, script: Script | None = None, segment_minutes: float = 5.0,
                 use_browser: bool = False) -> None:
        self.tmp = tmp_path
        self.db_path = tmp_path / "web.db"
        self.clients_dir = tmp_path / "clients"
        self.store = Store(self.db_path)
        self.tools = ToyTools()
        self.registry = make_registry(self.tools, find_leads.SPEC, content_plan.SPEC, posts_spec(),
                                      market_research_report.SPEC)
        self.models = Models(default=script or Script())
        self.tavily = FakeTavily()
        self.treg = FakeTreg()
        self.agent_calls: dict[str, list[Any]] = {"calls": [], "built": []}
        self.segment_minutes = segment_minutes
        self.use_browser = use_browser

    def app(self, script: Script | None = None) -> Any:
        """A new app object on the same database and folder (a server restart)."""
        if script is not None:
            self.models = Models(default=script)
        config = SimpleNamespace(NAME="research", MODEL="fake", ARCHIVE_EACH_REQUEST="research",
                                 USE_BROWSER=True)
        module = SimpleNamespace(build_agent=lambda *, root, model, stagehand, checkpointer:
                                 FakeAgent(root, self.agent_calls))
        return create_app(
            db_path=self.db_path, clients_dir=self.clients_dir,
            manager_options={"load": lambda name: (module, config), "model_factory": lambda name: None,
                             "use_browser": self.use_browser},
            goal_options={"registry": self.registry, "model_factory": self.models,
                          "tool_wrapper": self.tavily, "services": {"treg_client": self.treg.client()},
                          "extra_tools": self.tools.defs()},
            goal_segment_minutes=self.segment_minutes)

    def profile(self, user_id: int = 1, answers: dict[str, str] | None = None) -> None:
        profile_module.save_profile(self.store, Workspace(f"user{user_id}", self.clients_dir),
                                    answers or ANSWERS)

    def sql(self, query: str, *args: Any) -> list[Any]:
        db = sqlite3.connect(self.db_path)
        try:
            return db.execute(query, args).fetchall()
        finally:
            db.close()


def status_of(client: TestClient, run_id: int) -> dict[str, Any]:
    response = client.get(f"/goals/runs/{run_id}/status")
    assert response.status_code == 200, response.text
    return response.json()


def settled(client: TestClient, run_id: int, timeout: float = 30) -> dict[str, Any]:
    """Wait until no segment of the run is executing; the run's status then."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        data = status_of(client, run_id)
        if not data["executing"] and data["status"] not in ("queued", "running"):
            return data
        time.sleep(0.05)
    raise AssertionError(f"the run did not settle: {status_of(client, run_id)}")


def start_goal(client: TestClient, key: str, data: dict[str, Any], status: int = 303) -> Any:
    response = client.post(f"/goals/{key}", data={"csrf": csrf_of(client, f"/goals/{key}"), **data},
                           follow_redirects=False)
    assert response.status_code == status, response.text
    return response


def run_id_of(response: Any) -> int:
    return int(response.headers["location"].rsplit("/", 1)[1])


def leads_run(client: TestClient, **inputs: Any) -> int:
    data = {"industry": "coffee shops", "region": "Cairo", "count": "3", **inputs}
    return run_id_of(start_goal(client, "find_leads", data))


def post_script(*titles: str) -> Script:
    """The toy_posts lead agent: one save per post, then a final reply."""
    return Script(*(call("save_toy_post", title=title, channel="instagram", body=f"About {title}.")
                    for title in titles), say("Saved the posts."))


def parked_posts_run(client: TestClient) -> tuple[int, int]:
    """A toy_posts run that wrote three posts and waits for the publish approval: (run id, approval id)."""
    run_id = run_id_of(start_goal(client, "toy_posts", {"count": "3"}))
    data = settled(client, run_id)
    assert data["status"] == "waiting_approval", data
    (approval_id,) = data["pending_approvals"]
    return run_id, approval_id


def answer(client: TestClient, run_id: int, approval_id: int, action: str, items: tuple[str, ...] = (),
           csrf: str | None = None) -> Any:
    data: dict[str, Any] = {"csrf": csrf or csrf_of(client, f"/goals/runs/{run_id}"), "action": action}
    if items:
        data["items"] = list(items)
    return client.post(f"/goals/runs/{run_id}/approvals/{approval_id}", data=data, follow_redirects=False)


def press(client: TestClient, run_id: int, button: str) -> Any:
    return press_with(client, run_id, button, csrf_of(client, f"/goals/runs/{run_id}"))


def outbox_keys(web: Web, run_id: int) -> list[str]:
    rows = web.sql("SELECT i.item_key FROM outbox o JOIN goal_items i ON i.id = o.item_id "
                   "WHERE o.run_id = ? ORDER BY i.item_key", run_id)
    return [row[0] for row in rows]


def goal_run_count(web: Web) -> int:
    return web.sql("SELECT COUNT(*) FROM goal_runs")[0][0]


# ---- login, cards, the form -----------------------------------------------------------------


def test_goal_pages_need_login(tmp_path):
    web = Web(tmp_path)
    with TestClient(web.app()) as client:
        for url in ("/goals", "/goals/find_leads", "/goals/runs/1", "/goals/runs/1/status",
                    "/goals/runs/1/files/output.csv", "/goals/runs/1/outbox/approval-1.json", "/leads",
                    "/leads/delete?key=x"):
            response = client.get(url, follow_redirects=False)
            assert response.status_code == 303 and response.headers["location"] == "/login", url
        for url in ("/goals/find_leads", "/goals/runs/1/resume", "/goals/runs/1/stop",
                    "/goals/runs/1/redeliver", "/goals/runs/1/approvals/1", "/leads/status", "/leads/delete"):
            response = client.post(url, data={"csrf": "x"}, follow_redirects=False)
            assert response.status_code == 303 and response.headers["location"] == "/login", url
    assert goal_run_count(web) == 0


def test_goal_cards_come_from_the_registry(tmp_path):
    web = Web(tmp_path)
    with TestClient(web.app()) as client:
        sign_up(client)
        page = client.get("/goals").text
        for spec in (find_leads.SPEC, content_plan.SPEC):
            assert f'id="goal-{spec.key}"' in page and spec.title in page
            assert f'href="/goals/{spec.key}"' in page
        soon = market_research_report.SPEC
        assert f'id="soon-{soon.key}"' in page and soon.title in page and "coming soon" in page
        assert f'href="/goals/{soon.key}"' not in page  # no start button
        form = client.get(f"/goals/{soon.key}").text
        assert f'action="/goals/{soon.key}"' not in form and "cannot be started yet" in form
        # The ads agent stays terminal-only: the goal pages did not change the agent labels.
        assert web_app.AGENT_LABELS == {"research": "Market research", "content": "Content"}


def test_the_form_is_generated_from_the_input_model(tmp_path):
    web = Web(tmp_path)
    with TestClient(web.app()) as client:
        sign_up(client)
        page = client.get("/goals/find_leads").text
        assert 'name="industry"' in page and "Kind of business" in page and "dental clinics" in page
        count = re.search(r'<input type="number" id="in-count"[^>]*>', page, re.S).group(0)
        assert 'value="10"' in count and 'min="1"' in count and 'max="50"' in count and 'step="1"' in count
        assert re.search(r'<textarea id="in-notes"', page)  # maxLength 1000: a textarea
        plan = client.get("/goals/content_plan").text
        for channel in ("facebook", "instagram", "linkedin", "x", "tiktok"):
            assert f'name="channels" value="{channel}"' in plan  # a multi-choice list
        assert 'id="in-posts_per_week"' in plan and 'value="3"' in plan
        for computed in ("posts_needed", "first_day", "last_day"):
            assert f'name="{computed}"' not in plan  # computed fields are not form fields


def test_form_fields_cover_every_kind():
    from datetime import date
    from typing import Literal

    from pydantic import BaseModel, Field, computed_field

    class Every(BaseModel):
        name: str = Field(title="Name", description="Who.")
        long: str = Field("", max_length=1000)
        when: date
        count: int = Field(3, ge=1, le=9)
        share: float = Field(0.5, gt=0, le=1)
        on: bool = Field(True)
        tone: Literal["warm", "dry"] = "warm"
        channels: list[Literal["a", "b"]] = Field(default_factory=list)
        words: list[str] = Field(default_factory=list)
        run: int | None = None

        @computed_field  # type: ignore[prop-decorator]
        @property
        def double(self) -> int:
            return self.count * 2

    fields = {f.name: f for f in goal_forms.form_fields(Every)}
    assert "double" not in fields
    kinds = {name: f.kind for name, f in fields.items()}
    assert kinds == {"name": "text", "long": "textarea", "when": "date", "count": "integer",
                     "share": "number", "on": "checkbox", "tone": "select", "channels": "multi",
                     "words": "list", "run": "integer"}
    assert (fields["count"].minimum, fields["count"].maximum, fields["count"].default) == (1, 9, 3)
    assert fields["tone"].choices == ("warm", "dry") and fields["channels"].choices == ("a", "b")
    assert fields["name"].required and fields["when"].required and not fields["run"].required

    class Form(dict):
        def getlist(self, key: str) -> list[str]:
            value = self.get(key, [])
            return value if isinstance(value, list) else [value]

    inputs, shown = goal_forms.parse_form(list(fields.values()), Form(
        name=" Acme ", when="2027-03-01", count="4", channels=["a", "b"], words="one, two\nthree", run=""))
    assert inputs == {"name": "Acme", "when": "2027-03-01", "count": "4", "on": False,
                      "channels": ["a", "b"], "words": ["one", "two", "three"]}
    assert Every.model_validate(inputs).count == 4 and shown["run"] == ""


def test_invalid_inputs_and_every_refusal_are_sentences_on_the_form(tmp_path, monkeypatch):
    web = Web(tmp_path)
    with TestClient(web.app()) as client:
        sign_up(client)
        # No business profile yet: the missing fields are named, with a link to the intake.
        response = start_goal(client, "find_leads", {"industry": "coffee shops"}, status=400)
        assert "business profile" in response.text and 'href="/intake"' in response.text
        web.profile()
        response = start_goal(client, "find_leads", {"industry": "coffee shops", "count": "99"}, status=400)
        assert "less than or equal to 50" in response.text and 'value="99"' in response.text
        response = start_goal(client, "find_leads", {"count": "3"}, status=400)
        assert "industry" in response.text and "required" in response.text.lower()
        monkeypatch.setenv("GOAL_MODEL", "openrouter:acme/unpriced-model")
        response = start_goal(client, "find_leads", {"industry": "coffee shops"}, status=400)
        assert "unpriced-model" in response.text
        monkeypatch.setenv("GOAL_MODEL", "anthropic:claude-haiku-5-5")
        monkeypatch.setenv("LEADS_SOURCE", "carrier-pigeon")
        response = start_goal(client, "find_leads", {"industry": "coffee shops"}, status=400)
        assert "carrier-pigeon" in response.text
        assert goal_run_count(web) == 0
        monkeypatch.setenv("LEADS_SOURCE", "treg")
        existing = web.store.create_run("user1", "find_leads", "x", {"industry": "x"}, max_steps=1,
                                        budget_usd=1.0)
        web.store.update_run(existing.id, status="interrupted")
        response = start_goal(client, "find_leads", {"industry": "coffee shops"}, status=409)
        assert f'href="/goals/runs/{existing.id}"' in response.text
        assert "Internal Server Error" not in response.text


def test_a_spec_only_goal_cannot_be_started_by_a_hand_made_post(tmp_path):
    web = Web(tmp_path)
    with TestClient(web.app()) as client:
        sign_up(client)
        web.profile()
        key = market_research_report.SPEC.key
        response = client.post(f"/goals/{key}", data={"csrf": csrf_of(client), "question": "x"})
        assert response.status_code == 400 and "not implemented yet" in response.text
        assert client.post("/goals/no_such_goal", data={"csrf": csrf_of(client)}).status_code == 404
    assert goal_run_count(web) == 0 and web.models.calls() == 0


def test_posts_without_csrf_change_nothing(tmp_path):
    web = Web(tmp_path, script=post_script(*POSTS))
    with TestClient(web.app()) as client:
        sign_up(client)
        web.profile()
        assert client.post("/goals/toy_posts", data={"count": "1", "csrf": "forged"}).status_code == 403
        assert goal_run_count(web) == 0
        run_id, approval_id = parked_posts_run(client)
        assert answer(client, run_id, approval_id, "approve", csrf="forged").status_code == 403
        assert press_with(client, run_id, "stop", "forged").status_code == 403
        assert status_of(client, run_id)["pending_approvals"] == [approval_id]
        assert status_of(client, run_id)["status"] == "waiting_approval"


def press_with(client: TestClient, run_id: int, button: str, csrf: str) -> Any:
    return client.post(f"/goals/runs/{run_id}/{button}", data={"csrf": csrf}, follow_redirects=False)


# ---- Goal 1 end to end ---------------------------------------------------------------------------


def test_find_leads_run_page_shows_steps_output_and_downloads_and_the_leads_page_works(tmp_path):
    web = Web(tmp_path, script=full_script())
    with TestClient(web.app()) as client:
        sign_up(client)
        web.profile()
        run_id = leads_run(client)
        assert settled(client, run_id)["status"] == "done"
        page = client.get(f"/goals/runs/{run_id}").text
        steps = page.split('id="steps"', 1)[1]
        assert "find_businesses" in steps and "save_lead" in steps and "MinItems" in steps
        assert steps.index("find_businesses") < steps.index("save_lead")  # newest last
        output = page.split('id="output"', 1)[1].split("</table>", 1)[0]
        assert "Café Nil" in output and "Nile Beans" in output and 'dir="ltr"' in output
        for name in ("output.csv", "output.json", "output.md"):
            assert f'href="/goals/runs/{run_id}/files/{name}"' in page
        assert 'id="resume-form"' not in page and 'id="stop-form"' not in page  # a done run
        csv_file = client.get(f"/goals/runs/{run_id}/files/output.csv")
        assert csv_file.status_code == 200 and csv_file.content.startswith(b"\xef\xbb\xbf")
        assert client.get(f"/goals/runs/{run_id}/files/output.json").json()["run_id"] == run_id

        leads = client.get("/leads").text
        keys = re.findall(r'name="key" value="([^"]+)"', leads)
        assert len(set(keys)) == 3 and "Café Nil" in leads and "info@cafenil.example" in leads
        csrf = csrf_of(client, "/leads")
        for status in ("contacted", "replied", "do_not_contact"):
            response = client.post("/leads/status", data={"csrf": csrf, "key": keys[0], "status": status},
                                   follow_redirects=False)
            assert response.status_code == 303
            assert web.sql("SELECT status FROM goal_items WHERE item_key = ?", keys[0])[0][0] == status
        bad = client.post("/leads/status", data={"csrf": csrf, "key": keys[0], "status": "approved_dry_run"})
        assert bad.status_code == 400
        confirm = client.get("/leads/delete", params={"key": keys[1]})
        assert confirm.status_code == 200 and "cannot be undone" in confirm.text
        assert web.sql("SELECT status FROM goal_items WHERE item_key = ?", keys[1])[0][0] == "new"
        response = client.post("/leads/delete", data={"csrf": csrf, "key": keys[1]}, follow_redirects=False)
        assert response.status_code == 303
        assert web.sql("SELECT status FROM goal_items WHERE item_key = ?", keys[1])[0][0] == "deleted"
        assert len(set(re.findall(r'name="key" value="([^"]+)"', client.get("/leads").text))) == 2


def test_arabic_profile_output_is_rtl_with_ltr_urls_and_stored_text_equals_the_input(tmp_path):
    web = Web(tmp_path, script=full_script(arabic=True))
    with TestClient(web.app()) as client:
        sign_up(client)
        web.profile(answers=ARABIC_ANSWERS)
        run_id = leads_run(client, region="القاهرة")
        assert settled(client, run_id)["status"] == "done"
        page = client.get(f"/goals/runs/{run_id}").text
        table = re.search(r'<table class="output" id="output"[^>]*>', page).group(0)
        assert 'dir="rtl"' in table and 'lang="ar"' in table
        output = page.split('id="output"', 1)[1].split("</table>", 1)[0]
        assert re.search(r'<bdi dir="ltr">https://[^<]+</bdi>', output)
        assert WHY_AR[0] in output
        leads = client.get("/leads").text
        assert re.search(r'<td class="output" lang="ar" dir="rtl">', leads)
        assert '<bdi dir="ltr">info@cafenil.example</bdi>' in leads
        assert client.get(f"/goals/runs/{run_id}/files/output.csv").content.startswith(b"\xef\xbb\xbf")
    stored = [row[0] for row in web.sql("SELECT json_extract(data_json, '$.why_fit') FROM goal_items "
                                        "WHERE run_id = ? ORDER BY id", run_id)]
    assert stored == list(WHY_AR)
    assert web.sql("SELECT json_extract(inputs_json, '$.region') FROM goal_runs WHERE id = ?",
                   run_id)[0][0] == "القاهرة"
    folder = web.clients_dir / "user1" / "goals"
    files = [path for path in folder.rglob("*") if path.is_file()]
    assert files and all(path.relative_to(web.clients_dir).as_posix().isascii() for path in files)


def test_ltr_wraps_urls_emails_and_numbers_and_escapes_the_rest():
    html = str(goal_forms.ltr('اتصل <b>بنا</b> على info@x.example أو +20 100 000 0000 https://x.example/a?b=1'))
    assert "<b>" not in html and "&lt;b&gt;" in html
    assert '<bdi dir="ltr">info@x.example</bdi>' in html
    assert '<bdi dir="ltr">+20 100 000 0000</bdi>' in html
    assert '<bdi dir="ltr">https://x.example/a?b=1</bdi>' in html
    assert goal_forms.direction("ar") == "rtl" and goal_forms.direction("Arabic") == "rtl"
    assert goal_forms.direction("en") == "ltr" and not goal_forms.is_web_url("javascript:alert(1)")


# ---- approvals, stop, resume, redeliver --------------------------------------------------------


def test_approve_all_then_resume_writes_every_item_to_the_dry_run_outbox(tmp_path):
    web = Web(tmp_path, script=post_script(*POSTS))
    with TestClient(web.app()) as client:
        sign_up(client)
        web.profile()
        run_id, approval_id = parked_posts_run(client)
        page = client.get(f"/goals/runs/{run_id}").text
        card = page.split(f'id="approval-{approval_id}"', 1)[1].split("</form>", 1)[0]
        for title in POSTS:
            assert f"About {title}." in card
        assert 'value="approve"' in card and 'value="approve_selected"' in card and 'value="reject"' in card
        assert 'id="resume-form"' not in page and 'id="stop-form"' in page  # waits for the answer
        assert answer(client, run_id, approval_id, "approve").status_code == 303
        # Answering records the answer only: nothing ran, nothing was written to the outbox.
        assert status_of(client, run_id)["status"] == "waiting_approval" and outbox_keys(web, run_id) == []
        assert 'id="resume-form"' in client.get(f"/goals/runs/{run_id}").text
        calls = web.models.calls()
        assert press(client, run_id, "resume").status_code == 303
        assert settled(client, run_id)["status"] == "done"
        assert web.models.calls() == calls  # delivery makes no model call
        assert outbox_keys(web, run_id) == ["cold-brew", "latte-art", "spring-menu"]
        page = client.get(f"/goals/runs/{run_id}").text
        (name,) = re.findall(rf'href="/goals/runs/{run_id}/outbox/([^"]+)"', page)
        assert name == f"approval-{approval_id}.json"
        assert client.get(f"/goals/runs/{run_id}/outbox/{name}").status_code == 200
        assert 'id="redeliver-form"' not in page  # everything was delivered


def test_approve_selected_items_then_redeliver_asks_again_about_the_rest(tmp_path):
    web = Web(tmp_path, script=post_script(*POSTS))
    with TestClient(web.app()) as client:
        sign_up(client)
        web.profile()
        run_id, approval_id = parked_posts_run(client)
        assert answer(client, run_id, approval_id, "approve_selected",
                      ("spring-menu", "latte-art")).status_code == 303
        press(client, run_id, "resume")
        assert settled(client, run_id)["status"] == "done"
        assert outbox_keys(web, run_id) == ["latte-art", "spring-menu"]
        page = client.get(f"/goals/runs/{run_id}").text
        delivery = page.split('id="delivery"', 1)[1].split("</table>", 1)[0]
        assert "the owner did not approve it" in delivery
        assert 'id="redeliver-form"' in page
        assert press(client, run_id, "redeliver").status_code == 303
        data = status_of(client, run_id)
        assert data["status"] == "waiting_approval" and len(data["pending_approvals"]) == 1
        (again,) = data["pending_approvals"]
        card = client.get(f"/goals/runs/{run_id}").text.split(f'id="approval-{again}"', 1)[1]
        card = card.split("</form>", 1)[0]
        assert "About Cold brew." in card and "About Spring menu." not in card


def test_reject_delivers_nothing_and_the_run_ends_by_its_criteria(tmp_path):
    web = Web(tmp_path, script=post_script(*POSTS))
    with TestClient(web.app()) as client:
        sign_up(client)
        web.profile()
        run_id, approval_id = parked_posts_run(client)
        assert answer(client, run_id, approval_id, "reject").status_code == 303
        press(client, run_id, "resume")
        assert settled(client, run_id)["status"] == "done"
        assert outbox_keys(web, run_id) == []
        assert "the batch was refused" in client.get(f"/goals/runs/{run_id}").text


def test_answers_naming_unknown_items_or_another_runs_approval_change_nothing(tmp_path):
    web = Web(tmp_path, script=post_script(*POSTS))
    with TestClient(web.app()) as client:
        sign_up(client)
        web.profile()
        run_id, approval_id = parked_posts_run(client)
        response = answer(client, run_id, approval_id, "approve_selected",
                          ("spring-menu", "someone-elses-key"))
        assert response.status_code == 400 and "someone-elses-key" in response.text
        response = answer(client, run_id, approval_id, "approve_selected")
        assert response.status_code == 400 and "at least one item" in response.text
        assert answer(client, run_id, approval_id + 999, "approve").status_code == 404
        assert web.sql("SELECT status, decision_json FROM approvals WHERE id = ?", approval_id) == [
            ("pending", None)]


def test_stop_closes_a_parked_run_and_hides_its_buttons(tmp_path):
    web = Web(tmp_path, script=post_script(*POSTS))
    with TestClient(web.app()) as client:
        sign_up(client)
        web.profile()
        run_id, approval_id = parked_posts_run(client)
        assert press(client, run_id, "stop").status_code == 303
        data = status_of(client, run_id)
        assert data["status"] == "stopped" and data["pending_approvals"] == []
        page = client.get(f"/goals/runs/{run_id}").text
        for button in ("resume-form", "stop-form", "redeliver-form", f"approval-{approval_id}"):
            assert f'id="{button}"' not in page
        assert answer(client, run_id, approval_id, "approve").status_code == 400
        assert press(client, run_id, "resume").status_code == 409
        assert outbox_keys(web, run_id) == []


def test_a_parked_run_is_answered_and_resumed_after_the_app_is_recreated(tmp_path):
    web = Web(tmp_path, script=post_script(*POSTS))
    with TestClient(web.app()) as client:
        sign_up(client)
        web.profile()
        run_id, approval_id = parked_posts_run(client)
        cookies = dict(client.cookies)
    with TestClient(web.app(Script())) as client:  # a restart: new app, new runner, new model
        client.cookies.update(cookies)
        assert status_of(client, run_id)["status"] == "waiting_approval"  # parked runs keep waiting
        assert answer(client, run_id, approval_id, "approve_selected", ("cold-brew",)).status_code == 303
        press(client, run_id, "resume")
        assert settled(client, run_id)["status"] == "done"
    assert outbox_keys(web, run_id) == ["cold-brew"]


def test_on_server_start_running_and_queued_runs_become_interrupted_and_are_not_resumed(tmp_path):
    web = Web(tmp_path, script=post_script(*POSTS))
    ids = []
    for goal, status in (("toy_posts", "running"), ("find_leads", "queued")):
        run = web.store.create_run("user1", goal, "x", {}, max_steps=5, budget_usd=1.0)
        web.store.update_run(run.id, status=status)
        ids.append(run.id)
    app = web.app()
    with TestClient(app) as client:
        assert [web.store.get_run(run_id).status for run_id in ids] == ["interrupted", "interrupted"]
        time.sleep(0.3)
        assert app.state.goal_jobs.tasks == {} and web.models.calls() == 0
        sign_up(client)
        assert 'id="resume-form"' in client.get(f"/goals/runs/{ids[0]}").text


def test_a_segment_has_its_own_timeout_and_a_parked_run_has_none(tmp_path):
    model_called = threading.Event()
    release = threading.Event()

    def slow(messages: Any) -> Any:
        model_called.set()
        release.wait(20)
        return say("too late")

    # Long enough for the agent to be built, far shorter than the held model call.
    web = Web(tmp_path, script=Script(slow), segment_minutes=3 / 60)
    app = web.app()
    with TestClient(app) as client:
        sign_up(client)
        web.profile()
        run_id = run_id_of(start_goal(client, "toy_posts", {"count": "1"}))
        try:
            assert model_called.wait(20)
            data = settled(client, run_id)
        finally:
            release.set()
        assert data["status"] == "interrupted" and "took longer than" in data["error"]
        assert 'id="resume-form"' in client.get(f"/goals/runs/{run_id}").text

    parked = Web(tmp_path / "parked", script=post_script(*POSTS))
    with TestClient(parked.app()) as client:
        sign_up(client)
        parked.profile()
        run_id, approval_id = parked_posts_run(client)
        cookies = dict(client.cookies)
    parked.segment_minutes = 1 / 60  # one second
    app = parked.app()
    with TestClient(app) as client:
        client.cookies.update(cookies)
        assert app.state.goal_jobs.tasks == {}  # a parked run holds no task, so no timeout runs
        time.sleep(1.5)
        data = status_of(client, run_id)
        assert data["status"] == "waiting_approval" and data["pending_approvals"] == [approval_id]


# ---- limits -------------------------------------------------------------------------------------


def start_agent(client: TestClient) -> Any:
    return client.post("/runs", data={"agent": "research", "message": "hi", "csrf": csrf_of(client)},
                       follow_redirects=False)


def test_parked_and_interrupted_runs_are_not_the_active_run_but_at_most_five_are_unfinished(
        tmp_path, monkeypatch):
    monkeypatch.setattr(web_app, "RUNS_PER_DAY", 50)  # the runs made below count toward it too
    web = Web(tmp_path, script=post_script(*POSTS))
    with TestClient(web.app()) as client:
        sign_up(client)
        web.profile()
        parked_posts_run(client)
        for index in range(4):
            run = web.store.create_run("user1", f"other_goal_{index}", "x", {}, max_steps=5, budget_usd=1.0)
            web.store.update_run(run.id, status="interrupted")
        response = start_goal(client, "find_leads", {"industry": "coffee shops"}, status=429)
        assert "at most 5" in response.text
        # Five parked or interrupted runs, and still no active run: an agent run may start.
        assert start_agent(client).status_code == 303


def test_an_executing_segment_is_the_accounts_one_active_run(tmp_path):
    gate = threading.Event()

    def held(messages: Any) -> Any:
        gate.wait(20)
        return say("done waiting")

    web = Web(tmp_path, script=Script(held))
    with TestClient(web.app()) as client:
        sign_up(client)
        web.profile()
        run_id = run_id_of(start_goal(client, "toy_posts", {"count": "1"}))
        try:
            assert status_of(client, run_id)["executing"]
            assert 'http-equiv="refresh"' in client.get(f"/goals/runs/{run_id}").text
            response = start_agent(client)
            assert response.status_code == 429 and "already have a run in progress" in response.text
            response = start_goal(client, "find_leads", {"industry": "coffee shops"}, status=429)
            assert "already have a run in progress" in response.text
        finally:
            gate.set()
        settled(client, run_id)
        assert start_agent(client).status_code == 303


def test_daily_run_limit_and_spend_cap_count_goal_runs(tmp_path, monkeypatch):
    monkeypatch.setattr(web_app, "RUNS_PER_DAY", 1)
    web = Web(tmp_path, script=post_script(*POSTS))
    with TestClient(web.app()) as client:
        sign_up(client)
        web.profile()
        parked_posts_run(client)
        response = start_agent(client)
        assert response.status_code == 429 and "runs per 24 hours" in response.text
        response = start_goal(client, "find_leads", {"industry": "coffee shops"}, status=429)
        assert "You have used today" in response.text

    monkeypatch.setattr(web_app, "RUNS_PER_DAY", 50)
    monkeypatch.setattr(web_app, "DAILY_USD", 6.0)  # one agent run's worst case is $5
    capped = Web(tmp_path / "capped")
    with TestClient(capped.app()) as client:
        sign_up(client)
        capped.profile()
        spent = capped.store.create_run("user9", "toy_posts", "x", {}, max_steps=5, budget_usd=5.0)
        capped.store.add_step(spent.id, "lead", "model", "m", "a call", cost_usd=2.5)
        response = start_agent(client)
        assert response.status_code == 503 and "daily capacity" in response.text  # 2.5 + 5 > 6
        monkeypatch.setattr(web_app, "DAILY_USD", 2.6)
        response = start_goal(client, "toy_posts", {"count": "1"}, status=503)  # 2.5 + its $1 budget
        assert "daily capacity" in response.text


def test_the_spend_cap_counts_goal_spend_by_when_it_was_spent(tmp_path, monkeypatch):
    """A run created days ago and resumed today spends today: its steps count, its creation time does not."""
    monkeypatch.setattr(web_app, "RUNS_PER_DAY", 50)
    monkeypatch.setattr(web_app, "DAILY_USD", 2.6)
    web = Web(tmp_path)
    old = web.store.create_run("user9", "toy_posts", "x", {}, max_steps=5, budget_usd=5.0)
    step = web.store.add_step(old.id, "lead", "model", "m", "a call today", cost_usd=2.5)
    three_days = time.time() - 3 * 86400
    db = sqlite3.connect(web.db_path)
    try:
        db.execute("UPDATE goal_runs SET created_at = ? WHERE id = ?", (three_days, old.id))
        db.commit()
    finally:
        db.close()
    with TestClient(web.app()) as client:
        sign_up(client)
        web.profile()
        response = start_goal(client, "toy_posts", {"count": "1"}, status=503)  # 2.5 today + $1 budget
        assert "daily capacity" in response.text
        db = sqlite3.connect(web.db_path)
        try:  # the same $2.50, spent two days ago: outside the 24-hour window
            db.execute("UPDATE goal_steps SET at = ? WHERE id = ?", (time.time() - 2 * 86400, step.id))
            db.commit()
        finally:
            db.close()
        run_id = run_id_of(start_goal(client, "toy_posts", {"count": "1"}))
        settled(client, run_id)
    assert Database(web.db_path).spend_since(time.time() - 86400) < 0.1


def test_failed_runs_count_toward_the_open_run_limit(tmp_path, monkeypatch):
    monkeypatch.setattr(web_app, "RUNS_PER_DAY", 50)
    web = Web(tmp_path)
    ids = []
    for index in range(5):
        run = web.store.create_run("user1", f"other_goal_{index}", "x", {}, max_steps=5, budget_usd=1.0)
        web.store.update_run(run.id, status="failed", error="boom")
        ids.append(run.id)
    with TestClient(web.app()) as client:
        sign_up(client)
        web.profile()
        response = start_goal(client, "toy_posts", {"count": "1"}, status=429)
        assert "at most 5" in response.text and "stop one of them" in response.text
        assert 'href="/goals"' in response.text or "(/goals)" in response.text
        assert press(client, ids[0], "stop").status_code == 303
        assert web.store.get_run(ids[0]).status == "stopped"
        run_id = run_id_of(start_goal(client, "toy_posts", {"count": "1"}))
        settled(client, run_id)


def test_the_server_wide_active_limit_counts_goal_segments_and_agent_runs_together(tmp_path, monkeypatch):
    monkeypatch.setattr(web_jobs, "MAX_ACTIVE_RUNS", 1)
    gate = threading.Event()

    def held(messages: Any) -> Any:
        gate.wait(20)
        return say("done waiting")

    web = Web(tmp_path, script=Script(held))
    with TestClient(web.app()) as client:
        sign_up(client, email="a@example.com")
        web.profile(1)
        owner_a = dict(client.cookies)
        run_id = run_id_of(start_goal(client, "toy_posts", {"count": "1"}))
        client.cookies.clear()
        sign_up(client, email="b@example.com")
        web.profile(2)
        owner_b = dict(client.cookies)
        try:
            assert status_of_as(client, owner_a, run_id)["executing"]
            response = start_agent(client)  # B's agent run: the one slot is A's goal segment
            assert response.status_code == 429 and "busy right now" in response.text
        finally:
            gate.set()
        client.cookies.update(owner_a)
        settled(client, run_id)

        client.cookies.clear()
        client.cookies.update(owner_b)
        agent = start_agent(client)
        assert agent.status_code == 303
        agent_id = int(agent.headers["location"].rsplit("/", 1)[1])
        wait_for(client, agent_id, lambda d: d["status"] == "waiting")  # active: it waits for an answer
        client.cookies.clear()
        client.cookies.update(owner_a)
        response = start_goal(client, "find_leads", {"industry": "coffee shops"}, status=429)
        assert "busy right now" in response.text


def status_of_as(client: TestClient, cookies: dict[str, str], run_id: int) -> dict[str, Any]:
    """The run's status read with another account's session, which is then put back."""
    saved = dict(client.cookies)
    client.cookies.clear()
    client.cookies.update(cookies)
    try:
        return status_of(client, run_id)
    finally:
        client.cookies.clear()
        client.cookies.update(saved)


def test_database_runs_and_spend_since_include_goal_runs(tmp_path):
    db = Database(tmp_path / "web.db")
    store = Store(tmp_path / "web.db")
    user = db.add_user("a@example.com", "x")
    db.add_run(user, "research", "hi")
    run = store.create_run(f"user{user}", "toy_posts", "x", {}, max_steps=5, budget_usd=1.0)
    store.add_step(run.id, "lead", "model", "m", "a call", cost_usd=0.75)
    store.create_run("acme", "toy_posts", "x", {}, max_steps=5, budget_usd=1.0)  # another client
    assert db.runs_since(user, time.time() - 60) == 2
    assert db.spend_since(time.time() - 60) == pytest.approx(0.75)
    assert db.runs_since(user, time.time() + 60) == 0


def test_goal_runs_never_get_a_browser(tmp_path, monkeypatch):
    def no_browser(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("a goal run opened a browser")

    monkeypatch.setattr(core_runner, "open_browser", no_browser)
    monkeypatch.setattr(web_jobs, "open_browser", no_browser)
    web = Web(tmp_path, script=post_script(*POSTS), use_browser=True)
    with TestClient(web.app()) as client:
        sign_up(client)
        web.profile()
        run_id, _ = parked_posts_run(client)
        assert status_of(client, run_id)["status"] == "waiting_approval"


# ---- isolation and files ------------------------------------------------------------------------


def test_two_accounts_cannot_reach_each_others_runs_approvals_files_or_leads(tmp_path):
    web = Web(tmp_path, script=post_script(*POSTS))
    with TestClient(web.app()) as client:
        sign_up(client, email="a@example.com")
        web.profile(1)
        run_id, approval_id = parked_posts_run(client)
        lead, _ = web.store.save_item("user1", run_id, "find_leads", "lead", "client", "cafenil.example",
                                      {"company": "Café Nil"}, source_url="https://cafenil.example")
        assert "Café Nil" in client.get("/leads").text

        client.cookies.clear()
        sign_up(client, email="b@example.com")
        web.profile(2)
        assert "Café Nil" not in client.get("/leads").text
        assert f"/goals/runs/{run_id}" not in client.get("/goals").text
        for url in (f"/goals/runs/{run_id}", f"/goals/runs/{run_id}/status",
                    f"/goals/runs/{run_id}/files/output.json",
                    f"/goals/runs/{run_id}/outbox/approval-{approval_id}.json",
                    "/leads/delete?key=cafenil.example"):
            assert client.get(url).status_code == 404, url
        csrf = csrf_of(client)
        for button in ("resume", "stop", "redeliver"):
            assert client.post(f"/goals/runs/{run_id}/{button}", data={"csrf": csrf}).status_code == 404
        response = client.post(f"/goals/runs/{run_id}/approvals/{approval_id}",
                               data={"csrf": csrf, "action": "approve"})
        assert response.status_code == 404
        # B's own run, with A's approval id and A's item keys: still "not found".
        own = run_id_of(start_goal(client, "toy_posts", {"count": "1"}))
        settled(client, own)
        response = client.post(f"/goals/runs/{own}/approvals/{approval_id}",
                               data={"csrf": csrf, "action": "approve_selected", "items": ["cold-brew"]})
        assert response.status_code == 404
        assert client.post("/leads/status", data={"csrf": csrf, "key": "cafenil.example",
                                                  "status": "replied"}).status_code == 404
        assert client.post("/leads/delete", data={"csrf": csrf, "key": "cafenil.example"}).status_code == 404

    assert web.sql("SELECT status FROM approvals WHERE id = ?", approval_id) == [("pending",)]
    assert web.sql("SELECT status FROM goal_runs WHERE id = ?", run_id) == [("waiting_approval",)]
    assert web.sql("SELECT status FROM goal_items WHERE id = ?", lead.id) == [("new",)]


@pytest.mark.parametrize("name", ["..%2F..%2F..%2Fweb.db", "../output.csv", "brand.md", "output.CSV",
                                  "outbox", "%2E%2E%2Fbrand.md"])
def test_downloads_serve_only_the_runs_own_export_files(tmp_path, name):
    web = Web(tmp_path, script=post_script(*POSTS))
    with TestClient(web.app()) as client:
        sign_up(client)
        web.profile()
        run_id, _ = parked_posts_run(client)
        (web.clients_dir / "user1" / "brand.md").write_text("private", encoding="utf-8")
        assert client.get(f"/goals/runs/{run_id}/files/output.csv").status_code == 200
        for kind in ("files", "outbox"):
            response = client.get(f"/goals/runs/{run_id}/{kind}/{name}")
            assert response.status_code == 404, (kind, name)
            assert "private" not in response.text
