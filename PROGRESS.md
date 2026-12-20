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

- **M5 Goal runner** (2026-12-20). `marketing/goals/runner.py`, `ledger.py`, `guard.py`, `agents.py`, `items.py`, `gate.py`, `export.py`, `marketing/tools/metering.py`. 90 tests, 20 mutation checks. Commit cbba8f3. Independently reviewed and approved; its four follow-up items are being fixed with M6.
- **M8 Goal 1, find leads** (2026-12-20). `marketing/goals/definitions/find_leads.py`, `marketing/tools/leads.py`. 34 tests. Commit 3754b45. Two foundation seams it needs (runner `services`, spec `preflight`) and wider language detection are in progress; independent review after they land.
- **M12 Goal 4, monthly content plan** (2026-12-20). `marketing/goals/definitions/content_plan.py`. 38 tests. Commit 37caf6a. Independent review pending (after the output-order and language-criterion fixes land).
- **Language detection widened** (2026-12-20). Nine checkable languages. Commit fb1562f.
- **Independent review of M0 to M4** (2026-12-20). All five approved. M3 and M4 were first rejected and fixed (commits 456ce7e, 749fc39, eca8122); M2's cost findings were fixed in 23e132b. Details in DECISIONS.md, "Review fixes after M1 to M4".

## In progress

- **M6 Approval gate and outbox** (the deliver phase, senders in dry-run only).

## Next

- M7 Terminal surface
- M8 Goal 1: find leads
- M9 Web surface
- M10 Goal 2: first-contact messages
- M11 Goal 3: follow-up sequence
- M12 Goal 4: monthly content plan
- M13 Goal 5: post copy and images
- M14 Spec-only goals
- M15 Close and MORNING_REPORT.md

## Checks last run

- Baseline on `main` (2026-12-20): `pytest tests -q` 334 passed.
- After M5 (commit cbba8f3): `pytest tests -q` 930 passed; `ruff check .` "All checks passed!"; `mypy` "Success: no issues found in 23 source files"; `omc ralph verify` exit 0.
- After M1 to M4 (commit d3fe45a): `pytest tests -q` 639 passed; `ruff check .` "All checks passed!"; `mypy` "Success: no issues found in 15 source files"; `omc ralph verify` exit 0.
- After M0: `pytest tests -q` 345 passed; `ruff check .` "All checks passed!"; `mypy` "Success: no issues found in 2 source files"; `omc ralph verify` clean against the baseline.

## Live calls made

0 of at most 4.
