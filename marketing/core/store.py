"""The goal store: profiles, goal runs, steps, records, approvals and the outbox.

It lives in the same SQLite file as the web app (`settings.DB_PATH`), next to
the web app's `users`, `sessions` and `runs` tables, which it never alters.

Schema changes are numbered SQL files in `core/migrations/`, applied by
`migrate()`. They are additive only; `check_additive()` refuses a file that
drops, deletes, truncates or renames, and a test runs it over every file.

Connections: one short connection per operation, opened and closed inside a
context manager, never one shared connection behind a lock. The terminal and
the web server use this file from two processes, so SQLite's own locking has
to serialise writers anyway; a connection per operation lets it do that for
threads too (the goal runner writes from `asyncio.to_thread`), keeps no
connection open between calls, and closes every handle deterministically,
which Windows needs before it can delete a temporary folder. Opening a
connection costs well under a millisecond, small next to a model call.

Every write runs in `BEGIN IMMEDIATE`, which takes the write lock at the
start: a transaction that read first and upgraded later could fail with
SQLITE_BUSY in WAL mode without waiting. `timeout` on connect is SQLite's
busy timeout, so a second writer waits instead of failing.
"""

from __future__ import annotations

import json
import re
import sqlite3
import time
from collections.abc import Iterable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from marketing.core import settings

MIGRATIONS_DIR = Path(__file__).resolve().parent / "migrations"
BUSY_TIMEOUT_S = 30.0

RUN_STATUSES = ("queued", "running", "waiting_approval", "interrupted",
                "done", "not_done", "failed", "stopped", "stale")
UNFINISHED_STATUSES = ("queued", "running", "waiting_approval", "interrupted")
SCOPES = ("client", "run")
APPROVAL_KINDS = ("budget", "send", "publish", "point")
DELETED = "deleted"

_MIGRATION_NAME = re.compile(r"^(\d{3})_([a-z0-9_]+)\.sql$")
# Statements a migration may never contain. DROP also covers ALTER ... DROP.
_FORBIDDEN = re.compile(r"\b(DROP|DELETE|TRUNCATE|RENAME)\b", re.IGNORECASE)
_TRIGGER = re.compile(r"\bCREATE\s+(?:TEMP\s+|TEMPORARY\s+)?TRIGGER\b", re.IGNORECASE)
_LINE_COMMENT = re.compile(r"--[^\n]*")
_BLOCK_COMMENT = re.compile(r"/\*.*?\*/", re.DOTALL)


class UnfinishedRunExists(Exception):
    """The client already has a queued, running, waiting or interrupted run of this goal."""

    def __init__(self, client: str, goal: str, existing_id: int | None):
        super().__init__(f"client {client!r} already has an unfinished {goal!r} run"
                         + (f" (run {existing_id})" if existing_id is not None else ""))
        self.client = client
        self.goal = goal
        self.existing_id = existing_id


# ---- migrations -------------------------------------------------------------

def strip_comments(sql: str) -> str:
    """SQL without `--` and `/* */` comments.

    Limit: the migration files put no `--` or `/*` inside a string literal;
    this does not parse strings.
    """
    return _LINE_COMMENT.sub("", _BLOCK_COMMENT.sub("", sql))


def check_additive(sql: str) -> None:
    """Raise ValueError if a migration drops, deletes, truncates or renames anything.

    Migrations are additive only (plan, section 4 and Operating Rules): the
    database holds the owner's leads and the web app's accounts. Comments are
    ignored so a migration can explain itself in plain words.
    """
    found = sorted({m.group(1).upper() for m in _FORBIDDEN.finditer(strip_comments(sql))})
    if found:
        raise ValueError(f"migration is not additive: contains {', '.join(found)}")


def split_statements(sql: str) -> list[str]:
    """Split a migration file into single statements.

    `executescript` would do this, but it COMMITs any open transaction first,
    so a migration could no longer be applied together with its
    `schema_migrations` row. Statements end at `;`; `sqlite3.complete_statement`
    keeps a `;` inside a string literal from ending one. A trigger body has
    `;` inside BEGIN ... END, which this split would break, so triggers are
    refused: no migration uses one.
    """
    text = strip_comments(sql)
    if _TRIGGER.search(text):
        raise ValueError("migrations may not create triggers (the statement splitter does not handle them)")
    statements: list[str] = []
    current = ""
    for piece in text.split(";"):
        current += piece + ";"
        if sqlite3.complete_statement(current):
            if current.strip(" \t\r\n;"):
                statements.append(current.strip())
            current = ""
    if current.strip(" \t\r\n;"):
        raise ValueError(f"incomplete SQL statement at the end of a migration: {current.strip()[:80]!r}")
    return statements


def migration_files(folder: Path = MIGRATIONS_DIR) -> list[tuple[int, str, Path]]:
    """(version, name, path) of every migration, in order; versions must be 1, 2, 3 ..."""
    found: list[tuple[int, str, Path]] = []
    for path in sorted(folder.glob("*.sql")):
        match = _MIGRATION_NAME.match(path.name)
        if not match:
            raise ValueError(f"migration file name must be NNN_name.sql: {path.name}")
        found.append((int(match.group(1)), match.group(2), path))
    versions = [version for version, _, _ in found]
    if versions != list(range(1, len(found) + 1)):
        raise ValueError(f"migration versions must be 1..n without gaps: {versions}")
    return found


def _connect(path: Path) -> sqlite3.Connection:
    # isolation_level=None: no implicit transactions; this module issues
    # BEGIN IMMEDIATE / COMMIT itself. timeout is the busy timeout.
    conn = sqlite3.connect(path, timeout=BUSY_TIMEOUT_S, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")  # per connection; cannot change inside a transaction
    return conn


def _set_wal(conn: sqlite3.Connection) -> None:
    """Switch the database to WAL, waiting while another connection holds it.

    Changing the journal mode needs the file to itself, and SQLite does not
    always call the busy handler for this statement: when a second process is
    inside its migration transaction, the pragma can fail at once with
    "database is locked" instead of waiting (seen as a rare failure when two
    stores opened one new file together). So the wait is done here. A file
    that is already in WAL mode is left alone, which is every open after the
    first and needs no lock at all.
    """
    deadline = time.monotonic() + BUSY_TIMEOUT_S
    while True:
        try:
            if conn.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal":
                return
            conn.execute("PRAGMA journal_mode = WAL")
            return
        except sqlite3.OperationalError as error:
            if "locked" not in str(error).lower() or time.monotonic() >= deadline:
                raise
            time.sleep(0.02)


def migrate(path: Path, folder: Path = MIGRATIONS_DIR) -> list[int]:
    """Apply the migrations the database at `path` does not have yet; return their versions.

    WAL is set first, outside any transaction (SQLite ignores a journal mode
    change inside one); it lets readers go on while a writer writes, which
    the terminal and the web server need. Then every pending migration is
    applied statement by statement inside ONE `BEGIN IMMEDIATE`, each with its
    `schema_migrations` row. The applied versions are read inside that
    transaction, so a second process that arrives meanwhile waits on the lock
    and then finds nothing to do. Works on an empty file, on a file that
    holds only the web app's tables, and on one already migrated.
    """
    files = migration_files(folder)
    scripts = []
    for version, name, file in files:
        sql = file.read_text(encoding="utf-8")
        check_additive(sql)
        scripts.append((version, name, split_statements(sql)))

    conn = _connect(path)
    try:
        _set_wal(conn)
        conn.execute("BEGIN IMMEDIATE")
        try:
            has_marker = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'schema_migrations'"
            ).fetchone() is not None
            applied = ({row[0] for row in conn.execute("SELECT version FROM schema_migrations")}
                       if has_marker else set())
            done: list[int] = []
            for version, name, statements in scripts:
                if version in applied:
                    continue
                for statement in statements:
                    conn.execute(statement)
                conn.execute("INSERT INTO schema_migrations (version, name, applied_at) VALUES (?, ?, ?)",
                             (version, name, time.time()))
                done.append(version)
        except BaseException:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
        conn.execute("COMMIT")
        return done
    finally:
        conn.close()


# ---- rows -------------------------------------------------------------------

def _dump(value: Any) -> str:
    # ensure_ascii=False stores Arabic as written; sort_keys makes equal dicts
    # equal text.
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def _dump_shown(value: Any) -> str:
    # What the owner is shown (an approval's payload, an outbox row's) keeps
    # the order it was built in: an address before a subject before a body,
    # as the goal's payload function wrote it. Nothing compares these
    # columns as text, and what is approved is identified by a hash over
    # canonical JSON (goals/outbox.item_hash), which does not read the order.
    return json.dumps(value, ensure_ascii=False)


def _load(text: str | None) -> Any:
    return None if text is None else json.loads(text)


@dataclass(frozen=True)
class Profile:
    client: str
    answers: dict[str, Any]
    profile: dict[str, Any]
    version: int
    updated_at: float

    @classmethod
    def from_row(cls, row: sqlite3.Row) -> Profile:
        return cls(client=row["client"], answers=_load(row["answers_json"]),
                   profile=_load(row["profile_json"]), version=row["version"],
                   updated_at=row["updated_at"])


@dataclass(frozen=True)
class Run:
    id: int
    client: str
    goal: str
    spec_hash: str
    inputs: dict[str, Any]
    status: str
    reason: str
    upstream_run_id: int | None
    rounds: int
    steps: int
    max_steps: int
    cost_usd: float
    budget_usd: float
    output: Any
    report: Any
    error: str
    created_at: float
    updated_at: float
    finished_at: float | None

    @property
    def unfinished(self) -> bool:
        return self.status in UNFINISHED_STATUSES

    @classmethod
    def from_row(cls, row: sqlite3.Row) -> Run:
        return cls(id=row["id"], client=row["client"], goal=row["goal"], spec_hash=row["spec_hash"],
                   inputs=_load(row["inputs_json"]), status=row["status"], reason=row["reason"],
                   upstream_run_id=row["upstream_run_id"], rounds=row["rounds"], steps=row["steps"],
                   max_steps=row["max_steps"], cost_usd=row["cost_usd"], budget_usd=row["budget_usd"],
                   output=_load(row["output_json"]), report=_load(row["report_json"]),
                   error=row["error"], created_at=row["created_at"], updated_at=row["updated_at"],
                   finished_at=row["finished_at"])


@dataclass(frozen=True)
class Step:
    id: int
    run_id: int
    seq: int
    at: float
    agent: str
    kind: str
    name: str
    summary: str
    args: Any
    counted: bool
    cost_usd: float
    total_usd: float

    @classmethod
    def from_row(cls, row: sqlite3.Row) -> Step:
        return cls(id=row["id"], run_id=row["run_id"], seq=row["seq"], at=row["at"], agent=row["agent"],
                   kind=row["kind"], name=row["name"], summary=row["summary"], args=_load(row["args_json"]),
                   counted=bool(row["counted"]), cost_usd=row["cost_usd"], total_usd=row["total_usd"])


@dataclass(frozen=True)
class Item:
    id: int
    client: str
    run_id: int
    goal: str
    kind: str
    scope: str
    item_key: str
    parent_key: str | None
    supersedes: int | None
    data: dict[str, Any]
    source_url: str | None
    status: str
    status_at: float | None
    created_at: float

    @property
    def deleted(self) -> bool:
        """A tombstone: the owner deleted it; its key stays so it is never collected again."""
        return self.status == DELETED

    @classmethod
    def from_row(cls, row: sqlite3.Row) -> Item:
        return cls(id=row["id"], client=row["client"], run_id=row["run_id"], goal=row["goal"],
                   kind=row["kind"], scope=row["scope"], item_key=row["item_key"],
                   parent_key=row["parent_key"], supersedes=row["supersedes"],
                   data=_load(row["data_json"]), source_url=row["source_url"], status=row["status"],
                   status_at=row["status_at"], created_at=row["created_at"])


@dataclass(frozen=True)
class Approval:
    id: int
    run_id: int
    seq: int
    kind: str
    point: str
    payload: dict[str, Any]
    status: str
    reply: str
    decision: Any
    asked_at: float
    decided_at: float | None

    @classmethod
    def from_row(cls, row: sqlite3.Row) -> Approval:
        return cls(id=row["id"], run_id=row["run_id"], seq=row["seq"], kind=row["kind"],
                   point=row["point"], payload=_load(row["payload_json"]), status=row["status"],
                   reply=row["reply"], decision=_load(row["decision_json"]), asked_at=row["asked_at"],
                   decided_at=row["decided_at"])


@dataclass(frozen=True)
class OutboxRow:
    id: int
    approval_id: int
    item_id: int
    client: str
    run_id: int
    channel: str
    dedupe_key: str
    payload: dict[str, Any]
    dry_run: bool
    created_at: float

    @classmethod
    def from_row(cls, row: sqlite3.Row) -> OutboxRow:
        return cls(id=row["id"], approval_id=row["approval_id"], item_id=row["item_id"],
                   client=row["client"], run_id=row["run_id"], channel=row["channel"],
                   dedupe_key=row["dedupe_key"], payload=_load(row["payload_json"]),
                   dry_run=bool(row["dry_run"]), created_at=row["created_at"])


def _in(column: str, values: Iterable[str]) -> tuple[str, list[str]]:
    values = list(values)
    if not values:
        raise ValueError(f"empty filter for {column}")
    return f"{column} IN ({', '.join('?' for _ in values)})", values


# ---- the store ----------------------------------------------------------------

class Store:
    """Typed access to the goal tables. Safe from several threads and processes at once."""

    # Fields a caller may set on a run. steps and cost_usd are written only
    # by add_step, so they always agree with the step rows.
    RUN_FIELDS = frozenset({"status", "reason", "rounds", "budget_usd", "output", "report",
                            "error", "finished_at"})
    _JSON_RUN_FIELDS = frozenset({"output", "report"})

    def __init__(self, path: Path | str | None = None):
        # Read at call time, so a test that points settings.DB_PATH elsewhere is honoured.
        self.path = Path(path) if path is not None else settings.DB_PATH
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.applied = migrate(self.path)

    @contextmanager
    def _read(self) -> Iterator[sqlite3.Connection]:
        conn = _connect(self.path)
        try:
            yield conn
        finally:
            conn.close()

    @contextmanager
    def _write(self) -> Iterator[sqlite3.Connection]:
        conn = _connect(self.path)
        try:
            conn.execute("BEGIN IMMEDIATE")
            try:
                yield conn
            except BaseException:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise
            conn.execute("COMMIT")
        finally:
            conn.close()

    # ---- profiles -------------------------------------------------------------

    def save_profile(self, client: str, answers: dict[str, Any], profile: dict[str, Any]) -> Profile:
        """Store the intake answers and the profile built from them; each save bumps `version`."""
        with self._write() as db:
            row = db.execute(
                "INSERT INTO business_profiles (client, answers_json, profile_json, version, updated_at) "
                "VALUES (?, ?, ?, 1, ?) ON CONFLICT (client) DO UPDATE SET "
                "answers_json = excluded.answers_json, profile_json = excluded.profile_json, "
                "version = business_profiles.version + 1, updated_at = excluded.updated_at "
                "RETURNING *", (client, _dump(answers), _dump(profile), time.time())).fetchone()
            return Profile.from_row(row)

    def get_profile(self, client: str) -> Profile | None:
        with self._read() as db:
            row = db.execute("SELECT * FROM business_profiles WHERE client = ?", (client,)).fetchone()
        return Profile.from_row(row) if row else None

    # ---- runs -----------------------------------------------------------------

    def create_run(self, client: str, goal: str, spec_hash: str, inputs: dict[str, Any], *,
                   max_steps: int, budget_usd: float, upstream_run_id: int | None = None) -> Run:
        """A new queued run. UnfinishedRunExists if the client has one of this goal already."""
        now = time.time()
        try:
            with self._write() as db:
                row = db.execute(
                    "INSERT INTO goal_runs (client, goal, spec_hash, inputs_json, status, upstream_run_id, "
                    "max_steps, budget_usd, created_at, updated_at) "
                    "VALUES (?, ?, ?, ?, 'queued', ?, ?, ?, ?, ?) RETURNING *",
                    (client, goal, spec_hash, _dump(inputs), upstream_run_id, max_steps, budget_usd,
                     now, now)).fetchone()
                return Run.from_row(row)
        except sqlite3.IntegrityError as exc:
            if "goal_runs.client, goal_runs.goal" not in str(exc):
                raise
            raise UnfinishedRunExists(client, goal, self._unfinished_id(client, goal)) from exc

    def _unfinished_id(self, client: str, goal: str) -> int | None:
        where, values = _in("status", UNFINISHED_STATUSES)
        with self._read() as db:
            row = db.execute(f"SELECT id FROM goal_runs WHERE client = ? AND goal = ? AND {where}",
                             (client, goal, *values)).fetchone()
        return row[0] if row else None

    def get_run(self, run_id: int) -> Run | None:
        with self._read() as db:
            row = db.execute("SELECT * FROM goal_runs WHERE id = ?", (run_id,)).fetchone()
        return Run.from_row(row) if row else None

    def update_run(self, run_id: int, **fields: Any) -> Run:
        """Set named fields (RUN_FIELDS only); `output` and `report` are stored as JSON.

        Moving a run back to an unfinished status while another run of the
        same goal is unfinished raises UnfinishedRunExists.
        """
        if not fields or set(fields) - self.RUN_FIELDS:
            raise ValueError(f"bad run fields: {sorted(fields)}")
        if "status" in fields and fields["status"] not in RUN_STATUSES:
            raise ValueError(f"bad run status: {fields['status']!r}")
        values = [_dump(v) if k in self._JSON_RUN_FIELDS else v for k, v in fields.items()]
        sets = ", ".join(f"{k}_json = ?" if k in self._JSON_RUN_FIELDS else f"{k} = ?" for k in fields)
        try:
            with self._write() as db:
                row = db.execute(f"UPDATE goal_runs SET {sets}, updated_at = ? WHERE id = ? RETURNING *",
                                 (*values, time.time(), run_id)).fetchone()
        except sqlite3.IntegrityError as exc:
            if "goal_runs.client, goal_runs.goal" not in str(exc):
                raise
            run = self.get_run(run_id)
            assert run is not None
            existing = self._unfinished_id(run.client, run.goal)
            raise UnfinishedRunExists(run.client, run.goal, existing) from exc
        if row is None:
            raise LookupError(f"no goal run {run_id}")
        return Run.from_row(row)

    def update_run_if(self, run_id: int, statuses: Iterable[str], **fields: Any) -> Run | None:
        """`update_run`, but only while the run's status is one of `statuses`.

        Returns the updated run, or None when the status was another one (the
        row is then left as it is). Check and write are one statement, so two
        writers cannot both win: a runner that finishes a segment must not
        overwrite the `stopped` another process wrote meanwhile, and two
        `stop` calls must not both report that they stopped the run.
        """
        if not fields or set(fields) - self.RUN_FIELDS:
            raise ValueError(f"bad run fields: {sorted(fields)}")
        if "status" in fields and fields["status"] not in RUN_STATUSES:
            raise ValueError(f"bad run status: {fields['status']!r}")
        clause, wanted = _in("status", statuses)
        values = [_dump(v) if k in self._JSON_RUN_FIELDS else v for k, v in fields.items()]
        sets = ", ".join(f"{k}_json = ?" if k in self._JSON_RUN_FIELDS else f"{k} = ?" for k in fields)
        try:
            with self._write() as db:
                row = db.execute(
                    f"UPDATE goal_runs SET {sets}, updated_at = ? WHERE id = ? AND {clause} RETURNING *",
                    (*values, time.time(), run_id, *wanted)).fetchone()
        except sqlite3.IntegrityError as exc:
            if "goal_runs.client, goal_runs.goal" not in str(exc):
                raise
            run = self.get_run(run_id)
            assert run is not None
            existing = self._unfinished_id(run.client, run.goal)
            raise UnfinishedRunExists(run.client, run.goal, existing) from exc
        return Run.from_row(row) if row else None

    def park(self, run_id: int, statuses: Iterable[str],
             approvals: Sequence[tuple[str, str, dict[str, Any]]]) -> list[Approval] | None:
        """Ask the owner and park the run, in one transaction.

        approvals: (kind, point, payload) of each question, in order. While
        the run's status is one of `statuses`, every question becomes a
        pending `approvals` row and the run becomes `waiting_approval`
        (reason and error cleared, `finished_at` NULL). Returns the new rows,
        or None when the status was another one (then nothing is written).

        One transaction because the two writes are one fact. Written apart, a
        crash between them leaves a question on a run that is not waiting
        for it (it could not be answered, and the continuation asked a
        second time), or a waiting run with no question at all. If the
        status change breaks the one-unfinished-run index (a finished run is
        parked again while another run of the goal is unfinished),
        UnfinishedRunExists is raised and the questions are rolled back.
        """
        if not approvals:
            raise ValueError("park needs at least one approval")
        for kind, _point, _payload in approvals:
            if kind not in APPROVAL_KINDS:
                raise ValueError(f"bad approval kind: {kind!r}")
        clause, wanted = _in("status", statuses)
        now = time.time()
        created: list[Approval] = []
        try:
            with self._write() as db:
                if db.execute(f"SELECT 1 FROM goal_runs WHERE id = ? AND {clause}",
                              (run_id, *wanted)).fetchone() is None:
                    return None
                seq = db.execute("SELECT COALESCE(MAX(seq), 0) FROM approvals WHERE run_id = ?",
                                 (run_id,)).fetchone()[0]
                for offset, (kind, point, payload) in enumerate(approvals, start=1):
                    row = db.execute(
                        "INSERT INTO approvals (run_id, seq, kind, point, payload_json, asked_at) "
                        "VALUES (?, ?, ?, ?, ?, ?) RETURNING *",
                        (run_id, seq + offset, kind, point, _dump_shown(payload), now)).fetchone()
                    created.append(Approval.from_row(row))
                db.execute("UPDATE goal_runs SET status = 'waiting_approval', reason = '', error = '', "
                           "finished_at = NULL, updated_at = ? WHERE id = ?", (now, run_id))
        except sqlite3.IntegrityError as exc:
            if "goal_runs.client, goal_runs.goal" not in str(exc):
                raise
            run = self.get_run(run_id)
            assert run is not None
            existing = self._unfinished_id(run.client, run.goal)
            raise UnfinishedRunExists(run.client, run.goal, existing) from exc
        return created

    def stop_run(self, run_id: int, statuses: Iterable[str], *, reason: str, reply: str,
                 decision: Any = None) -> Run | None:
        """End a run as `stopped` and close its unanswered approvals, in one transaction.

        While the run's status is one of `statuses`: the run becomes
        `stopped` (with `reason`, `finished_at` now) and every pending
        approval of it becomes `refused` with `reply` and `decision`.
        Returns the run, or None when the status was another one (then
        nothing is written).

        One transaction because a stopped run cannot be answered: a question
        left pending next to it would be listed by every surface and refused
        by `answer`. An answer arriving at the same moment either lands
        first (and stands) or finds the approval closed; never both.
        """
        clause, wanted = _in("status", statuses)
        now = time.time()
        with self._write() as db:
            row = db.execute(
                f"UPDATE goal_runs SET status = 'stopped', reason = ?, finished_at = ?, updated_at = ? "
                f"WHERE id = ? AND {clause} RETURNING *", (reason, now, now, run_id, *wanted)).fetchone()
            if row is None:
                return None
            db.execute("UPDATE approvals SET status = 'refused', reply = ?, decision_json = ?, "
                       "decided_at = ? WHERE run_id = ? AND status = 'pending'",
                       (reply, None if decision is None else _dump(decision), now, run_id))
        return Run.from_row(row)

    def list_runs(self, *, client: str | None = None, goal: str | None = None,
                  statuses: Iterable[str] | None = None, limit: int | None = None) -> list[Run]:
        """Newest first."""
        where: list[str] = []
        args: list[Any] = []
        if client is not None:
            where.append("client = ?")
            args.append(client)
        if goal is not None:
            where.append("goal = ?")
            args.append(goal)
        if statuses is not None:
            clause, values = _in("status", statuses)
            where.append(clause)
            args += values
        sql = "SELECT * FROM goal_runs" + (" WHERE " + " AND ".join(where) if where else "")
        sql += " ORDER BY id DESC"
        if limit is not None:
            sql += " LIMIT ?"
            args.append(limit)
        with self._read() as db:
            return [Run.from_row(row) for row in db.execute(sql, args)]

    def mark_running_as_interrupted(self) -> list[int]:
        """On start: queued and running runs belonged to a process that is gone.

        They become `interrupted` (still unfinished, so they can be continued
        or stopped); runs waiting for approval keep waiting, since their
        state is the approval row. Returns the ids changed.
        """
        with self._write() as db:
            rows = db.execute("UPDATE goal_runs SET status = 'interrupted', updated_at = ? "
                              "WHERE status IN ('queued', 'running') RETURNING id", (time.time(),)).fetchall()
        return sorted(row[0] for row in rows)

    def goal_runs_since(self, client: str, since: float) -> int:
        with self._read() as db:
            row = db.execute("SELECT COUNT(*) FROM goal_runs WHERE client = ? AND created_at >= ?",
                             (client, since)).fetchone()
        return int(row[0])

    def goal_spend_since(self, since: float) -> float:
        """Recorded cost of every client's goal runs created since `since`."""
        with self._read() as db:
            row = db.execute("SELECT COALESCE(SUM(cost_usd), 0) FROM goal_runs WHERE created_at >= ?",
                             (since,)).fetchone()
        return float(row[0])

    # ---- steps ----------------------------------------------------------------

    def add_step(self, run_id: int, agent: str, kind: str, name: str, summary: str, *,
                 args: Any = None, counted: bool = True, cost_usd: float = 0.0) -> Step:
        """Append a step to a run, in one transaction.

        Assigns the next `seq`, then sets `goal_runs.cost_usd` to the SUM of
        the run's step costs and `goal_runs.steps` to the number of counted
        steps, and writes that cost as the step's `total_usd`. Recomputing
        from the rows (instead of adding to the stored total) keeps
        `cost_usd == SUM(goal_steps.cost_usd)` exact: SQLite's SUM uses
        compensated summation, which a running float total would not match.
        """
        if cost_usd < 0:
            raise ValueError("a step cannot cost less than zero")
        now = time.time()
        with self._write() as db:
            seq = db.execute("SELECT COALESCE(MAX(seq), 0) + 1 FROM goal_steps WHERE run_id = ?",
                             (run_id,)).fetchone()[0]
            step_id = db.execute(
                "INSERT INTO goal_steps (run_id, seq, at, agent, kind, name, summary, args_json, counted, "
                "cost_usd) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?) RETURNING id",
                (run_id, seq, now, agent, kind, name, summary, None if args is None else _dump(args),
                 int(counted), cost_usd)).fetchone()[0]
            db.execute(
                "UPDATE goal_runs SET "
                "cost_usd = (SELECT COALESCE(SUM(cost_usd), 0) FROM goal_steps WHERE run_id = ?), "
                "steps = (SELECT COUNT(*) FROM goal_steps WHERE run_id = ? AND counted = 1), "
                "updated_at = ? WHERE id = ?", (run_id, run_id, now, run_id))
            row = db.execute(
                "UPDATE goal_steps SET total_usd = (SELECT cost_usd FROM goal_runs WHERE id = ?) "
                "WHERE id = ? RETURNING *", (run_id, step_id)).fetchone()
            return Step.from_row(row)

    def list_steps(self, run_id: int) -> list[Step]:
        with self._read() as db:
            return [Step.from_row(row) for row in
                    db.execute("SELECT * FROM goal_steps WHERE run_id = ? ORDER BY seq", (run_id,))]

    def step_totals(self, run_id: int) -> tuple[int, float]:
        """(counted steps, total cost) of a run, from the step rows."""
        with self._read() as db:
            row = db.execute("SELECT COALESCE(SUM(counted), 0), COALESCE(SUM(cost_usd), 0) "
                             "FROM goal_steps WHERE run_id = ?", (run_id,)).fetchone()
        return int(row[0]), float(row[1])

    # ---- items ----------------------------------------------------------------

    def save_item(self, client: str, run_id: int, goal: str, kind: str, scope: str, item_key: str,
                  data: dict[str, Any], *, source_url: str | None = None, parent_key: str | None = None,
                  status: str = "new", supersedes: int | None = None) -> tuple[Item, bool]:
        """Store one record by its key; return (row, created).

        Same key and same data: the stored row, created=False ("saved" again).
        Same key, different data: data is updated (source_url, parent_key and
        supersedes too when given); `created_at`, `run_id` and `status` stay,
        so a lead keeps its first collection time and its owner-set status.
        A tombstoned row (`item.deleted`) is returned unchanged: a deleted
        lead is never collected again.
        """
        if scope not in SCOPES:
            raise ValueError(f"bad item scope: {scope!r}")
        if status == DELETED:
            raise ValueError("use tombstone_item to delete a record")
        # The upsert repeats the partial index's WHERE: SQLite matches an
        # ON CONFLICT target to a partial index only when it does.
        if scope == "client":
            target, match = "(client, kind, item_key) WHERE scope = 'client'", "client = ?"
            match_arg: Any = client
        else:
            target, match = "(run_id, kind, item_key) WHERE scope = 'run'", "run_id = ?"
            match_arg = run_id
        now = time.time()
        encoded = _dump(data)
        with self._write() as db:
            created = db.execute(
                "INSERT INTO goal_items (client, run_id, goal, kind, scope, item_key, parent_key, "
                "supersedes, data_json, source_url, status, status_at, created_at) "
                f"VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT {target} DO NOTHING RETURNING *",
                (client, run_id, goal, kind, scope, item_key, parent_key, supersedes, encoded, source_url,
                 status, now, now)).fetchone()
            if created is not None:
                return Item.from_row(created), True
            row = db.execute(f"SELECT * FROM goal_items WHERE {match} AND kind = ? AND item_key = ? "
                             "AND scope = ?", (match_arg, kind, item_key, scope)).fetchone()
            existing = Item.from_row(row)
            if existing.deleted or existing.data == _load(encoded):
                return existing, False
            row = db.execute(
                "UPDATE goal_items SET data_json = ?, source_url = COALESCE(?, source_url), "
                "parent_key = COALESCE(?, parent_key), supersedes = COALESCE(?, supersedes) "
                "WHERE id = ? RETURNING *",
                (encoded, source_url, parent_key, supersedes, existing.id)).fetchone()
            return Item.from_row(row), False

    def get_item(self, item_id: int) -> Item | None:
        with self._read() as db:
            row = db.execute("SELECT * FROM goal_items WHERE id = ?", (item_id,)).fetchone()
        return Item.from_row(row) if row else None

    def get_item_by_key(self, *, kind: str, item_key: str, client: str | None = None,
                        run_id: int | None = None) -> Item | None:
        """A client-scope record by (client, kind, key), or a run-scope one by (run_id, kind, key)."""
        if (client is None) == (run_id is None):
            raise ValueError("give exactly one of client (client scope) or run_id (run scope)")
        with self._read() as db:
            if client is not None:
                row = db.execute("SELECT * FROM goal_items WHERE scope = 'client' AND client = ? "
                                 "AND kind = ? AND item_key = ?", (client, kind, item_key)).fetchone()
            else:
                row = db.execute("SELECT * FROM goal_items WHERE scope = 'run' AND run_id = ? AND kind = ? "
                                 "AND item_key = ?", (run_id, kind, item_key)).fetchone()
        return Item.from_row(row) if row else None

    def list_items(self, *, client: str | None = None, kind: str | None = None, run_id: int | None = None,
                   statuses: Iterable[str] | None = None, parent_key: str | None = None) -> list[Item]:
        """Oldest first. Needs `client` or `run_id`, so one client never lists another's records."""
        if client is None and run_id is None:
            raise ValueError("list_items needs a client or a run_id")
        where: list[str] = []
        args: list[Any] = []
        for column, value in (("client", client), ("kind", kind), ("run_id", run_id),
                              ("parent_key", parent_key)):
            if value is not None:
                where.append(f"{column} = ?")
                args.append(value)
        if statuses is not None:
            clause, values = _in("status", statuses)
            where.append(clause)
            args += values
        with self._read() as db:
            return [Item.from_row(row) for row in
                    db.execute(f"SELECT * FROM goal_items WHERE {' AND '.join(where)} ORDER BY id", args)]

    def set_item_status(self, item_id: int, status: str) -> Item:
        """Set a record's status and `status_at`. A tombstone cannot be brought back."""
        if status == DELETED:
            raise ValueError("use tombstone_item to delete a record")
        if not status:
            raise ValueError("empty item status")
        with self._write() as db:
            row = db.execute("UPDATE goal_items SET status = ?, status_at = ? WHERE id = ? AND status <> ? "
                             "RETURNING *", (status, time.time(), item_id, DELETED)).fetchone()
            if row is None:
                exists = db.execute("SELECT 1 FROM goal_items WHERE id = ?", (item_id,)).fetchone()
                if exists:
                    raise ValueError(f"item {item_id} is deleted")
                raise LookupError(f"no item {item_id}")
        return Item.from_row(row)

    def set_item_status_if(self, item_id: int, statuses: Iterable[str], status: str) -> Item | None:
        """`set_item_status`, but only while the record's status is one of `statuses`.

        Returns the updated record, or None when the status was another one
        (the row is then left as it is). Check and write are one statement:
        code that sets a status because of what it read a moment ago (a
        delivery marking its lead `approved_dry_run` while the lead is still
        `new`) must not overwrite the `do_not_contact` the owner set in
        between.
        """
        if status == DELETED:
            raise ValueError("use tombstone_item to delete a record")
        if not status:
            raise ValueError("empty item status")
        clause, wanted = _in("status", [s for s in statuses if s != DELETED])
        with self._write() as db:
            row = db.execute(f"UPDATE goal_items SET status = ?, status_at = ? WHERE id = ? AND {clause} "
                             "RETURNING *", (status, time.time(), item_id, *wanted)).fetchone()
        return Item.from_row(row) if row else None

    def tombstone_item(self, item_id: int) -> Item:
        """Delete a record's content, keep its key: data becomes {}, source_url NULL, status `deleted`.

        The key stays so the same lead is never collected again; the row is
        kept rather than removed because the migrations and the store never
        remove rows.
        """
        with self._write() as db:
            row = db.execute("UPDATE goal_items SET data_json = '{}', source_url = NULL, status = ?, "
                             "status_at = ? WHERE id = ? RETURNING *",
                             (DELETED, time.time(), item_id)).fetchone()
        if row is None:
            raise LookupError(f"no item {item_id}")
        return Item.from_row(row)

    # ---- approvals ------------------------------------------------------------

    def create_approval(self, run_id: int, kind: str, point: str, payload: dict[str, Any]) -> Approval:
        """A pending question for the owner, with the run's next `seq`."""
        if kind not in APPROVAL_KINDS:
            raise ValueError(f"bad approval kind: {kind!r}")
        with self._write() as db:
            seq = db.execute("SELECT COALESCE(MAX(seq), 0) + 1 FROM approvals WHERE run_id = ?",
                             (run_id,)).fetchone()[0]
            row = db.execute("INSERT INTO approvals (run_id, seq, kind, point, payload_json, asked_at) "
                             "VALUES (?, ?, ?, ?, ?, ?) RETURNING *",
                             (run_id, seq, kind, point, _dump_shown(payload), time.time())).fetchone()
            return Approval.from_row(row)

    def get_approval(self, approval_id: int) -> Approval | None:
        with self._read() as db:
            row = db.execute("SELECT * FROM approvals WHERE id = ?", (approval_id,)).fetchone()
        return Approval.from_row(row) if row else None

    def decide(self, approval_id: int, approved: bool, reply: str, decision: Any = None) -> bool:
        """Answer a pending approval. True if this call decided it, False if it was already decided.

        The first answer stands: the UPDATE only matches a `pending` row, so
        two answers arriving together (terminal and web) cannot both win.
        """
        status = "approved" if approved else "refused"
        with self._write() as db:
            row = db.execute("UPDATE approvals SET status = ?, reply = ?, decision_json = ?, decided_at = ? "
                             "WHERE id = ? AND status = 'pending' RETURNING id",
                             (status, reply, None if decision is None else _dump(decision), time.time(),
                              approval_id)).fetchone()
            if row is None and db.execute("SELECT 1 FROM approvals WHERE id = ?",
                                          (approval_id,)).fetchone() is None:
                raise LookupError(f"no approval {approval_id}")
        return row is not None

    def pending_approvals(self, run_id: int) -> list[Approval]:
        """The run's undecided approvals, oldest first (a deliver phase may ask one per channel)."""
        return [a for a in self.list_approvals(run_id) if a.status == "pending"]

    def pending_approval(self, run_id: int) -> Approval | None:
        """The run's oldest undecided approval, or None."""
        pending = self.pending_approvals(run_id)
        return pending[0] if pending else None

    def list_approvals(self, run_id: int) -> list[Approval]:
        with self._read() as db:
            return [Approval.from_row(row) for row in
                    db.execute("SELECT * FROM approvals WHERE run_id = ? ORDER BY seq", (run_id,))]

    # ---- outbox ---------------------------------------------------------------

    def add_outbox(self, approval_id: int, item_id: int, client: str, run_id: int, channel: str,
                   dedupe_key: str, payload: dict[str, Any]) -> bool:
        """Record one dry-run send. False if the item, or the client's dedupe key, already has a row.

        `ON CONFLICT DO NOTHING` rather than `INSERT OR IGNORE`: both skip a
        row that breaks a UNIQUE constraint, but OR IGNORE would also skip,
        silently, a row that breaks a CHECK or NOT NULL constraint, such as
        `dry_run = 1`. Those must fail loudly.
        """
        with self._write() as db:
            row = db.execute(
                "INSERT INTO outbox (approval_id, item_id, client, run_id, channel, dedupe_key, "
                "payload_json, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT DO NOTHING RETURNING id",
                (approval_id, item_id, client, run_id, channel, dedupe_key, _dump_shown(payload),
                 time.time())).fetchone()
        return row is not None

    def list_outbox(self, *, client: str | None = None, run_id: int | None = None,
                    approval_id: int | None = None) -> list[OutboxRow]:
        """Oldest first. Needs at least one filter."""
        where: list[str] = []
        args: list[Any] = []
        for column, value in (("client", client), ("run_id", run_id), ("approval_id", approval_id)):
            if value is not None:
                where.append(f"{column} = ?")
                args.append(value)
        if not where:
            raise ValueError("list_outbox needs a client, a run_id or an approval_id")
        with self._read() as db:
            return [OutboxRow.from_row(row) for row in
                    db.execute(f"SELECT * FROM outbox WHERE {' AND '.join(where)} ORDER BY id", args)]
