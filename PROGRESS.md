# Progress

Plan: `docs/goals-platform-plan.md`. Branch: `feat/goals-platform` (from `main` at 5572266).
A restarted loop reads this file first, then DECISIONS.md and BLOCKERS.md, and continues at "In progress".

Order: M0 to M7, then M8, M9, then the leads chain (M10, M11) and the content chain (M12, M13), then M14, M15.

## Done

- **M0 Ground work** (2026-12-20). Branch, `pyproject.toml` (ruff, mypy), `requirements-dev.txt`, `.env.example`, network guard and sentinel keys in `tests/conftest.py`, `tests/test_ground.py`, API notes in DECISIONS.md, B1 and B2 in BLOCKERS.md.

- **M1 Storage** (2026-12-20). `marketing/core/store.py`, migrations 001 and 002, `tests/test_store.py` (44 tests). Commits 6f39bc2, dbd7fc3.
- **M2 Provider layer** (2026-12-20). `marketing/providers/` (llm, prices, treg, image, video), tracker costs and reservations, `langchain-openrouter==0.3.0`. 92 tests. Commit 7c86848.
- **M3 Business Profile** (2026-12-20). `marketing/core/profile.py`, three intake questions, store + `brand.md` from the same answers. 45 tests. Commit 0783b49.
- **M4 Goal registry** (2026-12-20). `marketing/goals/spec.py`, `registry.py`, `criteria.py` (27 criteria), `channels.py`, `marketing/core/text.py`, tool effects. 115 tests. Commit b0590e2.

- **M5 Goal runner** (2026-12-20). `marketing/goals/runner.py`, `ledger.py`, `guard.py`, `agents.py`, `items.py`, `gate.py`, `export.py`, `marketing/tools/metering.py`. Commit cbba8f3; review fixes in 4a381fb. Reviewed and approved.
- **M6 Approval gate and outbox** (2026-12-20). `marketing/goals/outbox.py`, the deliver phase in `gate.py` and `runner.py`, `redeliver`. Commit 8919c0c. Reviewed and approved; the review's five items and five foundation items found by the goals are fixed in 0d9d0a4 (re-review pending).
- **M7 Terminal surface** (2026-12-21). `marketing/goals/cli.py`, `leadbook.py`, `run.py`. 36 tests. Commit 321479d. Reviewed and approved.
- **M8 Goal 1, find leads** (2026-12-20). `marketing/goals/definitions/find_leads.py`, `marketing/tools/leads.py`. Commits 3754b45, 8339a0a (preflight, services). Review pending.
- **M9 Web surface** (2026-12-21). `marketing/web/goal_routes.py`, `goal_jobs.py`, `goal_forms.py`, five templates. 30 tests. Commit ae28969. Review pending.
- **M10 Goal 2, first-contact messages** (2026-12-21). `marketing/goals/definitions/first_contact.py`. 36 tests. Commit 7bf3c8f. Review pending.
- **M11 Goal 3, follow-up sequence** (2026-12-21). `marketing/goals/definitions/follow_up.py`, `marketing/tools/messages.py`, three criteria. 45 tests. Commit a56e712. Review pending.
- **M12 Goal 4, monthly content plan** (2026-12-20). `marketing/goals/definitions/content_plan.py`. Commits 37caf6a, ab6afb0 (date order). Review pending.
- **M13 Goal 5, post copy and images** (2026-12-21). `marketing/goals/definitions/post_copy.py`, `marketing/tools/media.py`. 44 tests. Commit 7b3c81d. Review pending.
- **M14 Spec-only goals** (2026-12-20). Nine definitions, `tests/test_goal_spec_only.py`. Commit 027aade. Review pending.
- **Language detection widened** (2026-12-20). Nine checkable languages. Commit fb1562f. `LanguageMatches` per field and criterion labels: 5906c0d.
- **Independent review of M0 to M4** (2026-12-20). All five approved. M3 and M4 were first rejected and fixed (commits 456ce7e, 749fc39, eca8122); M2's cost findings were fixed in 23e132b. Details in DECISIONS.md, "Review fixes after M1 to M4".

## In progress

- Two small follow-ups: Goal 2 sets aside leads with no fitting channel before any model call (`Select.skip`); Goal 5 refuses a start with images on and no image provider (`preflight(inputs)`).
- Independent reviews of M8 to M14 and the re-review of the M6 fixes.

## Next

- M15 Close and MORNING_REPORT.md
- Final review, cleanup pass, final verification.

## Checks last run

- Baseline on `main` (2026-12-20): `pytest tests -q` 334 passed.
- After M6 to M14 (commit ae28969, 2026-12-21): `omc ralph verify` exit 0 ("clean vs baseline": the whole suite, `ruff check .` and `mypy`). The last whole-suite count on this tree, from the follow-up goal's builder: 1496 passed; `mypy`: no issues in 47 source files.
- After M5 (commit cbba8f3): `pytest tests -q` 930 passed; `ruff check .` "All checks passed!"; `mypy` "Success: no issues found in 23 source files"; `omc ralph verify` exit 0.
- After M1 to M4 (commit d3fe45a): `pytest tests -q` 639 passed; `ruff check .` "All checks passed!"; `mypy` "Success: no issues found in 15 source files"; `omc ralph verify` exit 0.
- After M0: `pytest tests -q` 345 passed; `ruff check .` "All checks passed!"; `mypy` "Success: no issues found in 2 source files"; `omc ralph verify` clean against the baseline.

## Live calls made

0 of at most 4.
