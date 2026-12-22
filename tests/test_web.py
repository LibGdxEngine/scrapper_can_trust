"""Offline tests for the web app's JSON API: accounts, CSRF, profile, runs with a question, files,
and the built frontend it serves at /."""

import re
import sqlite3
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
    # A folder that does not exist: a frontend built on this machine must not change a result.
    app = create_app(db_path=tmp_path / "web.db", clients_dir=tmp_path / "clients",
                     frontend_dir=tmp_path / "no-frontend",
                     manager_options={"load": load, "model_factory": lambda name: None})
    with TestClient(app) as client:
        yield client, behaviour, tmp_path


def csrf_of(client):
    """The session's CSRF token; "" when nobody is logged in."""
    return client.get("/api/session").json()["csrf"]


def post(client, url, body=None, csrf=None):
    """A POST the way the frontend sends it: JSON, with the session's token in the header (or `csrf`)."""
    return client.post(url, json=body or {},
                       headers={"X-CSRF-Token": csrf_of(client) if csrf is None else csrf})


def sign_up(client, email="owner@example.com", password="correct horse battery"):
    return client.post("/api/signup", json={"email": email, "password": password})


def wait_for(client, run_id, condition, timeout=10):
    deadline = time.time() + timeout
    while time.time() < deadline:
        data = client.get(f"/api/runs/{run_id}").json()
        if condition(data):
            return data
        time.sleep(0.05)
    raise AssertionError(f"timed out; last status: {data}")


def start(client, message="Who are my competitors?"):
    r = post(client, "/api/runs", {"agent": "research", "message": message})
    assert r.status_code == 200, r.text
    return r.json()["id"]


# --- accounts ----------------------------------------------------------------

def test_the_api_needs_login(setup):
    client, _, _ = setup
    for url in ("/api/overview", "/api/profile", "/api/runs/1", "/api/files?path=research/brief.md",
                "/api/files/download?path=research/brief.md"):
        r = client.get(url, follow_redirects=False)
        assert r.status_code == 401 and r.json() == {"detail": "Log in to continue."}, url
    # The one answer without a session: that there is none.
    assert client.get("/api/session").json() == {"user": None, "csrf": "", "runs_left": 0,
                                                 "runs_per_day": 2, "needs_code": False}


def test_signup_login_logout(setup):
    client, _, _ = setup
    assert sign_up(client, password="short").status_code == 400
    r = sign_up(client)
    assert r.status_code == 200 and r.json() == {"ok": True}
    assert client.get("/api/overview").json()["has_profile"] is False  # the profile comes first
    assert "mk_session" in client.cookies
    session = client.get("/api/session").json()
    assert session["user"] == {"email": "owner@example.com"} and session["csrf"]
    assert session["runs_left"] == session["runs_per_day"] == 2
    assert sign_up(client).status_code == 400  # same email twice
    assert post(client, "/api/logout").json() == {"ok": True}
    assert client.get("/api/overview").status_code == 401
    assert client.get("/api/session").json()["user"] is None
    assert client.post("/api/login", json={"email": "owner@example.com",
                                           "password": "wrong password!!"}).status_code == 400
    r = client.post("/api/login", json={"email": "OWNER@example.com",
                                        "password": "correct horse battery"})
    assert r.status_code == 200
    assert client.get("/api/session").json()["user"] == {"email": "owner@example.com"}


def test_login_is_refused_after_repeated_failures(setup):
    client, _, _ = setup
    sign_up(client)
    client.cookies.clear()
    for _ in range(5):
        client.post("/api/login", json={"email": "owner@example.com", "password": "nope nope nope"})
    r = client.post("/api/login", json={"email": "owner@example.com",
                                        "password": "correct horse battery"})
    assert r.status_code == 429


def test_login_throttle_ignores_spaces_and_case(setup):
    """Review finding: ' victim@x' must share the lockout of 'victim@x'."""
    client, _, _ = setup
    sign_up(client)
    client.cookies.clear()
    for variant in ["owner@example.com", " owner@example.com", "OWNER@example.com ",
                    "\towner@example.com", "Owner@Example.com"]:
        client.post("/api/login", json={"email": variant, "password": "wrong guess 123"})
    r = client.post("/api/login", json={"email": "  owner@example.com",
                                        "password": "correct horse battery"})
    assert r.status_code == 429


def test_login_refuses_huge_emails_before_hashing(setup, monkeypatch):
    client, _, _ = setup
    calls = []
    monkeypatch.setattr(web_app.auth, "check_login", lambda *a: calls.append(1) or False)
    r = client.post("/api/login", json={"email": "a" * 5000 + "@x.io", "password": "x"})
    assert r.status_code == 429 and calls == []


def test_signups_per_ip_are_limited(setup):
    client, _, _ = setup
    for i in range(3):
        client.cookies.clear()
        assert sign_up(client, email=f"u{i}@example.com").status_code == 200
    client.cookies.clear()
    assert sign_up(client, email="u4@example.com").status_code == 429


def test_cross_site_posts_are_refused_even_for_login(setup):
    client, _, _ = setup
    sign_up(client)
    r = client.post("/api/login", json={"email": "owner@example.com",
                                        "password": "correct horse battery"},
                    headers={"Origin": "https://evil.example"})
    assert r.status_code == 403
    r = client.post("/api/login", json={"email": "owner@example.com",
                                        "password": "correct horse battery"},
                    headers={"Origin": "http://testserver"})
    assert r.status_code == 200  # same site: fine


def test_session_tokens_are_stored_hashed_and_cookies_secure_by_default(setup, monkeypatch):
    import sqlite3 as sq
    client, _, tmp = setup
    monkeypatch.setattr(web_app, "SECURE_COOKIES", True)
    r = client.post("/api/signup", json={"email": "s@example.com", "password": "long enough pw"})
    cookie = r.headers["set-cookie"]
    assert "Secure" in cookie and "HttpOnly" in cookie and "samesite=lax" in cookie.lower()
    token = cookie.split("mk_session=")[1].split(";")[0]
    stored = [row[0] for row in sq.connect(tmp / "web.db").execute("SELECT token FROM sessions")]
    assert token not in stored and web_app.auth.token_hash(token) in stored


def test_signup_code_when_invite_only(setup, monkeypatch):
    client, _, _ = setup
    assert client.get("/api/session").json()["needs_code"] is False
    monkeypatch.setattr(web_app, "SIGNUP_CODE", "launch-2026")
    assert client.get("/api/session").json()["needs_code"] is True  # the form asks for the code
    account = {"email": "a@example.com", "password": "long enough pw"}
    r = client.post("/api/signup", json={**account, "code": "guess"})
    assert r.status_code == 400 and "invite code is not valid" in r.json()["detail"]
    r = client.post("/api/signup", json={**account, "code": "رمز"})  # not ASCII: refused, not a server error
    assert r.status_code == 400 and "invite code is not valid" in r.json()["detail"]
    assert "mk_session" not in client.cookies
    r = client.post("/api/signup", json={**account, "code": "launch-2026"})
    assert r.status_code == 200 and "mk_session" in client.cookies


def test_text_that_is_not_ascii_is_never_a_server_error(setup):
    client, _, _ = setup
    assert sign_up(client, password="كلمة مرور طويلة").status_code == 200
    r = client.post("/api/logout", json={}, headers={"X-CSRF-Token": "é".encode()})
    assert r.status_code == 403
    post(client, "/api/logout")
    good = {"email": "owner@example.com", "password": "كلمة مرور طويلة"}
    assert client.post("/api/login", json={**good, "password": "كلمة"}).status_code == 400
    assert client.post("/api/login", json=good).status_code == 200


def test_half_a_surrogate_pair_is_unreadable_not_a_server_error(setup):
    client, _, _ = setup
    sign_up(client)
    headers = {"Content-Type": "application/json", "X-CSRF-Token": csrf_of(client)}
    for url, body in (("/api/login", '{"email": "\\ud800@a.bc", "password": "x"}'),
                      ("/api/login", '{"email": "owner@example.com", "password": "\\ud800"}'),
                      ("/api/signup", '{"email": "\\ud800@a.bc", "password": "long enough pw"}'),
                      ("/api/runs", '{"agent": "research", "message": "\\ud800"}'),
                      ("/api/profile", '{"answers": {"offer": "\\ud800"}}'),
                      ("/api/goals/find_leads", '{"inputs": {"industry": ["\\ud800"]}}'),
                      ("/api/leads/status", '{"key": "\\ud800", "status": "contacted"}')):
        r = client.post(url, content=body, headers=headers)
        assert r.status_code == 422, (url, r.text)


def test_an_id_too_large_for_the_database_is_refused(setup):
    client, _, _ = setup
    sign_up(client)
    huge = 10**23
    for url in (f"/api/runs/{huge}", f"/api/runs/-{huge}", f"/api/goal-runs/{huge}",
                f"/api/goal-runs/-{huge}", f"/api/goal-runs/{huge}/files/output.md"):
        assert client.get(url).status_code == 422, url
    for url in (f"/api/runs/{huge}/stop", f"/api/goal-runs/{huge}/stop",
                f"/api/goal-runs/1/approvals/{huge}"):
        assert post(client, url, {}).status_code == 422, url


def test_a_run_whose_end_cannot_be_stored_does_not_block_the_account(setup, monkeypatch):
    client, _, _ = setup
    sign_up(client)
    run_id = start(client)
    wait_for(client, run_id, lambda d: d["status"] == "waiting")
    jobs = client.app.state.jobs
    store = jobs.db.update_run

    def locked(run, **fields):
        if "finished_at" in fields:
            raise sqlite3.OperationalError("database is locked")
        store(run, **fields)
    monkeypatch.setattr(jobs.db, "update_run", locked)
    post(client, f"/api/runs/{run_id}/answer", {"answer": "Germany"})
    wait_for(client, run_id, lambda d: not d["can_stop"])
    monkeypatch.setattr(jobs.db, "update_run", store)
    start(client)


def test_a_final_status_always_comes_with_its_reply(setup, monkeypatch):
    """The page stops asking at a final status, so one read halfway through the ending must not be final."""
    client, _, _ = setup
    sign_up(client)
    run_id = start(client)
    wait_for(client, run_id, lambda d: d["status"] == "waiting")
    app_db, seen = client.app.state.jobs.db, []
    store = app_db.update_run

    def halfway(run, **fields):
        if "reply" in fields:
            seen.append(client.app.state.jobs.jobs[run].status)
        store(run, **fields)
    monkeypatch.setattr(app_db, "update_run", halfway)
    post(client, f"/api/runs/{run_id}/answer", {"answer": "Germany"})
    assert wait_for(client, run_id, lambda d: d["status"] == "done")["reply"]
    assert seen == ["running"]


def test_posts_without_csrf_are_refused(setup):
    client, _, _ = setup
    sign_up(client)
    r = post(client, "/api/runs", {"agent": "research", "message": "x"}, csrf="forged")
    assert r.status_code == 403
    r = post(client, "/api/profile", {"answers": {"offer": "x"}}, csrf="")
    assert r.status_code == 403


def api_routes(app, method):
    """The paths of the API's own routes for a method, with every parameter filled in."""
    paths = {route.path for route in app.routes
             if method in (getattr(route, "methods", None) or ()) and route.path.startswith("/api/")}
    paths.discard("/api/{path:path}")  # the JSON 404 for everything that is no route
    return sorted(re.sub(r"\{[^}]+\}", "1", path) for path in paths)


def test_every_post_route_needs_the_session_and_its_csrf_token(setup):
    """Read from the app itself, so a route added later is covered without a change here."""
    client, behaviour, _ = setup
    paths = [p for p in api_routes(client.app, "POST") if p not in ("/api/login", "/api/signup")]
    assert {"/api/logout", "/api/profile", "/api/runs", "/api/runs/1/stop", "/api/goals/1",
            "/api/goal-runs/1/approvals/1", "/api/goal-runs/1/resume", "/api/leads/delete"} <= set(paths)
    for path in paths:
        r = client.post(path, json={})
        assert r.status_code == 401 and r.json()["detail"], path
        r = client.post(path, json={}, headers={"X-CSRF-Token": "forged"})
        assert r.status_code == 401, path
    sign_up(client)
    for path in paths:
        for headers in ({}, {"X-CSRF-Token": ""}, {"X-CSRF-Token": "forged"}):
            r = client.post(path, json={}, headers=headers)
            assert r.status_code == 403 and "out of date" in r.json()["detail"], (path, headers)
    assert client.get("/api/session").json()["user"], "a refused logout must not log out"
    assert behaviour["calls"] == []


def test_every_get_route_needs_the_session(setup):
    client, _, _ = setup
    paths = [p for p in api_routes(client.app, "GET") if p != "/api/session"]
    assert {"/api/overview", "/api/goals", "/api/goal-runs/1", "/api/leads"} <= set(paths)
    for path in paths:
        assert client.get(path, params={"path": "x"}).status_code == 401, path


def test_a_request_that_cannot_be_read_does_not_echo_the_password(setup):
    client, _, _ = setup
    for url in ("/api/login", "/api/signup"):
        for body in ({"email": ["a@example.com"], "password": "my-secret-pw-1"},
                     {"email": "a@example.com", "password": {"typed": "my-secret-pw-1"}},
                     ["my-secret-pw-1"]):
            r = client.post(url, json=body)
            assert r.status_code == 422, (url, body)
            assert r.json() == {"detail": "The request could not be read."}
        r = client.post(url, content='{"password": "my-secret-pw-1"', headers={
            "Content-Type": "application/json"})  # not JSON: cut off
        assert r.status_code == 422 and "my-secret-pw-1" not in r.text


def app_with(tmp_path, **options):
    return create_app(db_path=tmp_path / "web.db", clients_dir=tmp_path / "clients",
                      **{"frontend_dir": tmp_path / "no-frontend", **options})


def test_only_the_named_dev_origin_is_accepted_besides_the_servers_own(tmp_path, monkeypatch):
    monkeypatch.setattr(web_app, "SECURE_COOKIES", False)
    account = {"email": "owner@example.com", "password": "correct horse battery"}
    dev = "http://localhost:3000"

    def login(client, origin):
        return client.post("/api/login", json=account, headers={"Origin": origin})

    with TestClient(app_with(tmp_path)) as client:
        sign_up(client)
        client.cookies.clear()
        for origin in (dev, "null", "https://evil.example"):
            r = login(client, origin)
            assert r.status_code == 403 and r.json() == {"detail": "Cross-site request refused."}, origin
        assert "mk_session" not in client.cookies
        assert login(client, "http://testserver").status_code == 200
    with TestClient(app_with(tmp_path, dev_origin=dev)) as client:
        for origin in ("https://evil.example", "null", "http://localhost:3001", "https://localhost:3000",
                       "http://localhost:3000.evil.example"):
            assert login(client, origin).status_code == 403, origin
        assert "mk_session" not in client.cookies
        assert login(client, dev).status_code == 200
        assert login(client, "http://testserver").status_code == 200


# --- the frontend and the headers ------------------------------------------------

def built_frontend(tmp_path):
    """What `npm run build` leaves behind, as far as this server cares."""
    out = tmp_path / "out"
    (out / "login").mkdir(parents=True)
    (out / "index.html").write_text("<title>the start page</title>", encoding="utf-8")
    (out / "login" / "index.html").write_text("<title>the login page</title>", encoding="utf-8")
    return out


def test_the_built_frontend_is_served_at_the_root(tmp_path):
    (tmp_path / "secret.txt").write_text("private", encoding="utf-8")
    with TestClient(app_with(tmp_path, frontend_dir=built_frontend(tmp_path))) as client:
        assert "the start page" in client.get("/").text
        for url in ("/login/", "/login"):
            r = client.get(url)
            assert r.status_code == 200 and "the login page" in r.text, url
        assert client.get("/no-such-page").status_code == 404
        r = client.get("/..%2Fsecret.txt")  # only what is inside the folder
        assert r.status_code == 404 and "private" not in r.text
        # The API is not hidden behind the frontend.
        assert client.get("/api/session").json()["user"] is None


def test_pages_are_checked_every_time_and_hashed_files_are_kept(tmp_path):
    out = built_frontend(tmp_path)
    (out / "_next" / "static" / "chunks").mkdir(parents=True)
    (out / "_next" / "static" / "chunks" / "a1b2.js").write_text("1", encoding="utf-8")
    with TestClient(app_with(tmp_path, frontend_dir=out)) as client:
        kept = client.get("/_next/static/chunks/a1b2.js")
        assert kept.status_code == 200 and "immutable" in kept.headers["cache-control"]
        for url in ("/", "/login/"):
            page = client.get(url)
            assert page.headers["cache-control"] == "no-cache", url
            again = client.get(url, headers={"If-None-Match": page.headers["etag"]})
            assert (again.status_code, again.headers["cache-control"]) == (304, "no-cache"), url
        assert "immutable" not in client.get("/_next/static/chunks/gone.js").headers.get("cache-control", "")


def test_the_old_addresses_lead_to_the_new_pages(setup):
    client, _, _ = setup
    for old, new in (("/app", "/"), ("/intake", "/profile/")):
        assert client.get(old, follow_redirects=False).headers["location"] == new


def test_without_a_build_the_pages_say_how_to_build_and_the_api_works(setup):
    client, _, _ = setup
    for url in ("/", "/login", "/goals/run"):
        r = client.get(url)
        assert r.status_code == 503 and "npm run build" in r.text, url
        assert r.headers["content-type"].startswith("text/plain")
    assert client.get("/api/session").status_code == 200


@pytest.mark.parametrize("built", [True, False])
def test_an_unknown_api_address_is_a_json_404(tmp_path, built):
    folder = built_frontend(tmp_path) if built else tmp_path / "no-frontend"
    with TestClient(app_with(tmp_path, frontend_dir=folder)) as client:
        for url in ("/api/nope", "/api/runs/1/nope", "/api/login/"):
            for r in (client.get(url, follow_redirects=False),
                      client.post(url, json={}, follow_redirects=False)):
                assert r.status_code == 404 and r.json() == {"detail": "No such address."}, (
                    r.request.method, url)


def test_answers_are_not_cached_and_cannot_be_framed(tmp_path, monkeypatch):
    monkeypatch.setattr(web_app, "SECURE_COOKIES", False)
    with TestClient(app_with(tmp_path, frontend_dir=built_frontend(tmp_path))) as client:
        answers = [client.get("/api/overview"), sign_up(client), client.get("/api/overview"),
                   client.get("/api/profile"), client.get("/api/nope"), post(client, "/api/logout")]
        assert [r.status_code for r in answers] == [401, 200, 200, 200, 404, 200]
        for r in answers:
            assert r.headers["cache-control"] == "no-store", r.request.url
            assert r.headers["x-frame-options"] == "DENY", r.request.url
        for url in ("/", "/login/"):
            assert client.get(url).headers["x-frame-options"] == "DENY", url
        refused = client.post("/api/login", json={}, headers={"Origin": "https://evil.example"})
        assert (refused.status_code, refused.headers["cache-control"]) == (403, "no-store")
        assert refused.headers["x-frame-options"] == "DENY"


# --- intake --------------------------------------------------------------------

def test_intake_saves_brand_md_with_the_same_rules(setup):
    client, _, tmp = setup
    sign_up(client)
    r = post(client, "/api/profile", {"answers": {"offer": "Arabic tutoring"}})
    assert r.status_code == 400 and "required questions" in r.json()["detail"]
    assert not (tmp / "clients" / "user1" / "brand.md").exists()
    answers = {"offer": "Arabic tutoring", "price": "EGP 1200", "model": "B2C subscription",
               "country": "Egypt", "languages": "Egyptian Arabic", "buyers": "parents",
               "goal": "50 signups", "outputs": "research", "never": "none",
               "decider": "should be dropped: not B2B"}
    assert client.get("/api/overview").json()["has_profile"] is False
    r = post(client, "/api/profile", {"answers": answers})
    assert r.status_code == 200 and r.json() == {"ok": True}
    brand = (tmp / "clients" / "user1" / "brand.md").read_text(encoding="utf-8")
    assert "- What we sell: Arabic tutoring" in brand
    assert "should be dropped" not in brand
    assert client.get("/api/overview").json()["has_profile"] is True


# --- runs ------------------------------------------------------------------------

def test_run_asks_a_question_then_finishes_with_files(setup):
    client, behaviour, tmp = setup
    sign_up(client)
    old = tmp / "clients" / "user1" / "research"
    old.mkdir(parents=True)
    (old / "audience.md").write_text("coffee findings", encoding="utf-8")

    run_id = start(client)
    data = wait_for(client, run_id, lambda d: d["status"] == "waiting")
    assert data["can_stop"] and not data["can_retry"]
    # In the list too: the database only says `running` while the run waits.
    (listed,) = client.get("/api/overview").json()["runs"]
    assert (listed["id"], listed["status"]) == (run_id, "waiting")
    assert data["question"] == "Which country do you sell in?"
    # The previous request's reports were archived before the agent ran.
    assert not (old / "audience.md").exists()
    assert list((tmp / "clients" / "user1").glob("archive/*/research/audience.md"))

    post(client, f"/api/runs/{run_id}/answer", {"answer": "Egypt"})
    data = wait_for(client, run_id, lambda d: d["status"] == "done")
    assert data["reply"] == "Done: Egypt" and data["files"] == ["research/brief.md"]
    assert data["question"] is None and not data["can_stop"] and not data["can_retry"]
    overview = client.get("/api/overview").json()
    assert overview["files"] == ["research/brief.md"] and overview["runs"][0]["status"] == "done"
    r = client.get("/api/files", params={"path": "research/brief.md"})
    assert r.json() == {"path": "research/brief.md", "text": "# Brief\nكل شيء جيد"}
    r = client.get("/api/files/download", params={"path": "research/brief.md"})
    assert r.status_code == 200 and "attachment" in r.headers["content-disposition"]


def test_failed_run_can_be_retried_from_its_checkpoint(setup):
    client, behaviour, _ = setup
    behaviour["fail_first"] = True
    sign_up(client)
    run_id = start(client)
    data = wait_for(client, run_id, lambda d: d["status"] == "failed")
    assert "ConnectionError" in data["error"] and "try Retry" in data["error"]
    assert "network down" not in data["error"]  # raw details stay in the server log
    assert data["can_retry"] and not data["can_stop"]
    assert post(client, f"/api/runs/{run_id}/retry").status_code == 200
    wait_for(client, run_id, lambda d: d["status"] == "waiting")
    assert behaviour["calls"][1] is None  # resumed from the checkpoint, not re-sent


def finish(client, run_id):
    wait_for(client, run_id, lambda d: d["status"] == "waiting")
    post(client, f"/api/runs/{run_id}/answer", {"answer": "Egypt"})
    wait_for(client, run_id, lambda d: d["status"] == "done")


def test_daily_run_limit(setup):
    client, _, _ = setup
    sign_up(client)
    finish(client, start(client))
    finish(client, start(client))
    r = post(client, "/api/runs", {"agent": "research", "message": "third"})
    assert r.status_code == 429 and "runs per 24 hours" in r.json()["detail"]


def test_one_active_run_per_user(setup):
    """A run waiting for an answer must not let the user queue more (slot hoarding)."""
    client, _, _ = setup
    sign_up(client)
    run_id = start(client)
    wait_for(client, run_id, lambda d: d["status"] == "waiting")
    r = post(client, "/api/runs", {"agent": "content", "message": "second"})
    assert r.status_code == 429 and "already have a run in progress" in r.json()["detail"]


def test_waiting_run_holds_no_slot(tmp_path, monkeypatch):
    """With one slot, a run waiting for its answer must not block another user's run."""
    behaviour = {"calls": [], "built": []}
    config = SimpleNamespace(NAME="research", MODEL="fake", ARCHIVE_EACH_REQUEST="research",
                             USE_BROWSER=False)
    module = SimpleNamespace(build_agent=lambda *, root, model, stagehand, checkpointer:
                             FakeAgent(root, behaviour))
    monkeypatch.setattr(web_app, "SECURE_COOKIES", False)
    app = create_app(db_path=tmp_path / "web.db", clients_dir=tmp_path / "clients",
                     frontend_dir=tmp_path / "no-frontend",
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
    assert wait_for(client, run_id, lambda d: d["status"] == "failed")["can_retry"]
    for _ in range(2):
        r = post(client, f"/api/runs/{run_id}/retry")
        assert r.status_code == 200, r.text
        wait_for(client, run_id, lambda d: d["status"] == "failed" and len(behaviour["calls"]) > 1)
    data = wait_for(client, run_id, lambda d: d["status"] == "failed")
    assert data["can_retry"] is False  # the button goes away with the last retry
    r = post(client, f"/api/runs/{run_id}/retry")
    assert r.status_code == 429 and "already retried 2 times" in r.json()["detail"]
    assert len(behaviour["calls"]) == 3  # the first attempt plus two retries


def test_daily_spend_cap_for_the_whole_service(setup, monkeypatch):
    client, _, _ = setup
    monkeypatch.setattr(web_app, "DAILY_USD", 4.0)  # below one run's worst case ($5)
    sign_up(client)
    r = post(client, "/api/runs", {"agent": "research", "message": "x"})
    assert r.status_code == 503 and "daily capacity" in r.json()["detail"]


def test_unknown_agent_is_refused(setup):
    client, _, _ = setup
    sign_up(client)
    r = post(client, "/api/runs", {"agent": "shell", "message": "x"})
    assert r.status_code == 400


# --- isolation between users ------------------------------------------------------

def test_users_cannot_see_each_others_runs_or_files(setup):
    client, _, tmp = setup
    sign_up(client, email="a@example.com")
    run_id = start(client)
    wait_for(client, run_id, lambda d: d["status"] == "waiting")
    post(client, f"/api/runs/{run_id}/answer", {"answer": "Egypt"})
    wait_for(client, run_id, lambda d: d["status"] == "done")

    client.cookies.clear()
    sign_up(client, email="b@example.com")
    missing = client.get(f"/api/runs/{run_id + 999}")
    theirs = client.get(f"/api/runs/{run_id}")
    assert theirs.status_code == missing.status_code == 404 and theirs.json() == missing.json()
    for button in ("answer", "retry", "stop"):
        assert post(client, f"/api/runs/{run_id}/{button}").status_code == 404, button
    for url in ("/api/files", "/api/files/download"):
        assert client.get(url, params={"path": "research/brief.md"}).status_code == 404, url
    overview = client.get("/api/overview").json()
    assert overview["runs"] == [] and overview["files"] == []


@pytest.mark.parametrize("path", ["../user1/research/brief.md", "/etc/passwd", "brand.md",
                                  "research/../brand.md", ".run-research.lock",
                                  "..\\..\\web.db"])
def test_only_report_files_can_be_read(setup, path):
    client, _, tmp = setup
    sign_up(client)
    root = tmp / "clients" / "user1"
    root.mkdir(parents=True, exist_ok=True)
    (root / "brand.md").write_text("private", encoding="utf-8")
    assert client.get("/api/files", params={"path": path}).status_code == 404
    assert client.get("/api/files/download", params={"path": path}).status_code == 404


def test_server_restart_marks_unfinished_runs_stopped(tmp_path):
    from marketing.web.db import Database
    db = Database(tmp_path / "web.db")
    user = db.add_user("a@example.com", "x")
    run = db.add_run(user, "research", "hi")
    db.update_run(run, status="waiting")
    assert db.mark_unfinished_as_stopped() == 1
    assert db.run(run, user)["status"] == "stopped"
