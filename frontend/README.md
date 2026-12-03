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
| `npm test` | Vitest (parser, reducer, store, mock backend, voice engine, components) |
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

## Voice mode

The mic button in the composer turns on live voice mode. It runs entirely in the browser: the Web Speech API (`SpeechRecognition` for speech to text, `speechSynthesis` for text to speech) and Web Audio for the waveform. There are no extra keys, no audio server, and no WebSocket.

- A final transcript is sent through the same `POST /api/chat/stream` as typed messages, with `channel: "voice"`, so chat and voice share one session and one transcript. Voice messages carry a small microphone mark.
- The reply is spoken sentence by sentence while it streams. Markdown and `[n]` citation markers are removed first, and the text actually spoken is tracked so it can be reported exactly. A `message.delta` with `reset` cancels the queued speech for that message.
- Barge-in: talking over the assistant cancels speech, aborts the stream, calls `POST /api/sessions/{id}/interrupt` with `heard_text` set to what was spoken so far, and keeps your new utterance. The stop button does the same without a new utterance. Recognised text that mostly repeats the sentences being spoken is ignored as echo.
- Voice mode is a state machine (`src/voice/machine.ts`: idle, listening, thinking, speaking, error, unsupported). The effects live in `src/voice/controller.ts`, and `src/voice/use-voice.ts` is the React hook. The microphone and audio context are released when voice mode turns off or the page unmounts.
- It also works in mock mode (`NEXT_PUBLIC_MOCK=1`), since only the transport is mocked.

Browser support: Chrome and Edge (desktop and Android) and Safari 14.1 or later. Firefox has no `SpeechRecognition`, so the toggle is disabled with an explanation. Speech recognition needs HTTPS or `localhost`, and in Chrome it sends audio to the browser vendor's recognition service, so it needs a network connection.

Headphones tip: browsers do not cancel the speaker output from the recogniser's own capture, so on laptop speakers the assistant can hear itself. The echo guard catches most of it, but headphones make interruption reliable.

## Structure

- `src/contract/`: schema, fixtures, generated types, `protocol.ts` (event union and guards)
- `src/lib/`: SSE parser and client (`sse.ts`, `api.ts`), formatting, theme, storage
- `src/mock/`: fixture replaying mock backend
- `src/state/`: pure reducer, zustand store, session restore
- `src/components/chat/`: shell, conversation, turn, cards, composer (with voice slot and dock props)
- `src/components/drawer/`: inspector tabs and chaos panel
- `src/voice/`: voice engine (state machine, controller, sentence chunker, echo guard, spoken text tracker, hook)
- `src/components/voice/`: voice toggle, dock, and waveform
- `src/components/ui/`: small shadcn-style primitives
