-- The marker: which numbered migrations this database has. The runner
-- (core/store.py) writes one row per migration in the same transaction as
-- the migration's own statements, so a row exists if and only if its
-- statements took effect. Timestamps are Unix seconds (REAL), the format
-- marketing/web/db.py already uses.
CREATE TABLE schema_migrations (
    version    INTEGER PRIMARY KEY,
    name       TEXT NOT NULL,
    applied_at REAL NOT NULL
);
