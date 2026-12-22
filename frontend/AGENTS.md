# frontend

**Parent context:** `../AGENTS.md`

## Purpose
The web app's interface: a Next.js project (App Router, TypeScript) built into static files that `marketing/web` serves. `CLAUDE.md` section "Web app" has the API.

## Commands
```powershell
npm ci
npm run build        # writes out/, which python -m marketing.web serves
npm run dev          # http://localhost:3000; start the API with --dev-origin http://localhost:3000
npm run lint
npm run typecheck
npm test
```
`API_ORIGIN` points `npm run dev` at an API other than `http://127.0.0.1:8000`.

## Key Files
| Path | Description |
|------|-------------|
| `src/app/(auth)/`, `src/app/(app)/` | Log-in and sign-up; every other page, inside the shell with the navigation. |
| `src/app/globals.css` | The design tokens and the few shared classes. Everything else is a CSS module next to its component. |
| `src/lib/api.ts` | `read`, `send` (adds the CSRF token), `ApiError`, `useAction`. The only place that calls the API. |
| `src/lib/types.ts` | The API's answers. Change it together with the Python route. |
| `src/lib/text.ts`, `src/lib/goals.ts` | Pure functions: text direction, stored values as words, chains of goals, what an approval posts. |
| `src/components/` | The shell, `Value` / `Bidi`, `Report` (Markdown), the form `Field`, run lists, messages. |
| `scripts/flatten-segments.mjs` | Repairs the names of Next's prefetch files after a build on Windows. |
| `tests/` | Vitest with Testing Library. |

## Rules
- Static export: no route handlers, server actions, middleware or dynamic segments. An id goes in the query and is read with `WithParam`.
- Show every text through `Bidi` or `Value`, so numbers and addresses stay readable inside Arabic. Output containers take `lang` and `dir` from the API; text a person or an agent wrote takes `dir="auto"`. Use logical CSS properties (`margin-inline-start`), not left and right.
- Text from agents comes from strangers' pages: no `dangerouslySetInnerHTML`, raw HTML shown as text and no images in `Report`, and a link only when `isWebUrl` says so.
- Yellow (`--mark`) means one thing: this waits for you. Blue (`--pen`) is for actions. Do not use yellow as decoration.
- Answering an approval only records the answer. Never make it resume the run: that can spend money.
- Log-out loads the page anew on purpose, so nothing of the account stays in memory.
