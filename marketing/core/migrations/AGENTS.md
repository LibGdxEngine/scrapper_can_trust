# migrations

**Parent context:** `../AGENTS.md`
**Generated:** 2026-12-21 · **Updated:** 2026-12-21

## Purpose
Numbered SQL files that define the goal store's schema in the shared SQLite file (`settings.DB_PATH`, default `web.db`). `Store()` applies the pending ones through `migrate()` in `marketing/core/store.py` and records each in `schema_migrations`. The loader reads files with `folder.glob("*.sql")`, so this `AGENTS.md` is never read as a migration. Background is in the root `CLAUDE.md` section "Store and migrations".

## Key Files
| File | Description |
|------|-------------|
| `001_marker.sql` | Creates `schema_migrations` (`version`, `name`, `applied_at`). |
| `002_goals.sql` | The goals platform tables: business profiles, goal runs, steps, items, approvals and the outbox, with their unique indexes. Leaves the web app's `users`, `sessions` and `runs` alone. |

## For AI Agents
### Working In This Directory
- Name files `NNN_name.sql`: three digits, then lowercase letters, digits and underscores (`_MIGRATION_NAME` in `store.py`). Versions must run 1..n with no gaps; `migration_files()` raises on a gap or a bad name.
- Additive only. `check_additive()` runs before anything is applied and refuses any statement containing the words DROP, DELETE, TRUNCATE or RENAME (case-insensitive, whole words, comments ignored). That covers `ALTER TABLE ... DROP COLUMN`, `ALTER TABLE ... RENAME` and `DELETE FROM`. It does not refuse UPDATE or INSERT.
- Comments (`--` and `/* */`) are stripped before checks, so explain the migration in comments. Do not put `--` or `/*` inside a string literal: the stripper does not parse strings.
- No triggers. `split_statements()` splits on `;`, which breaks `BEGIN ... END` bodies, so it raises on `CREATE [TEMP] TRIGGER`.
- Use plain `CREATE TABLE`, `CREATE INDEX` and `ALTER TABLE ... ADD COLUMN`. Never edit a file that has shipped; add the next number.
- Never apply a migration with `executescript`. It commits first, so a migration could land without its `schema_migrations` row. `migrate()` runs every pending file statement by statement inside one `BEGIN IMMEDIATE`, with each file's marker row, so a failure leaves nothing behind. `tests/test_store.py` fails if `store.py` contains `executescript` outside backticks.
- Timestamps are Unix seconds (`REAL`). JSON columns hold UTF-8 text. No foreign key has an ON-delete action; rows are tombstoned, not removed.

### Adding a migration
1. Create `NNN_name.sql` with the next number (currently `003_...`). Write `CREATE TABLE` / `CREATE INDEX` / `ALTER TABLE ... ADD COLUMN` only.
2. Update `tests/test_store.py` where it hard-codes the migration list: `test_store_creates_every_table_on_an_empty_file` (`applied == [1, 2]` and the `(version, name)` rows), `test_web_app_rows_stay_identical_after_the_store_migrates` (`applied == [1, 2]`), `test_two_stores_opening_a_fresh_file_at_once_both_succeed` and `test_two_processes_migrate_one_file_once` (`[1, 2]` and a row count of 2), and `test_every_migration_file_is_additive` (versions `== [1, 2]`). Add the new table to `GOAL_TABLES` if the test file lists tables there.
3. Add a test for the new schema (a constraint, a default or an unique index) in `tests/test_store.py`. `test_every_migration_file_is_additive` runs `check_additive` over every file, so the new file is covered by it once its version list is updated (step 2).
4. If you add a `Store` method for the new table, follow `Store._read` / `Store._write` in `store.py`; `store.py` is in the mypy `files` list, so it needs full type annotations.

### Testing Requirements
```
.venv\Scripts\python.exe -m pytest tests/test_store.py -q
.venv\Scripts\python.exe -m mypy
```
Other suites that build a `Store` (`tests/test_goal_gate.py`, `tests/test_goal_runner.py`, `tests/test_web_goals.py`) apply every migration too; run the one that matches the tables you touched.

### Common Patterns
- A partial unique index backs "one unfinished run per client and goal", and `outbox.dry_run` carries `CHECK (dry_run = 1)`; the database holds these rules, not only the code. An upsert against a partial index must repeat its `WHERE`.
- To see the stored state of a migrated file, read `schema_migrations` (`version`, `name`, `applied_at`).

## Dependencies
### Internal
`marketing/core/store.py` (`MIGRATIONS_DIR`, `migrate`, `migration_files`, `check_additive`, `split_statements`).

### External
`sqlite3` from the standard library.

## Manual Notes

Notes under this heading are written by humans and preserved on regeneration.
