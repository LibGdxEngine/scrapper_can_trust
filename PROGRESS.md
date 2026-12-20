# Progress

Plan: `docs/goals-platform-plan.md`. Branch: `feat/goals-platform` (from `main` at 5572266).
A restarted loop reads this file first, then DECISIONS.md and BLOCKERS.md, and continues at "In progress".

Order: M0 to M7, then M8, M9, then the leads chain (M10, M11) and the content chain (M12, M13), then M14, M15.

## Done

- **M0 Ground work** (2026-12-20). Branch, `pyproject.toml` (ruff, mypy), `requirements-dev.txt`, `.env.example`, network guard and sentinel keys in `tests/conftest.py`, `tests/test_ground.py`, API notes in DECISIONS.md, B1 and B2 in BLOCKERS.md.

## In progress

- **M1 Storage**, **M2 Provider layer** and **M4 Goal registry** (they touch separate files and are built side by side; M3 follows M1).

## Next

- M3 Business Profile
- M5 Goal runner
- M6 Approval gate and outbox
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
- After M0: `pytest tests -q` 345 passed; `ruff check .` "All checks passed!"; `mypy` "Success: no issues found in 2 source files"; `omc ralph verify` clean against the baseline.

## Live calls made

0 of at most 4.
