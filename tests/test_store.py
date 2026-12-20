"""The goal store (marketing/core/store.py): migrations, constraints and the API rules."""

import sqlite3
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path

import pytest

from conftest import ROOT
from marketing.core import settings, store
from marketing.core.store import (
    MIGRATIONS_DIR,
    Store,
    UnfinishedRunExists,
    check_additive,
    migrate,
    migration_files,
    split_statements,
)
from marketing.web.db import Database

ARABIC = "مَرْحَبًا بِكُم في متجر «القهوة» — Café 100% عربي، English mixed ١٢٣"
GOAL_TABLES = {"business_profiles", "goal_runs", "goal_steps", "goal_items", "approvals", "outbox"}


@pytest.fixture
def db_path(tmp_path):
    return tmp_path / "web.db"


@pytest.fixture
def st(db_path):
    return Store(db_path)


def raw(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(path)
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def tables(path: Path) -> set[str]:
    with closing(raw(path)) as conn:
        return {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}


def new_run(st: Store, client="acme", goal="find_leads", **kw):
    return st.create_run(client, goal, "hash1", {"region": "Cairo"},
                         max_steps=kw.pop("max_steps", 50), budget_usd=kw.pop("budget_usd", 2.0), **kw)


# ---- migrations ---------------------------------------------------------------

def test_store_creates_every_table_on_an_empty_file(db_path):
    s = Store(db_path)
    assert s.applied == [1, 2]
    assert GOAL_TABLES | {"schema_migrations"} <= tables(db_path)
    with closing(raw(db_path)) as conn:
        assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        rows = conn.execute("SELECT version, name FROM schema_migrations ORDER BY version").fetchall()
    assert rows == [(1, "marker"), (2, "goals")]


def test_migrating_twice_is_a_no_op(db_path):
    Store(db_path)
    with closing(raw(db_path)) as conn:
        before = conn.execute("SELECT * FROM schema_migrations").fetchall()
        schema_before = conn.execute("SELECT sql FROM sqlite_master ORDER BY name").fetchall()
    assert Store(db_path).applied == []
    assert migrate(db_path) == []
    with closing(raw(db_path)) as conn:
        assert conn.execute("SELECT * FROM schema_migrations").fetchall() == before
        assert conn.execute("SELECT sql FROM sqlite_master ORDER BY name").fetchall() == schema_before


def test_web_app_rows_stay_identical_after_the_store_migrates(db_path):
    web = Database(db_path)
    user_id = web.add_user("owner@example.com", "hash")
    web.add_session("tok", user_id, "csrf", 3600)
    run_id = web.add_run(user_id, "research", ARABIC)
    web.update_run(run_id, status="done", reply="تم", cost=0.123456789)

    def snapshot():
        with closing(raw(db_path)) as conn:
            return {t: conn.execute(f"SELECT * FROM {t} ORDER BY rowid").fetchall()
                    for t in ("users", "sessions", "runs")}, \
                conn.execute("SELECT name, sql FROM sqlite_master WHERE tbl_name IN "
                             "('users', 'sessions', 'runs') ORDER BY name").fetchall()

    before = snapshot()
    assert Store(db_path).applied == [1, 2]
    after = snapshot()
    assert after == before
    assert after[0]["runs"][0][3] == ARABIC  # the message column, byte for byte
    # The web app still works on the migrated (now WAL) file.
    assert Database(db_path).run(run_id, user_id)["status"] == "done"


def test_the_web_app_can_create_its_tables_after_the_store(db_path):
    Store(db_path)
    web = Database(db_path)
    assert web.add_user("a@example.com", "h") == 1
    assert tables(db_path) >= GOAL_TABLES


def test_two_stores_opening_a_fresh_file_at_once_both_succeed(db_path):
    barrier = threading.Barrier(2)

    def open_store():
        barrier.wait()
        return Store(db_path).applied

    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(lambda _: open_store(), range(2)))
    assert sorted(results) == [[], [1, 2]]
    with closing(raw(db_path)) as conn:
        assert conn.execute("SELECT COUNT(*) FROM schema_migrations").fetchone()[0] == 2


def test_a_second_migrator_waits_for_the_first_then_finds_nothing_to_do(db_path):
    Store(db_path)
    # Hold the write lock the way a migrating process does.
    holder = sqlite3.connect(db_path, isolation_level=None)
    holder.execute("BEGIN IMMEDIATE")
    result: list = []
    thread = threading.Thread(target=lambda: result.append(Store(db_path).applied))
    thread.start()
    time.sleep(0.5)
    assert thread.is_alive(), "the second Store did not wait for the write lock"
    holder.execute("COMMIT")
    holder.close()
    thread.join(10)
    assert result == [[]]


def test_two_processes_migrate_one_file_once(db_path):
    code = ("import sys; from marketing.core.store import Store; "
            "print(Store(sys.argv[1]).applied)")
    procs = [subprocess.Popen([sys.executable, "-c", code, str(db_path)], cwd=ROOT,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
             for _ in range(2)]
    outputs = []
    for proc in procs:
        out, err = proc.communicate(timeout=60)
        assert proc.returncode == 0, err
        outputs.append(out.strip())
    assert sorted(outputs) == ["[1, 2]", "[]"]
    with closing(raw(db_path)) as conn:
        assert conn.execute("SELECT COUNT(*) FROM schema_migrations").fetchone()[0] == 2


def test_a_failing_migration_leaves_nothing_behind(db_path, tmp_path):
    folder = tmp_path / "migrations"
    folder.mkdir()
    for _, _, path in migration_files():
        (folder / path.name).write_text(path.read_text(encoding="utf-8"), encoding="utf-8")
    (folder / "003_broken.sql").write_text(
        "CREATE TABLE half_done (id INTEGER);\nCREATE TABLE goal_runs (id INTEGER);\n", encoding="utf-8")
    with pytest.raises(sqlite3.OperationalError):
        migrate(db_path, folder)
    # One transaction for all pending migrations: not even 001 stayed.
    assert tables(db_path) == set()


def test_every_migration_file_is_additive():
    files = migration_files()
    assert [v for v, _, _ in files] == [1, 2]
    for _, _, path in files:
        check_additive(path.read_text(encoding="utf-8"))
    assert MIGRATIONS_DIR.is_dir()


@pytest.mark.parametrize("sql", [
    "DROP TABLE users;",
    "drop index runs_by_user;",
    "ALTER TABLE runs DROP COLUMN reply;",
    "alter table runs rename to old_runs;",
    "ALTER TABLE runs RENAME COLUMN reply TO answer;",
    "DELETE FROM sessions;",
    "Delete From runs WHERE 1;",
    "TRUNCATE TABLE runs;",
    "CREATE TABLE x (id INTEGER);\n/* fine */ DROP TABLE x;",
])
def test_the_guard_rejects_destructive_migrations(sql):
    with pytest.raises(ValueError, match="not additive"):
        check_additive(sql)


def test_the_guard_ignores_comments_and_words_that_only_contain_the_verbs():
    check_additive("-- we never drop or delete anything\n/* no TRUNCATE, no RENAME */\n"
                   "CREATE TABLE t (status TEXT CHECK (status IN ('deleted', 'dropped')));")


def test_the_guard_runs_before_any_migration_is_applied(db_path, tmp_path):
    folder = tmp_path / "migrations"
    folder.mkdir()
    (folder / "001_bad.sql").write_text("CREATE TABLE t (id INTEGER);\nDROP TABLE t;\n", encoding="utf-8")
    with pytest.raises(ValueError, match="not additive"):
        migrate(db_path, folder)


def test_statement_splitter():
    sql = ("-- comment; with a semicolon\nCREATE TABLE a (x TEXT DEFAULT ';');\n"
           "/* block; comment */ CREATE INDEX a_x ON a(x);\n\n")
    assert split_statements(sql) == ["CREATE TABLE a (x TEXT DEFAULT ';');", "CREATE INDEX a_x ON a(x);"]
    with pytest.raises(ValueError, match="trigger"):
        split_statements("CREATE TRIGGER t AFTER INSERT ON a BEGIN SELECT 1; END;")


def test_migrations_are_not_applied_with_executescript():
    # executescript COMMITs first, which would split a migration from its marker row.
    assert "executescript" not in Path(store.__file__).read_text(encoding="utf-8").replace(
        "`executescript`", "")


def test_default_path_is_the_shared_settings_constant(tmp_path, monkeypatch):
    import marketing.web.db as web_db

    assert web_db.DB_PATH == settings.DB_PATH
    monkeypatch.setattr(settings, "DB_PATH", tmp_path / "shared.db")
    assert Store().path == tmp_path / "shared.db"
    assert (tmp_path / "shared.db").exists()


# ---- constraints ------------------------------------------------------------------

def seed(st: Store):
    run = new_run(st)
    item, _ = st.save_item("acme", run.id, "find_leads", "lead", "client", "cafe.example", {"name": "x"},
                           source_url="https://cafe.example")
    approval = st.create_approval(run.id, "send", "", {"items": [item.item_key]})
    return run, item, approval


def test_outbox_refuses_live_rows(st, db_path):
    run, item, approval = seed(st)
    with closing(raw(db_path)) as conn, pytest.raises(sqlite3.IntegrityError, match="CHECK"):
        conn.execute("INSERT INTO outbox (approval_id, item_id, client, run_id, channel, dedupe_key, "
                     "dry_run, created_at) VALUES (?, ?, 'acme', ?, 'email', 'k', 0, 0)",
                     (approval.id, item.id, run.id))
    # OR IGNORE must not be able to hide it either: no row appears.
    with closing(raw(db_path)) as conn:
        conn.execute("INSERT OR IGNORE INTO outbox (approval_id, item_id, client, run_id, channel, "
                     "dedupe_key, dry_run, created_at) VALUES (?, ?, 'acme', ?, 'email', 'k', 0, 0)",
                     (approval.id, item.id, run.id))
        assert conn.execute("SELECT COUNT(*) FROM outbox").fetchone()[0] == 0


def test_outbox_writes_one_row_per_item_and_per_dedupe_key(st, db_path):
    run, item, approval = seed(st)
    other, _ = st.save_item("acme", run.id, "find_leads", "lead", "client", "other.example", {"n": 2})
    assert st.add_outbox(approval.id, item.id, "acme", run.id, "email", "cafe.example|email", {"t": ARABIC})
    # Same item again (another approval, another key): not written.
    approval2 = st.create_approval(run.id, "send", "", {})
    assert not st.add_outbox(approval2.id, item.id, "acme", run.id, "email", "different", {})
    # Same dedupe key for another item: not written.
    assert not st.add_outbox(approval2.id, other.id, "acme", run.id, "email", "cafe.example|email", {})
    # The same dedupe key for another client is a different lead.
    run_b = new_run(st, client="beta")
    item_b, _ = st.save_item("beta", run_b.id, "find_leads", "lead", "client", "cafe.example", {})
    appr_b = st.create_approval(run_b.id, "send", "", {})
    assert st.add_outbox(appr_b.id, item_b.id, "beta", run_b.id, "email", "cafe.example|email", {})
    rows = st.list_outbox(client="acme")
    assert len(rows) == 1 and rows[0].dry_run is True and rows[0].payload == {"t": ARABIC}
    assert [r.item_id for r in st.list_outbox(approval_id=approval.id)] == [item.id]
    assert len(st.list_outbox(run_id=run.id)) == 1
    # Raw inserts hit the same constraints.
    with closing(raw(db_path)) as conn, pytest.raises(sqlite3.IntegrityError, match="UNIQUE"):
        conn.execute("INSERT INTO outbox (approval_id, item_id, client, run_id, channel, dedupe_key, "
                     "created_at) VALUES (?, ?, 'acme', ?, 'email', 'x', 0)", (approval.id, item.id, run.id))
    with closing(raw(db_path)) as conn, pytest.raises(sqlite3.IntegrityError, match="UNIQUE"):
        conn.execute("INSERT INTO outbox (approval_id, item_id, client, run_id, channel, dedupe_key, "
                     "created_at) VALUES (?, ?, 'acme', ?, 'email', 'cafe.example|email', 0)",
                     (approval.id, other.id, run.id))


def test_outbox_refuses_an_unknown_item(st):
    run, _, approval = seed(st)
    with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"):
        st.add_outbox(approval.id, 9999, "acme", run.id, "email", "k", {})


def test_a_second_unfinished_run_for_one_client_and_goal_fails(st, db_path):
    first = new_run(st)
    with pytest.raises(UnfinishedRunExists) as caught:
        new_run(st)
    assert caught.value.existing_id == first.id
    # Same goal for another client, another goal for the same client: allowed.
    new_run(st, client="beta")
    other = new_run(st, goal="write_messages")
    # Every unfinished status holds the slot.
    for status in ("running", "waiting_approval", "interrupted"):
        st.update_run(first.id, status=status)
        with pytest.raises(UnfinishedRunExists):
            new_run(st)
    # The database itself enforces it, not only the Python code.
    with closing(raw(db_path)) as conn, pytest.raises(sqlite3.IntegrityError, match="UNIQUE"):
        conn.execute("INSERT INTO goal_runs (client, goal, spec_hash, status, max_steps, budget_usd, "
                     "created_at, updated_at) VALUES ('acme', 'find_leads', 'h', 'queued', 5, 1, 0, 0)")
    st.update_run(first.id, status="done", finished_at=time.time())
    second = new_run(st)
    assert second.status == "queued"
    # Reopening the finished run now collides with the new one.
    with pytest.raises(UnfinishedRunExists):
        st.update_run(first.id, status="interrupted")
    assert other.goal == "write_messages"


def test_a_bad_scope_fails(st, db_path):
    run = new_run(st)
    with pytest.raises(ValueError, match="scope"):
        st.save_item("acme", run.id, "find_leads", "lead", "global", "k", {})
    with closing(raw(db_path)) as conn, pytest.raises(sqlite3.IntegrityError, match="CHECK"):
        conn.execute("INSERT INTO goal_items (client, run_id, goal, kind, scope, item_key, created_at) "
                     "VALUES ('acme', ?, 'g', 'lead', 'global', 'k', 0)", (run.id,))


def test_bad_statuses_and_kinds_fail_in_the_database(st, db_path):
    run = new_run(st)
    with closing(raw(db_path)) as conn:
        with pytest.raises(sqlite3.IntegrityError, match="CHECK"):
            conn.execute("UPDATE goal_runs SET status = 'paused' WHERE id = ?", (run.id,))
        with pytest.raises(sqlite3.IntegrityError, match="CHECK"):
            conn.execute("INSERT INTO approvals (run_id, seq, kind, asked_at) VALUES (?, 1, 'spend', 0)",
                         (run.id,))
    with pytest.raises(ValueError):
        st.update_run(run.id, status="paused")
    with pytest.raises(ValueError):
        st.create_approval(run.id, "spend", "", {})


# ---- runs ---------------------------------------------------------------------------

def test_run_fields_are_whitelisted_and_json_decoded(st):
    run = new_run(st, upstream_run_id=None)
    assert run.inputs == {"region": "Cairo"} and run.output is None and run.steps == 0
    with pytest.raises(ValueError):
        st.update_run(run.id, steps=10)
    with pytest.raises(ValueError):
        st.update_run(run.id, cost_usd=0)
    with pytest.raises(ValueError):
        st.update_run(run.id)
    updated = st.update_run(run.id, status="not_done", reason="budget", rounds=2, budget_usd=3.5,
                            output={"leads": [1, 2]}, report={"unmet": ["count"]}, error="",
                            finished_at=123.0)
    assert updated.output == {"leads": [1, 2]} and updated.report == {"unmet": ["count"]}
    assert (updated.status, updated.reason, updated.rounds) == ("not_done", "budget", 2)
    assert updated.budget_usd == 3.5
    assert st.get_run(run.id) == updated
    assert st.get_run(9999) is None
    with pytest.raises(LookupError):
        st.update_run(9999, status="done")


def test_upstream_run_must_exist(st):
    with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"):
        new_run(st, upstream_run_id=4242)
    up = new_run(st)
    assert new_run(st, goal="write_messages", upstream_run_id=up.id).upstream_run_id == up.id


def test_list_runs_and_restart_marking(st):
    a = new_run(st)
    b = new_run(st, goal="write_messages")
    c = new_run(st, client="beta")
    d = new_run(st, goal="plan_content")
    st.update_run(b.id, status="running")
    st.update_run(c.id, status="waiting_approval")
    st.update_run(d.id, status="done")
    assert [r.id for r in st.list_runs(client="acme")] == [d.id, b.id, a.id]
    assert [r.id for r in st.list_runs(client="acme", goal="find_leads")] == [a.id]
    assert [r.id for r in st.list_runs(statuses=["running", "waiting_approval"])] == [c.id, b.id]
    assert len(st.list_runs(limit=2)) == 2
    assert st.mark_running_as_interrupted() == [a.id, b.id]
    assert st.get_run(a.id).status == "interrupted"
    assert st.get_run(c.id).status == "waiting_approval"
    assert st.get_run(d.id).status == "done"
    assert st.mark_running_as_interrupted() == []


def test_web_limits(st):
    start = time.time() - 1
    a = new_run(st)
    new_run(st, goal="write_messages")
    b = new_run(st, client="beta")
    st.add_step(a.id, "lead", "model", "m", "", cost_usd=0.25)
    st.add_step(b.id, "lead", "model", "m", "", cost_usd=0.5)
    assert st.goal_runs_since("acme", start) == 2
    assert st.goal_runs_since("beta", start) == 1
    assert st.goal_runs_since("acme", time.time() + 60) == 0
    assert st.goal_spend_since(start) == pytest.approx(0.75)
    assert st.goal_spend_since(time.time() + 60) == 0


# ---- steps ----------------------------------------------------------------------------

def test_steps_keep_the_run_totals(st):
    run = new_run(st)
    s1 = st.add_step(run.id, "lead", "model", "claude", "first call", cost_usd=0.1)
    s2 = st.add_step(run.id, "lead", "model", "summarise", "uncounted", counted=False, cost_usd=0.05)
    s3 = st.add_step(run.id, "lead", "tool", "tavily_search", "search", args={"q": ARABIC}, cost_usd=0.008)
    assert [s.seq for s in (s1, s2, s3)] == [1, 2, 3]
    assert s3.args == {"q": ARABIC} and s1.args is None
    assert s2.counted is False and s2.total_usd == pytest.approx(0.15)
    assert s3.total_usd == pytest.approx(0.158)
    after = st.get_run(run.id)
    assert after.steps == 2 and after.cost_usd == s3.total_usd
    assert st.step_totals(run.id) == (2, after.cost_usd)
    assert [s.seq for s in st.list_steps(run.id)] == [1, 2, 3]
    with pytest.raises(ValueError):
        st.add_step(run.id, "lead", "model", "m", "", cost_usd=-1)
    with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"):
        st.add_step(9999, "lead", "model", "m", "")


def test_concurrent_steps_keep_seq_and_cost_exact(st, db_path):
    run = new_run(st)
    other = new_run(st, client="beta")
    threads, per_thread = 8, 15
    costs = [0.1, 0.003, 0.0217, 0.5, 1e-7]

    def write(worker: int):
        for i in range(per_thread):
            st.add_step(run.id, f"agent{worker}", "model", "m", f"{worker}-{i}",
                        counted=(i % 3 != 0), cost_usd=costs[(worker + i) % len(costs)])
            if i % 5 == 0:
                st.add_step(other.id, "lead", "tool", "t", "", cost_usd=0.01)

    with ThreadPoolExecutor(threads) as pool:
        list(pool.map(write, range(threads)))

    steps = st.list_steps(run.id)
    assert [s.seq for s in steps] == list(range(1, threads * per_thread + 1))
    final = st.get_run(run.id)
    with closing(raw(db_path)) as conn:
        total, counted = conn.execute("SELECT SUM(cost_usd), SUM(counted) FROM goal_steps WHERE run_id = ?",
                                      (run.id,)).fetchone()
    assert final.cost_usd == total  # exact, not approximately
    assert final.steps == counted == sum(1 for s in steps if s.counted)
    assert counted < len(steps)  # the mix really had uncounted steps
    # Each step's total is the run total at the moment it was written: never decreasing.
    totals = [s.total_usd for s in steps]
    assert totals == sorted(totals) and totals[-1] == final.cost_usd
    assert [s.seq for s in st.list_steps(other.id)] == list(range(1, len(st.list_steps(other.id)) + 1))


# ---- items ------------------------------------------------------------------------------

def test_save_item_is_idempotent_and_updates_changed_data(st):
    run = new_run(st)
    lead, created = st.save_item("acme", run.id, "find_leads", "lead", "client", "cafe.example",
                                 {"name": "Café", "city": "Cairo"}, source_url="https://cafe.example")
    assert created and lead.status == "new" and lead.status_at is not None
    again, created = st.save_item("acme", run.id, "find_leads", "lead", "client", "cafe.example",
                                  {"city": "Cairo", "name": "Café"})
    assert not created and again == lead
    time.sleep(0.01)
    changed, created = st.save_item("acme", run.id, "find_leads", "lead", "client", "cafe.example",
                                    {"name": "Café", "city": "Giza"})
    assert not created and changed.id == lead.id and changed.data["city"] == "Giza"
    assert changed.created_at == lead.created_at and changed.source_url == "https://cafe.example"
    # Run scope updates the same way.
    msg, created = st.save_item("acme", run.id, "write_messages", "message", "run", "cafe.example|email",
                                {"body": "v1"}, parent_key="cafe.example")
    assert created
    msg2, created = st.save_item("acme", run.id, "write_messages", "message", "run", "cafe.example|email",
                                 {"body": "v2"})
    assert not created and msg2.id == msg.id and msg2.data == {"body": "v2"}
    assert msg2.parent_key == "cafe.example"


def test_partial_indexes_dedupe_leads_across_runs_and_allow_run_keys_in_two_runs(st, db_path):
    run1 = new_run(st)
    st.update_run(run1.id, status="done")
    run2 = new_run(st)
    lead1, c1 = st.save_item("acme", run1.id, "find_leads", "lead", "client", "cafe.example", {"n": 1})
    st.set_item_status(lead1.id, "contacted")
    lead2, c2 = st.save_item("acme", run2.id, "find_leads", "lead", "client", "cafe.example", {"n": 2})
    assert c1 and not c2 and lead2.id == lead1.id
    # A later run keeps the first run, the first created_at and the owner's status.
    assert lead2.run_id == run1.id and lead2.created_at == lead1.created_at and lead2.status == "contacted"
    assert len(st.list_items(client="acme", kind="lead")) == 1
    # Another client has its own lead with the same key.
    run_b = new_run(st, client="beta")
    _, cb = st.save_item("beta", run_b.id, "find_leads", "lead", "client", "cafe.example", {"n": 1})
    assert cb
    # The same plan-item key in two runs gives two rows.
    key = "2026-12-01|instagram"
    p1, cp1 = st.save_item("acme", run1.id, "plan_content", "plan_item", "run", key, {"a": 1})
    p2, cp2 = st.save_item("acme", run2.id, "plan_content", "plan_item", "run", key, {"a": 1})
    assert cp1 and cp2 and p1.id != p2.id
    assert st.get_item_by_key(kind="plan_item", item_key="2026-12-01|instagram", run_id=run2.id) == p2
    assert st.get_item_by_key(kind="lead", item_key="cafe.example", client="acme").id == lead1.id
    assert st.get_item_by_key(kind="lead", item_key="nope", client="acme") is None
    # The indexes hold for raw inserts too.
    with closing(raw(db_path)) as conn:
        with pytest.raises(sqlite3.IntegrityError, match="UNIQUE"):
            conn.execute("INSERT INTO goal_items (client, run_id, goal, kind, scope, item_key, created_at) "
                         "VALUES ('acme', ?, 'g', 'lead', 'client', 'cafe.example', 0)", (run2.id,))
        with pytest.raises(sqlite3.IntegrityError, match="UNIQUE"):
            conn.execute("INSERT INTO goal_items (client, run_id, goal, kind, scope, item_key, created_at) "
                         "VALUES ('acme', ?, 'g', 'plan_item', 'run', '2026-12-01|instagram', 0)", (run1.id,))


def test_list_items_filters(st):
    run = new_run(st)
    a, _ = st.save_item("acme", run.id, "g", "lead", "client", "a", {})
    b, _ = st.save_item("acme", run.id, "g", "lead", "client", "b", {})
    m, _ = st.save_item("acme", run.id, "g", "message", "run", "a|email", {}, parent_key="a")
    st.set_item_status(b.id, "replied")
    assert [i.id for i in st.list_items(client="acme", kind="lead")] == [a.id, b.id]
    assert [i.id for i in st.list_items(client="acme", kind="lead", statuses=["replied"])] == [b.id]
    assert [i.id for i in st.list_items(run_id=run.id, kind="message")] == [m.id]
    assert [i.id for i in st.list_items(client="acme", parent_key="a")] == [m.id]
    with pytest.raises(ValueError):
        st.list_items(kind="lead")
    assert st.get_item(a.id) == a and st.get_item(9999) is None


def test_tombstone_keeps_the_key_and_blocks_recreation(st):
    run = new_run(st)
    lead, _ = st.save_item("acme", run.id, "find_leads", "lead", "client", "cafe.example",
                           {"name": "Café", "email": "info@cafe.example"}, source_url="https://cafe.example")
    gone = st.tombstone_item(lead.id)
    assert gone.deleted and gone.data == {} and gone.source_url is None and gone.item_key == "cafe.example"
    again, created = st.save_item("acme", run.id, "find_leads", "lead", "client", "cafe.example",
                                  {"name": "Café", "email": "info@cafe.example"}, source_url="https://cafe.example")
    assert not created and again.deleted and again.data == {} and again.source_url is None
    with pytest.raises(ValueError, match="deleted"):
        st.set_item_status(lead.id, "new")
    with pytest.raises(ValueError):
        st.set_item_status(lead.id, "deleted")
    with pytest.raises(ValueError):
        st.save_item("acme", run.id, "g", "lead", "client", "x", {}, status="deleted")
    with pytest.raises(LookupError):
        st.tombstone_item(9999)
    with pytest.raises(LookupError):
        st.set_item_status(9999, "new")
    assert st.get_item(lead.id).deleted


# ---- approvals ------------------------------------------------------------------------------

def test_approvals_have_a_per_run_sequence_and_are_decided_once(st):
    run = new_run(st)
    other = new_run(st, client="beta")
    a1 = st.create_approval(run.id, "budget", "", {"budget": 2.0, "new_budget": 3.0})
    a2 = st.create_approval(run.id, "send", "", {"items": {"cafe.example": "hash"}})
    b1 = st.create_approval(other.id, "point", "confirm_count", {"count": 20})
    assert (a1.seq, a2.seq, b1.seq) == (1, 2, 1) and a1.status == "pending"
    assert st.pending_approval(run.id) == a1
    assert st.pending_approvals(run.id) == [a1, a2]
    assert st.decide(a1.id, True, "approve")
    assert not st.decide(a1.id, False, "no")  # the first answer stands
    decided = st.get_approval(a1.id)
    assert decided.status == "approved" and decided.reply == "approve" and decided.decided_at is not None
    assert st.pending_approval(run.id) == a2
    assert st.decide(a2.id, True, "approve cafe.example", {"keys": ["cafe.example"]})
    assert st.get_approval(a2.id).decision == {"keys": ["cafe.example"]}
    assert st.pending_approval(run.id) is None
    assert st.decide(b1.id, False, "لا")
    assert st.get_approval(b1.id).status == "refused"
    assert [a.seq for a in st.list_approvals(run.id)] == [1, 2]
    with pytest.raises(LookupError):
        st.decide(9999, True, "approve")
    assert st.get_approval(9999) is None


def test_concurrent_decisions_have_one_winner(st):
    run = new_run(st)
    approval = st.create_approval(run.id, "send", "", {})
    barrier = threading.Barrier(6)

    def answer(i: int) -> bool:
        barrier.wait()
        return st.decide(approval.id, i % 2 == 0, f"reply {i}")

    with ThreadPoolExecutor(6) as pool:
        results = list(pool.map(answer, range(6)))
    assert results.count(True) == 1
    winner = results.index(True)
    assert st.get_approval(approval.id).reply == f"reply {winner}"


# ---- profiles and Arabic -----------------------------------------------------------------

def test_profile_save_bumps_the_version(st):
    assert st.get_profile("acme") is None
    p1 = st.save_profile("acme", {"q": "a"}, {"company": "x"})
    p2 = st.save_profile("acme", {"q": "b"}, {"company": "y"})
    assert (p1.version, p2.version) == (1, 2)
    assert st.get_profile("acme") == p2 and p2.answers == {"q": "b"}


def test_arabic_round_trips_in_every_json_column(st, db_path):
    doc = {"نص": ARABIC, "list": [ARABIC, "\u200f" + ARABIC + "\u200e"], "nested": {"عنوان": ARABIC}}
    profile = st.save_profile("acme", doc, doc)
    run = st.create_run("acme", "find_leads", "h", doc, max_steps=5, budget_usd=1)
    run = st.update_run(run.id, output=doc, report=doc, reason=ARABIC, error=ARABIC)
    step = st.add_step(run.id, ARABIC, "tool", ARABIC, ARABIC, args=doc)
    item, _ = st.save_item("acme", run.id, "find_leads", "lead", "client", "قهوة.مصر", doc,
                           source_url="https://مثال.مصر/صفحة", parent_key=ARABIC)
    approval = st.create_approval(run.id, "send", ARABIC, doc)
    st.decide(approval.id, True, ARABIC, doc)
    st.add_outbox(approval.id, item.id, "acme", run.id, "email", ARABIC, doc)

    assert st.get_profile("acme").answers == doc and profile.profile == doc
    stored = st.get_run(run.id)
    assert stored.inputs == stored.output == stored.report == doc
    assert stored.reason == stored.error == ARABIC
    assert st.list_steps(run.id)[0].args == doc and step.summary == ARABIC and step.agent == ARABIC
    got = st.get_item_by_key(kind="lead", item_key="قهوة.مصر", client="acme")
    assert got.data == doc and got.source_url == "https://مثال.مصر/صفحة" and got.parent_key == ARABIC
    decided = st.get_approval(approval.id)
    assert decided.payload == doc and decided.decision == doc and decided.reply == decided.point == ARABIC
    out = st.list_outbox(client="acme")[0]
    assert out.payload == doc and out.dedupe_key == ARABIC
    # Stored as UTF-8 text, not \\u escapes, so the file is readable in any SQLite tool.
    with closing(raw(db_path)) as conn:
        text = conn.execute("SELECT data_json FROM goal_items WHERE id = ?", (item.id,)).fetchone()[0]
    assert ARABIC in text and "\\u" not in text


def test_rows_are_frozen_dataclasses(st):
    run = new_run(st)
    with pytest.raises(AttributeError):
        run.status = "done"  # type: ignore[misc]


# ---- review of M6: a conditional status, and stopping a run with its questions -------------------


def test_item_status_is_set_only_while_it_is_one_of_the_expected(st):
    _, item, _ = seed(st)
    assert item.status == "new"
    # Someone else (the owner) set a status after the caller read `new`.
    st.set_item_status(item.id, "do_not_contact")
    assert st.set_item_status_if(item.id, ("new",), "approved_dry_run") is None
    assert st.get_item(item.id).status == "do_not_contact"
    changed = st.set_item_status_if(item.id, ("new", "do_not_contact"), "new")
    assert changed is not None and changed.status == "new" and st.get_item(item.id).status == "new"
    assert st.set_item_status_if(item.id, ("new",), "approved_dry_run").status == "approved_dry_run"
    # A tombstone is never brought back, whatever the caller expects; a missing record is "not set".
    st.tombstone_item(item.id)
    assert st.set_item_status_if(item.id, ("deleted", "approved_dry_run"), "new") is None
    assert st.get_item(item.id).deleted and st.set_item_status_if(10_000, ("new",), "contacted") is None
    for bad in ("deleted", ""):
        with pytest.raises(ValueError):
            st.set_item_status_if(item.id, ("new",), bad)


def test_stopping_a_run_closes_its_unanswered_approvals_in_the_same_transaction(st, monkeypatch):
    run = new_run(st)
    st.update_run(run.id, status="running")
    answered, open_point, open_budget = st.park(run.id, ("running",), [
        ("point", "confirm", {"question": "a"}), ("point", "images", {"question": "b"}),
        ("budget", "budget", {"question": "c"})])
    assert st.decide(answered.id, True, "approve")
    other = new_run(st, goal="other")
    untouched = st.create_approval(other.id, "point", "confirm", {})

    # Not in one of the statuses: nothing is written, neither the status nor an approval.
    assert st.stop_run(run.id, ("running",), reason="stopped", reply="closed") is None
    assert st.get_run(run.id).status == "waiting_approval" and len(st.pending_approvals(run.id)) == 2

    stopped = st.stop_run(run.id, ("waiting_approval", "failed"), reason="stopped",
                          reply="closed: the run was stopped", decision={"closed": "the run was stopped"})
    assert (stopped.status, stopped.reason) == ("stopped", "stopped") and stopped.finished_at is not None
    assert st.pending_approvals(run.id) == []
    by_id = {approval.id: approval for approval in st.list_approvals(run.id)}
    assert (by_id[answered.id].status, by_id[answered.id].reply) == ("approved", "approve")
    for closed in (by_id[open_point.id], by_id[open_budget.id]):
        assert (closed.status, closed.reply, closed.decision) == (
            "refused", "closed: the run was stopped", {"closed": "the run was stopped"})
        assert closed.decided_at is not None
    # Another run's question is not this run's.
    assert st.pending_approvals(other.id) == [untouched]
    # A second stop finds a closed run; an answer that comes late does not reopen anything.
    assert st.stop_run(run.id, ("waiting_approval", "failed"), reason="stopped", reply="again") is None
    assert not st.decide(open_point.id, True, "approve")
    assert st.get_approval(open_point.id).reply == "closed: the run was stopped"

    # Both writes or neither: a failure after the run row was written takes that write back.
    third = new_run(st, goal="third")
    waiting = st.create_approval(third.id, "point", "confirm", {})

    def cannot_encode(value):
        raise RuntimeError("the decision cannot be stored")

    monkeypatch.setattr(store, "_dump", cannot_encode)
    with pytest.raises(RuntimeError, match="cannot be stored"):
        st.stop_run(third.id, ("queued",), reason="stopped", reply="closed", decision={"closed": "x"})
    monkeypatch.undo()
    assert st.get_run(third.id).status == "queued" and st.pending_approvals(third.id) == [waiting]
