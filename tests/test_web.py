"""Offline tests for the web app: accounts, CSRF, intake, runs with a question, files."""

import re
import time
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from langgraph.types import Interrupt

from marketing.web import app as web_app
from marketing.web.app import create_app


class FakeAgent:
    """Asks one question, then writes /research/brief.md and replies."""

    def __init__(self, root, behaviour):
        self.root, self.behaviour = root, behaviour

    async def ainvoke(self, pending, config):
        log = self.behaviour["calls"]
        log.append(pending)
        if self.behaviour.get("always_fail"):
            raise ConnectionError("still down")
        if self.behaviour.get("fail_first") and len(log) == 1:
            raise ConnectionError("network down")
        if isinstance(pending, dict) or (pending is None and len(log) == 2
                                         and self.behaviour.get("fail_first")):
            return {"__interrupt__": [Interrupt(value="Which country do you sell in?", id="q1")]}
        (self.root / "research").mkdir(exist_ok=True)
        (self.root / "research" / "brief.md").write_text("# Brief\nكل شيء جيد", encoding="utf-8")
        return {"messages": [SimpleNamespace(text=f"Done: {pending.resume['q1']}")]}


@pytest.fixture
def setup(tmp_path, monkeypatch):
    behaviour = {"calls": [], "built": []}
    config = SimpleNamespace(NAME="research", MODEL="fake", ARCHIVE_EACH_REQUEST="research",
                             USE_BROWSER=False)

    def build_agent(*, root, model, stagehand, checkpointer):
        behaviour["built"].append(root)
        return FakeAgent(root, behaviour)

    module = SimpleNamespace(build_agent=build_agent)

    def load(name):
        if name not in ("research", "content"):
            raise KeyError(name)
        return module, config

    monkeypatch.setattr(web_app, "RUNS_PER_DAY", 2)
    monkeypatch.setattr(web_app, "SECURE_COOKIES", False)  # the test client speaks plain http
    app = create_app(db_path=tmp_path / "web.db", clients_dir=tmp_path / "clients",
                     manager_options={"load": load, "model_factory": lambda name: None})
    with TestClient(app) as client:
        yield client, behaviour, tmp_path


def csrf_of(client, url="/app"):
    return re.search(r'name="csrf" value="([^"]+)"', client.get(url).text).group(1)


def sign_up(client, email="owner@example.com", password="correct horse battery"):
    return client.post("/signup", data={"email": email, "password": password})


def wait_for(client, run_id, condition, timeout=10):
    deadline = time.time() + timeout
    while time.time() < deadline:
        data = client.get(f"/runs/{run_id}/status").json()
        if condition(data):
            return data
        time.sleep(0.05)
    raise AssertionError(f"timed out; last status: {data}")


def start(client, message="Who are my competitors?"):
    r = client.post("/runs", data={"agent": "research", "message": message,
                                   "csrf": csrf_of(client)}, follow_redirects=False)
    assert r.status_code == 303, r.text
    return int(r.headers["location"].rsplit("/", 1)[1])


# --- accounts ----------------------------------------------------------------

def test_pages_need_login(setup):
    client, _, _ = setup
    for url in ("/app", "/intake", "/runs/1", "/files/view?path=research/brief.md"):
        r = client.get(url, follow_redirects=False)
        assert r.status_code == 303 and r.headers["location"] == "/login", url


def test_signup_login_logout(setup):
    client, _, _ = setup
    assert sign_up(client, password="short").status_code == 400
    r = sign_up(client)
    assert r.url.path == "/intake"  # new accounts start with the business profile
    assert "mk_session" in client.cookies
    assert sign_up(client).status_code == 400  # same email twice
    client.post("/logout", data={"csrf": csrf_of(client)})
    assert client.get("/app", follow_redirects=False).status_code == 303
    assert client.post("/login", data={"email": "owner@example.com",
                                       "password": "wrong password!!"}).status_code == 400
    r = client.post("/login", data={"email": "OWNER@example.com",
                                    "password": "correct horse battery"})
    assert r.url.path == "/app"


def test_login_is_refused_after_repeated_failures(setup):
    client, _, _ = setup
    sign_up(client)
    client.cookies.clear()
    for _ in range(5):
        client.post("/login", data={"email": "owner@example.com", "password": "nope nope nope"})
    r = client.post("/login", data={"email": "owner@example.com",
                                    "password": "correct horse battery"})
    assert r.status_code == 429


def test_login_throttle_ignores_spaces_and_case(setup):
    """Review finding: ' victim@x' must share the lockout of 'victim@x'."""
    client, _, _ = setup
    sign_up(client)
    client.cookies.clear()
    for variant in ["owner@example.com", " owner@example.com", "OWNER@example.com ",
                    "\towner@example.com", "Owner@Example.com"]:
        client.post("/login", data={"email": variant, "password": "wrong guess 123"})
    r = client.post("/login", data={"email": "  owner@example.com",
                                    "password": "correct horse battery"})
    assert r.status_code == 429


def test_login_refuses_huge_emails_before_hashing(setup, monkeypatch):
    client, _, _ = setup
    calls = []
    monkeypatch.setattr(web_app.auth, "check_login", lambda *a: calls.append(1) or False)
    r = client.post("/login", data={"email": "a" * 5000 + "@x.io", "password": "x"})
    assert r.status_code == 429 and calls == []


def test_signups_per_ip_are_limited(setup):
    client, _, _ = setup
    for i in range(3):
        client.cookies.clear()
        assert sign_up(client, email=f"u{i}@example.com").url.path == "/intake"
    client.cookies.clear()
    assert sign_up(client, email="u4@example.com").status_code == 429


def test_cross_site_posts_are_refused_even_for_login(setup):
    client, _, _ = setup
    sign_up(client)
    r = client.post("/login", data={"email": "owner@example.com",
                                    "password": "correct horse battery"},
                    headers={"Origin": "https://evil.example"})
    assert r.status_code == 403
    r = client.post("/login", data={"email": "owner@example.com",
                                    "password": "correct horse battery"},
                    headers={"Origin": "http://testserver"})
    assert r.status_code == 200  # same site: fine


def test_session_tokens_are_stored_hashed_and_cookies_secure_by_default(setup, monkeypatch):
    import sqlite3 as sq
    client, _, tmp = setup
    monkeypatch.setattr(web_app, "SECURE_COOKIES", True)
    r = client.post("/signup", data={"email": "s@example.com", "password": "long enough pw"},
                    follow_redirects=False)
    cookie = r.headers["set-cookie"]
    assert "Secure" in cookie and "HttpOnly" in cookie and "samesite=lax" in cookie.lower()
    token = cookie.split("mk_session=")[1].split(";")[0]
    stored = [row[0] for row in sq.connect(tmp / "web.db").execute("SELECT token FROM sessions")]
    assert token not in stored and web_app.auth.token_hash(token) in stored


def test_signup_code_when_invite_only(setup, monkeypatch):
    client, _, _ = setup
    monkeypatch.setattr(web_app, "SIGNUP_CODE", "launch-2026")
    assert "Invite code" in client.get("/signup").text
    r = client.post("/signup", data={"email": "a@example.com", "password": "long enough pw",
                                     "code": "guess"})
    assert r.status_code == 400 and "invite code is not valid" in r.text
    r = client.post("/signup", data={"email": "a@example.com", "password": "long enough pw",
                                     "code": "launch-2026"})
    assert r.url.path == "/intake"


def test_posts_without_csrf_are_refused(setup):
    client, _, _ = setup
    sign_up(client)
    r = client.post("/runs", data={"agent": "research", "message": "x", "csrf": "forged"})
    assert r.status_code == 403
    r = client.post("/intake", data={"offer": "x", "csrf": ""})
    assert r.status_code == 403


# --- intake --------------------------------------------------------------------

def test_intake_saves_brand_md_with_the_same_rules(setup):
    client, _, tmp = setup
    sign_up(client)
    csrf = csrf_of(client, "/intake")
    r = client.post("/intake", data={"csrf": csrf, "offer": "Arabic tutoring"})
    assert r.status_code == 400 and "required questions" in r.text
    answers = {"offer": "Arabic tutoring", "price": "EGP 1200", "model": "B2C subscription",
               "country": "Egypt", "languages": "Egyptian Arabic", "buyers": "parents",
               "goal": "50 signups", "outputs": "research", "never": "none",
               "decider": "should be dropped: not B2B"}
    r = client.post("/intake", data={"csrf": csrf, **answers})
    assert r.url.path == "/app"
    brand = (tmp / "clients" / "user1" / "brand.md").read_text(encoding="utf-8")
    assert "- What we sell: Arabic tutoring" in brand
    assert "should be dropped" not in brand
    assert "Business profile saved" in client.get("/app").text


# --- runs ------------------------------------------------------------------------

def test_run_asks_a_question_then_finishes_with_files(setup):
    client, behaviour, tmp = setup
    sign_up(client)
    old = tmp / "clients" / "user1" / "research"
    old.mkdir(parents=True)
    (old / "audience.md").write_text("coffee findings", encoding="utf-8")

    run_id = start(client)
    data = wait_for(client, run_id, lambda d: d["status"] == "waiting")
    assert data["question"] == "Which country do you sell in?"
    # The previous request's reports were archived before the agent ran.
    assert not (old / "audience.md").exists()
    assert list((tmp / "clients" / "user1").glob("archive/*/research/audience.md"))

    client.post(f"/runs/{run_id}/answer", data={"answer": "Egypt", "csrf": csrf_of(client)})
    data = wait_for(client, run_id, lambda d: d["status"] == "done")
    assert data["reply"] == "Done: Egypt" and data["files"] == ["research/brief.md"]
    assert "كل شيء جيد" in client.get("/files/view", params={"path": "research/brief.md"}).text
    r = client.get("/files/download", params={"path": "research/brief.md"})
    assert r.status_code == 200 and "attachment" in r.headers["content-disposition"]


def test_failed_run_can_be_retried_from_its_checkpoint(setup):
    client, behaviour, _ = setup
    behaviour["fail_first"] = True
    sign_up(client)
    run_id = start(client)
    data = wait_for(client, run_id, lambda d: d["status"] == "failed")
    assert "ConnectionError" in data["error"] and "try Retry" in data["error"]
    assert "network down" not in data["error"]  # raw details stay in the server log
    client.post(f"/runs/{run_id}/retry", data={"csrf": csrf_of(client)})
    wait_for(client, run_id, lambda d: d["status"] == "waiting")
    assert behaviour["calls"][1] is None  # resumed from the checkpoint, not re-sent


def finish(client, run_id):
    wait_for(client, run_id, lambda d: d["status"] == "waiting")
    client.post(f"/runs/{run_id}/answer", data={"answer": "Egypt", "csrf": csrf_of(client)})
    wait_for(client, run_id, lambda d: d["status"] == "done")


def test_daily_run_limit(setup):
    client, _, _ = setup
    sign_up(client)
    finish(client, start(client))
    finish(client, start(client))
    r = client.post("/runs", data={"agent": "research", "message": "third",
                                   "csrf": csrf_of(client)})
    assert r.status_code == 429 and "runs per 24 hours" in r.text


def test_one_active_run_per_user(setup):
    """A run waiting for an answer must not let the user queue more (slot hoarding)."""
    client, _, _ = setup
    sign_up(client)
    run_id = start(client)
    wait_for(client, run_id, lambda d: d["status"] == "waiting")
    r = client.post("/runs", data={"agent": "content", "message": "second",
                                   "csrf": csrf_of(client)})
    assert r.status_code == 429 and "already have a run in progress" in r.text


def test_waiting_run_holds_no_slot(tmp_path, monkeypatch):
    """With one slot, a run waiting for its answer must not block another user's run."""
    behaviour = {"calls": [], "built": []}
    config = SimpleNamespace(NAME="research", MODEL="fake", ARCHIVE_EACH_REQUEST="research",
                             USE_BROWSER=False)
    module = SimpleNamespace(build_agent=lambda *, root, model, stagehand, checkpointer:
                             FakeAgent(root, behaviour))
    monkeypatch.setattr(web_app, "SECURE_COOKIES", False)
    app = create_app(db_path=tmp_path / "web.db", clients_dir=tmp_path / "clients",
                     manager_options={"load": lambda name: (module, config),
                                      "model_factory": lambda name: None, "max_parallel": 1})
    with TestClient(app) as client:
        sign_up(client, email="a@example.com")
        first = start(client)
        wait_for(client, first, lambda d: d["status"] == "waiting")
        client.cookies.clear()
        sign_up(client, email="b@example.com")
        second = start(client)
        wait_for(client, second, lambda d: d["status"] == "waiting")  # it got the slot


def test_retries_are_capped(setup):
    """Retries are free of the daily limit, so they must be capped."""
    client, behaviour, _ = setup
    behaviour["always_fail"] = True
    sign_up(client)
    run_id = start(client)
    wait_for(client, run_id, lambda d: d["status"] == "failed")
    for _ in range(2):
        r = client.post(f"/runs/{run_id}/retry", data={"csrf": csrf_of(client)})
        assert r.status_code == 200, r.text
        wait_for(client, run_id, lambda d: d["status"] == "failed" and len(behaviour["calls"]) > 1)
    wait_for(client, run_id, lambda d: d["status"] == "failed")
    r = client.post(f"/runs/{run_id}/retry", data={"csrf": csrf_of(client)})
    assert r.status_code == 429 and "already retried 2 times" in r.text
    assert len(behaviour["calls"]) == 3  # the first attempt plus two retries


def test_daily_spend_cap_for_the_whole_service(setup, monkeypatch):
    client, _, _ = setup
    monkeypatch.setattr(web_app, "DAILY_USD", 4.0)  # below one run's worst case ($5)
    sign_up(client)
    r = client.post("/runs", data={"agent": "research", "message": "x",
                                   "csrf": csrf_of(client)})
    assert r.status_code == 503 and "daily capacity" in r.text


def test_unknown_agent_is_refused(setup):
    client, _, _ = setup
    sign_up(client)
    r = client.post("/runs", data={"agent": "shell", "message": "x", "csrf": csrf_of(client)})
    assert r.status_code == 400


# --- isolation between users ------------------------------------------------------

def test_users_cannot_see_each_others_runs_or_files(setup):
    client, _, tmp = setup
    sign_up(client, email="a@example.com")
    run_id = start(client)
    wait_for(client, run_id, lambda d: d["status"] == "waiting")
    client.post(f"/runs/{run_id}/answer", data={"answer": "Egypt", "csrf": csrf_of(client)})
    wait_for(client, run_id, lambda d: d["status"] == "done")

    client.cookies.clear()
    sign_up(client, email="b@example.com")
    assert client.get(f"/runs/{run_id}").status_code == 404
    assert client.get(f"/runs/{run_id}/status").status_code == 404
    assert client.post(f"/runs/{run_id}/stop", data={"csrf": csrf_of(client)}).status_code == 404
    assert client.get("/files/view", params={"path": "research/brief.md"}).status_code == 404


@pytest.mark.parametrize("path", ["../user1/research/brief.md", "/etc/passwd", "brand.md",
                                  "research/../brand.md", ".run-research.lock",
                                  "..\\..\\web.db"])
def test_only_report_files_can_be_read(setup, path):
    client, _, tmp = setup
    sign_up(client)
    root = tmp / "clients" / "user1"
    root.mkdir(parents=True, exist_ok=True)
    (root / "brand.md").write_text("private", encoding="utf-8")
    assert client.get("/files/view", params={"path": path}).status_code == 404
    assert client.get("/files/download", params={"path": path}).status_code == 404


def test_server_restart_marks_unfinished_runs_stopped(tmp_path):
    from marketing.web.db import Database
    db = Database(tmp_path / "web.db")
    user = db.add_user("a@example.com", "x")
    run = db.add_run(user, "research", "hi")
    db.update_run(run, status="waiting")
    assert db.mark_unfinished_as_stopped() == 1
    assert db.run(run, user)["status"] == "stopped"
