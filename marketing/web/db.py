"""SQLite storage for the web app: users, login sessions, and agent runs.

One file (MARKETING_WEB_DB, default <project>/web.db). Each call opens its own
short connection, so it is safe from the server's threads and tasks.
"""

import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path

from marketing.core import settings

DB_PATH = settings.DB_PATH

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    email      TEXT NOT NULL UNIQUE COLLATE NOCASE,
    pw_hash    TEXT NOT NULL,
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS sessions (
    token      TEXT PRIMARY KEY,  -- sha256 of the cookie value, never the value itself
    user_id    INTEGER NOT NULL REFERENCES users(id),
    csrf       TEXT NOT NULL,
    expires_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS runs (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id     INTEGER NOT NULL REFERENCES users(id),
    agent       TEXT NOT NULL,
    message     TEXT NOT NULL,
    status      TEXT NOT NULL,  -- queued, running, waiting, done, failed, stopped
    reply       TEXT NOT NULL DEFAULT '',
    error       TEXT NOT NULL DEFAULT '',
    cost        REAL NOT NULL DEFAULT 0,
    created_at  REAL NOT NULL,
    finished_at REAL
);
CREATE INDEX IF NOT EXISTS runs_by_user ON runs(user_id, created_at);
"""


class Database:
    def __init__(self, path: Path = DB_PATH):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            db.executescript(SCHEMA)

    @contextmanager
    def connect(self):
        conn = sqlite3.connect(self.path, timeout=10)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
            conn.commit()
        finally:
            conn.close()

    # ---- users and sessions ----------------------------------------------

    def add_user(self, email: str, pw_hash: str) -> int:
        """Return the new user's id; sqlite3.IntegrityError if the email is taken."""
        with self.connect() as db:
            cur = db.execute("INSERT INTO users (email, pw_hash, created_at) VALUES (?, ?, ?)",
                             (email.strip(), pw_hash, time.time()))
            return cur.lastrowid

    def user_by_email(self, email: str):
        with self.connect() as db:
            return db.execute("SELECT * FROM users WHERE email = ?", (email.strip(),)).fetchone()

    def add_session(self, token: str, user_id: int, csrf: str, ttl_s: float) -> None:
        with self.connect() as db:
            db.execute("DELETE FROM sessions WHERE expires_at < ?", (time.time(),))
            db.execute("INSERT INTO sessions VALUES (?, ?, ?, ?)",
                       (token, user_id, csrf, time.time() + ttl_s))

    def session(self, token: str):
        """(session row joined with the user's email), or None if missing or expired."""
        with self.connect() as db:
            return db.execute(
                "SELECT s.token, s.user_id, s.csrf, u.email FROM sessions s "
                "JOIN users u ON u.id = s.user_id WHERE s.token = ? AND s.expires_at > ?",
                (token, time.time())).fetchone()

    def delete_session(self, token: str) -> None:
        with self.connect() as db:
            db.execute("DELETE FROM sessions WHERE token = ?", (token,))

    # ---- runs ------------------------------------------------------------

    def add_run(self, user_id: int, agent: str, message: str) -> int:
        with self.connect() as db:
            cur = db.execute(
                "INSERT INTO runs (user_id, agent, message, status, created_at) "
                "VALUES (?, ?, ?, 'queued', ?)", (user_id, agent, message, time.time()))
            return cur.lastrowid

    def update_run(self, run_id: int, **fields) -> None:
        allowed = {"status", "reply", "error", "cost", "finished_at"}
        if not fields or set(fields) - allowed:
            raise ValueError(f"bad run fields: {sorted(fields)}")
        sets = ", ".join(f"{k} = ?" for k in fields)
        with self.connect() as db:
            db.execute(f"UPDATE runs SET {sets} WHERE id = ?", (*fields.values(), run_id))

    def run(self, run_id: int, user_id: int):
        """The run, only if it belongs to `user_id`."""
        with self.connect() as db:
            return db.execute("SELECT * FROM runs WHERE id = ? AND user_id = ?",
                              (run_id, user_id)).fetchone()

    def runs_for(self, user_id: int, limit: int = 30) -> list:
        with self.connect() as db:
            return db.execute("SELECT * FROM runs WHERE user_id = ? ORDER BY id DESC LIMIT ?",
                              (user_id, limit)).fetchall()

    # Goal runs (core/store.py, table goal_runs, in this same file) count
    # toward the same limits: a goal run is a run of the account, and its
    # spend is the service's spend. A goal run belongs to an account through
    # its client name, the account's workspace "user<id>" (jobs.client_for),
    # so a goal run started from the terminal with --client user3 counts for
    # account 3 too. The table exists once a Store has opened the file; a
    # Database used alone (an older test) has none, and counts runs only.

    @staticmethod
    def _has_goal_runs(db) -> bool:
        # goal_runs and goal_steps come from the same migration file.
        return db.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'goal_runs'"
                          ).fetchone() is not None

    def runs_since(self, user_id: int, since: float) -> int:
        """Agent runs and goal runs the account started since `since`."""
        with self.connect() as db:
            count = db.execute("SELECT COUNT(*) FROM runs WHERE user_id = ? AND created_at >= ?",
                               (user_id, since)).fetchone()[0]
            if self._has_goal_runs(db):
                count += db.execute("SELECT COUNT(*) FROM goal_runs WHERE client = ? AND created_at >= ?",
                                    (f"user{int(user_id)}", since)).fetchone()[0]
            return count

    def spend_since(self, since: float) -> float:
        """Recorded cost of every account's runs since `since`: finished agent runs, and every
        goal step written since then.

        Goal spend is counted by when it was spent (`goal_steps.at`, stamped
        by Store.add_step when the step is written), not by when its run was
        created: a run created days ago and resumed today spends today, and
        counting it by `goal_runs.created_at` would leave that outside the cap.
        """
        with self.connect() as db:
            total = db.execute("SELECT COALESCE(SUM(cost), 0) FROM runs WHERE created_at >= ?",
                               (since,)).fetchone()[0]
            if self._has_goal_runs(db):
                total += db.execute("SELECT COALESCE(SUM(cost_usd), 0) FROM goal_steps WHERE at >= ?",
                                    (since,)).fetchone()[0]
            return total

    def mark_unfinished_as_stopped(self) -> int:
        """On server start: runs in memory were lost when the server stopped."""
        with self.connect() as db:
            cur = db.execute(
                "UPDATE runs SET status = 'stopped', finished_at = ?, "
                "error = 'The server restarted while this run was in progress.' "
                "WHERE status IN ('queued', 'running', 'waiting')", (time.time(),))
            return cur.rowcount
