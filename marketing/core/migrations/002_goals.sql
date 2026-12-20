-- The goals platform (docs/goals-platform-plan.md, section 4). Additive only:
-- the web app's users, sessions and runs tables are not touched.
-- Timestamps are Unix seconds (REAL), as in marketing/web/db.py.
-- JSON columns hold UTF-8 text written with ensure_ascii=False, so Arabic is
-- stored as written. No foreign key has an ON-delete action: rows are never
-- removed (a lead is tombstoned, not removed).

-- One business profile per client (the workspace name).
CREATE TABLE business_profiles (
    client       TEXT PRIMARY KEY,
    answers_json TEXT NOT NULL DEFAULT '{}',
    profile_json TEXT NOT NULL DEFAULT '{}',
    version      INTEGER NOT NULL DEFAULT 1 CHECK (version >= 1),
    updated_at   REAL NOT NULL
);

CREATE TABLE goal_runs (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    client          TEXT NOT NULL,
    goal            TEXT NOT NULL,
    spec_hash       TEXT NOT NULL,
    inputs_json     TEXT NOT NULL DEFAULT '{}',
    status          TEXT NOT NULL DEFAULT 'queued' CHECK (status IN (
                        'queued', 'running', 'waiting_approval', 'interrupted',
                        'done', 'not_done', 'failed', 'stopped', 'stale')),
    reason          TEXT NOT NULL DEFAULT '',
    upstream_run_id INTEGER REFERENCES goal_runs(id),
    rounds          INTEGER NOT NULL DEFAULT 0 CHECK (rounds >= 0),
    -- Maintained by Store.add_step only: counted step rows, and the sum of
    -- every step's cost.
    steps           INTEGER NOT NULL DEFAULT 0 CHECK (steps >= 0),
    max_steps       INTEGER NOT NULL CHECK (max_steps > 0),
    cost_usd        REAL NOT NULL DEFAULT 0 CHECK (cost_usd >= 0),
    budget_usd      REAL NOT NULL CHECK (budget_usd >= 0),
    output_json     TEXT,
    report_json     TEXT,
    error           TEXT NOT NULL DEFAULT '',
    created_at      REAL NOT NULL,
    updated_at      REAL NOT NULL,
    finished_at     REAL
);
-- One unfinished run per goal per client, held by the database so the
-- terminal and the web app cannot both start one at the same moment.
CREATE UNIQUE INDEX goal_runs_one_unfinished ON goal_runs(client, goal)
    WHERE status IN ('queued', 'running', 'waiting_approval', 'interrupted');
CREATE INDEX goal_runs_by_client ON goal_runs(client, goal, created_at);
CREATE INDEX goal_runs_by_status ON goal_runs(status);
CREATE INDEX goal_runs_by_created ON goal_runs(created_at);

CREATE TABLE goal_steps (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id    INTEGER NOT NULL REFERENCES goal_runs(id),
    seq       INTEGER NOT NULL CHECK (seq >= 1),
    at        REAL NOT NULL,
    agent     TEXT NOT NULL,
    kind      TEXT NOT NULL,
    name      TEXT NOT NULL DEFAULT '',
    summary   TEXT NOT NULL DEFAULT '',
    args_json TEXT,
    counted   INTEGER NOT NULL DEFAULT 1 CHECK (counted IN (0, 1)),
    cost_usd  REAL NOT NULL DEFAULT 0 CHECK (cost_usd >= 0),
    total_usd REAL NOT NULL DEFAULT 0 CHECK (total_usd >= 0),
    UNIQUE (run_id, seq)
);

-- Item status is not checked here: the plan lists the values for leads only,
-- and other kinds (messages, posts, plan items) use their own.
CREATE TABLE goal_items (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    client     TEXT NOT NULL,
    run_id     INTEGER NOT NULL REFERENCES goal_runs(id),
    goal       TEXT NOT NULL,
    kind       TEXT NOT NULL,
    scope      TEXT NOT NULL CHECK (scope IN ('client', 'run')),
    item_key   TEXT NOT NULL CHECK (item_key <> ''),
    parent_key TEXT,
    supersedes INTEGER REFERENCES goal_items(id),
    data_json  TEXT NOT NULL DEFAULT '{}',
    source_url TEXT,
    status     TEXT NOT NULL DEFAULT 'new' CHECK (status <> ''),
    status_at  REAL,
    created_at REAL NOT NULL
);
-- Client-scope records (leads) are one per key across every run of the
-- client; run-scope records (messages, plan items, posts) one per key per run.
-- An upsert against either index must repeat its WHERE.
CREATE UNIQUE INDEX goal_items_client_key ON goal_items(client, kind, item_key)
    WHERE scope = 'client';
CREATE UNIQUE INDEX goal_items_run_key ON goal_items(run_id, kind, item_key)
    WHERE scope = 'run';
CREATE INDEX goal_items_by_client ON goal_items(client, kind, status);
CREATE INDEX goal_items_by_run ON goal_items(run_id, kind);
CREATE INDEX goal_items_by_parent ON goal_items(client, kind, parent_key);

CREATE TABLE approvals (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id        INTEGER NOT NULL REFERENCES goal_runs(id),
    seq           INTEGER NOT NULL CHECK (seq >= 1),
    kind          TEXT NOT NULL CHECK (kind IN ('budget', 'send', 'publish', 'point')),
    point         TEXT NOT NULL DEFAULT '',
    payload_json  TEXT NOT NULL DEFAULT '{}',
    status        TEXT NOT NULL DEFAULT 'pending'
                      CHECK (status IN ('pending', 'approved', 'refused')),
    reply         TEXT NOT NULL DEFAULT '',
    -- What exactly was approved, e.g. the subset of item keys.
    decision_json TEXT,
    asked_at      REAL NOT NULL,
    decided_at    REAL,
    UNIQUE (run_id, seq)
);
CREATE INDEX approvals_by_status ON approvals(run_id, status);

-- Sending is dry-run only: no row can say otherwise. Live sending, when it
-- is built, gets its own table.
CREATE TABLE outbox (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    approval_id  INTEGER NOT NULL REFERENCES approvals(id),
    item_id      INTEGER NOT NULL UNIQUE REFERENCES goal_items(id),
    client       TEXT NOT NULL,
    run_id       INTEGER NOT NULL REFERENCES goal_runs(id),
    channel      TEXT NOT NULL,
    dedupe_key   TEXT NOT NULL CHECK (dedupe_key <> ''),
    payload_json TEXT NOT NULL DEFAULT '{}',
    dry_run      INTEGER NOT NULL DEFAULT 1 CHECK (dry_run = 1),
    created_at   REAL NOT NULL,
    UNIQUE (client, dedupe_key)
);
CREATE INDEX outbox_by_run ON outbox(run_id);
CREATE INDEX outbox_by_approval ON outbox(approval_id);
