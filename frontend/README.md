# Nimbus Support web console

Next.js (App Router, React 19, Tailwind v4) chat console with streaming replies, a live step timeline, tool cards, a confirmation flow, and an observability drawer. It is built against the event contract in `contracts/` and works with no backend through a mock transport.

## Commands

Run from `frontend/`.

| Command | Purpose |
| --- | --- |
| `npm run dev` | Dev server on port 3000 |
| `npm run build` / `npm start` | Production build and server |
| `npm run lint` | ESLint |
| `npm run typecheck` | Route types and `tsc --noEmit` |
| `npm test` | Vitest (parser, reducer, store, mock backend, components) |
| `npm run gen:contract` | Copy `contracts/events.schema.json` and the fixtures into `src/contract/` and regenerate the TypeScript types |

The generated contract output is committed so the app builds with `frontend/` as the project root. A test fails when the copies drift from the repository-root originals.

## Environment

| Variable | Default | Meaning |
| --- | --- | --- |
| `NEXT_PUBLIC_API_URL` | `http://localhost:8000` | Backend base URL |
| `NEXT_PUBLIC_MOCK` | `0` | `1` replays the canonical fixtures in the browser, no backend needed |
| `NEXT_PUBLIC_MOCK_SPEED` | `1` | Mock playback speed multiplier |

## Mock mode

`NEXT_PUBLIC_MOCK=1 npm run dev` picks a scenario from the wording of each message: a policy question, an account issue (an email address or "charged twice") that proposes a refund, an out of scope request, a human handoff, or an outage ("rotate API keys", "fallback") that shows the degraded path. The chaos panel in the drawer changes which scenario runs.

## Structure

- `src/contract/`: schema, fixtures, generated types, `protocol.ts` (event union and guards)
- `src/lib/`: SSE parser and client (`sse.ts`, `api.ts`), formatting, theme, storage
- `src/mock/`: fixture replaying mock backend
- `src/state/`: pure reducer, zustand store, session restore
- `src/components/chat/`: shell, conversation, turn, cards, composer (with a voice slot prop)
- `src/components/drawer/`: inspector tabs and chaos panel
- `src/components/ui/`: small shadcn-style primitives
