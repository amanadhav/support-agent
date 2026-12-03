# API and event contract

The source of truth is the Python package `backend/app/contracts/`. Two artifacts are
generated from it and committed:

* `contracts/events.schema.json`: JSON Schema for every event and REST model. The frontend
  generates its TypeScript types from this file.
* `contracts/fixtures/*.jsonl`: one canonical, valid event stream per scenario, one event
  per line. The frontend replays them in mock mode. Backend tests validate them.

Regenerate both with `uv run python -m scripts.export_contracts` from `backend/`. A test
fails when the committed files are stale.

## REST endpoints

| Method and path | Body | Response |
|---|---|---|
| `GET /api/health` | | `HealthResponse` |
| `GET /api/config` | | `ConfigResponse`: capabilities the UI adapts to |
| `POST /api/sessions` | | `SessionSnapshot` of a new session |
| `GET /api/sessions/{id}` | | `SessionSnapshot` (404 when unknown or expired) |
| `DELETE /api/sessions/{id}` | | 204 |
| `POST /api/chat/stream` | `ChatStreamRequest` | `text/event-stream` of `AgentEvent` |
| `POST /api/sessions/{id}/interrupt` | `InterruptRequest` | `InterruptResponse` |
| `GET /api/sessions/{id}/traces` | | `Trace[]`, oldest first |
| `GET /api/traces/{turn_id}` | | `Trace` |
| `PUT /api/sessions/{id}/chaos` | `ChaosFlags` | `ChaosFlags` now stored on the session |

Errors outside a stream use the shape `{"error": {"code": str, "message": str}}` with a
matching HTTP status. Codes: `INVALID_REQUEST` (422), `SESSION_NOT_FOUND` (404, any
session route), `TRACE_NOT_FOUND` (404, `GET /api/traces/{turn_id}`), `CHAOS_DISABLED`
(403), `INTERNAL` (500). The framework adds `NOT_FOUND`, `METHOD_NOT_ALLOWED`, and
`PAYLOAD_TOO_LARGE` for unknown routes, wrong methods, and oversized bodies. The message
of a `ChatStreamRequest` is 1 to 4000 characters.

## SSE framing

Each event is one SSE message:

```
event: <type>
data: <AgentEvent as JSON on a single line>

```

The server sends a `heartbeat` event after 15 seconds of silence so proxies keep the
connection open. Response headers: `Cache-Control: no-cache`, `X-Accel-Buffering: no`.
The client uses `fetch` with a `ReadableStream` (not `EventSource`) so it can POST a body
and abort the request.

## Event ordering

Every event carries `seq` (increasing by one per stream), `ts` (epoch milliseconds), and
`turn_id` (null only on `session`).
The agent runner sets `turn_id`. The transport that owns the stream (the SSE response)
stamps `seq` and `ts` with `app.core.events.EventStamper`, so
heartbeats share one sequence with the runner's events.

1. `session`: always first.
2. `turn.started`: carries the stored user message.
3. Any number of `step`, `retrieval`, `tool.started`, `tool.progress`, `tool.finished`,
   `customer.updated`, `llm.call`, `message.delta`, `action.proposed`, `action.result`,
   `escalation`, `guardrail`, `verification`, `fallback`, `heartbeat`.
4. `message.completed`: exactly one per turn. Its text equals the concatenation of the
   `message.delta` texts since the last delta with `reset: true`. Canned and degraded
   replies are also streamed as at least one delta. The one exception is an interrupted
   turn: its text is cut to the `heard_text` the client reported (see Interruption).
5. `trace`: the full trace of the turn.
6. `turn.completed`: always last, exactly once, also for failed or interrupted turns.

If the request cannot start a turn at all (invalid body, internal error before the turn
begins) the stream is `session` (when known), then one `error`, then it closes.

### Steps

`step` events drive the live timeline. A step is re-emitted with the same `step_id` as its
status changes (`running`, then `done`, `error`, or `skipped`). Step ids are unique within
a turn. Conventional ids: `intent`, `retrieve`, `gate`, `reason`, `tool:<call_id>`,
`verify`, `finalize`, `fallback`. Clients must render unknown ids and kinds generically.

### Message streaming

`message.delta` appends text to the message with `message_id`. A delta with `reset: true`
means a retry or regeneration happened: discard the text received so far for that message,
then apply the delta. Answers cite sources with markers like `[1]`. The `citations` list
on the completed message maps each marker to a chunk.

### Tools

`tool.started`, zero or more `tool.progress`, then `tool.finished` with a
`ToolCallRecord`. Statuses: `ok`, `error` (the tool failed after retries), `denied`
(a gate refused: identity not verified, PIN required, not eligible), and
`needs_confirmation` (an action was proposed, see below). Inputs and outputs in events and
traces are PII-redacted (emails masked, PIN digits removed).

### Actions and confirmation

1. The model calls `execute_action`. The registry stores a `PendingAction` on the session
   and returns `needs_confirmation`. The runner emits `action.proposed`.
2. The customer confirms in a later turn, either in words or by pressing Confirm on the
   card, which sends the next `ChatStreamRequest` with
   `action_decision: {action_id, decision: "confirm"}`. Cancel works the same way.
3. The model calls `execute_action` again. Execution is allowed only when the session turn
   index is greater than `proposed_turn`. The runner emits `action.result`.

### Interruption

Closing the SSE request or calling `POST /api/sessions/{id}/interrupt` stops the running
turn. Voice barge-in uses the second form and then keeps the stream open briefly to receive
the closing events.

* The runner stores the partial assistant text with `interrupted: true` and drops any
  dangling tool call from the model-facing history.
* `message.completed` carries that truncated text, not the full reply. When `heard_text` is
  given, the text is cut to its length, and it is always a prefix of what the server
  generated: the client's words are never stored. Deltas that were still queued are
  dropped, so the stored text is never longer than what the client received.
* When the stream is still open the turn finishes with `message.completed`, `trace`, and
  `turn.completed` with status `interrupted`. Citations are kept only for the text that
  remains.
* The interrupt only acts on a turn that is still running. If the reply was already
  complete, `InterruptResponse.interrupted` is `false` and nothing is truncated. Voice
  clients should expect this, since the server streams faster than speech plays.

### Fallbacks

`fallback` reports each hop: `from_target` and `to_target` are `provider/model`, a tool
name, `retrieval`, `retry`, or `degraded`. `user_notice`, when present, is shown inline in
the conversation.

## Voice

Voice ships with the browser engine only. There is no voice WebSocket and the backend
receives no audio.

* A final speech recognition result is sent as an ordinary `POST /api/chat/stream` with
  `channel: "voice"`. The response is the same `AgentEvent` stream as chat.
* The browser speaks the `message.delta` text itself, sentence by sentence, with speech
  synthesis. On barge-in or stop it cancels playback, aborts the stream, and calls
  `POST /api/sessions/{id}/interrupt` with `heard_text`: the portion of the reply that was
  actually spoken. The runner stores that truncated text as the assistant message.
* Voice turns use `channel: "voice"`. The agent answers in short spoken prose without
  markdown or citation markers. Citations are still attached to the completed message.
* `GET /api/config` reports `voice.browser: true` and `voice.server: false`.

### Reserved for a future hosted engine

These contract items exist so a hosted speech pipeline can be added without a contract
change. The server does not emit or accept them today, and clients must ignore them:

* Server to client events: `voice.ready`, `voice.state` (`idle`, `listening`, `thinking`,
  `speaking`), `transcript` (interim and final speech to text), `tts.audio.start`, and
  `tts.audio.end`.
* Client to server messages: `hello`, `user.transcript`, `interrupt`, and `ping`.
* `VoiceCapabilities.server`, `stt`, `tts`, and the sample rate fields.

## Chaos flags

`ChaosFlags` simulate upstream failures for demos and tests. They are stored on the
session through `PUT /api/sessions/{id}/chaos` or passed for a single turn in the chat
request. Unless `sticky` is true they reset after the next turn. The endpoint answers 403
when chaos is disabled in settings.
