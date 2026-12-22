# docs

**Parent context:** `../AGENTS.md`
**Generated:** 2026-12-21 · **Updated:** 2026-12-21

## Purpose
Holds the plan the goals platform was built from. It is a record of what was approved, not a description of the code as it is now: for that, read `CLAUDE.md` and the code.

## Key Files
| File | Description |
|------|-------------|
| `goals-platform-plan.md` | The plan approved by the owner on 2026-12-20: findings about the existing code (section 1), the target design (3), the additive data model (4), milestones M0 to M15 with acceptance criteria (5), risks and pre-mortem (6, 7), the test plan (8), the ADR (9), the operating rules the build followed (11) and the review log. |

## For AI Agents

### Working In This Directory
- Do not rewrite the plan to match the code. Where the build departed from it, the departure and its reason are in `DECISIONS.md` at the repo root; what could not be done is in `BLOCKERS.md`; what was finished is in `PROGRESS.md`.
- CLAUDE.md refers to "plan, section 5" for the rule that a goal needing a change to the runner, gate, registry or spec has found a foundation defect. Keep the section numbers stable.
- Line numbers and file references in section 1 describe `main` at 5572266, before the goals work. Check them against the current code before relying on one.
- New design documents the owner asks for go here. Do not add planning or analysis files unasked.

### Testing Requirements
Nothing here is executed or read by a test.

## Dependencies

### Internal
- `DECISIONS.md`, `BLOCKERS.md`, `PROGRESS.md`, `MORNING_REPORT.md` at the repo root continue this document.

## Manual Notes

Notes under this heading are written by humans and preserved on regeneration.
