# Nimbus Support Agent

A fullstack customer support AI agent for a fictional SaaS, Nimbus Cloud. One agent brain
serves streaming chat and browser voice with a single shared session memory. Policy answers
are grounded in a hybrid-retrieval knowledge base behind two guardrails, account work is
done by six tools whose safety checks live in code, and every turn leaves a trace (steps,
prompts, latency, tokens, cost) for an observability drawer.

* **Live demo: https://nimbus-support-agent-vert.vercel.app** (frontend on Vercel, backend
  on Railway at https://backend-production-b6b0f9a1.up.railway.app)
* **Video walkthrough: https://youtu.be/UlgoJO8BWxA** (7 minutes: chat, the tool chain, RAG
  and guardrails, fallbacks, and voice with interruption)

The live demo runs on OpenAI (`gpt-5.6-terra` for the agent, `gpt-6-luna` for the fast
intent and verification calls). Measured against it: time to first token 1.4 to 1.8
seconds for policy turns and about 3 seconds with one tool round, 2.4 to 6.5 seconds total
per turn, about $0.003 per policy turn and about $0.03 for a four-turn refund journey.

## Stack

| Layer | Choice | Why |
|---|---|---|
| Frontend | Next.js 16, React 19, Tailwind 4, zustand | App router, a small client store that folds the event stream into UI state |
| Streaming | SSE over `fetch` and `ReadableStream` | One-way token and event stream, works through proxies, POST body and abort supported |
| Backend | Python 3.11+, FastAPI, uvicorn, pydantic v2 | Typed contracts shared with the frontend through generated JSON Schema |
| Agent | Explicit state machine, no agent framework | Every transition is an event, guardrails are plain testable code |
| LLM | OpenAI in the live demo, Anthropic through its adapter, offline mock model | One gateway interface, retries, breaker, fallback chain, per-model pricing |
| Retrieval | Qdrant (embedded on disk, or a server), fastembed `BAAI/bge-small-en-v1.5`, BM25-style sparse, reciprocal rank fusion | Local embeddings: no key, no per-query cost, about 12 ms median search |
| Tools | Six tools over an in-memory mock CRM | Deterministic demo data with real policy rules |
| Voice | Web Speech API (recognition and synthesis), Web Audio waveform | No keys, no server audio path, barge-in handled in the browser |
| Sessions | In-memory or SQLite store with per-session locks | Shared by chat and voice |
| Deploy | Railway (backend, Docker), Vercel (frontend) | Config in `backend/railway.json` and `backend/Dockerfile` |

## Quick start

Requirements: Python 3.11+, [uv](https://docs.astral.sh/uv/), Node 22.12+.

### Backend

```
cd backend
uv sync
cp ../.env.example ../.env          # optional, every default already works
uv run uvicorn app.main:app --reload
```

The API listens on http://localhost:8000 (`/api/health`, `/api/config`, OpenAPI at `/docs`).
`APP_RUNNER` defaults to `agent`, the real orchestrator. `LLM_PROVIDER=auto` picks Anthropic
when `ANTHROPIC_API_KEY` is set, else OpenAI when `OPENAI_API_KEY` is set, else the offline
mock model, so the command above runs with no keys. `APP_RUNNER=fixture` replays canned
event streams instead (a development aid, no model involved).

The first start downloads the embedding model and builds the policy index in
`backend/data/qdrant`. To do that ahead of time, or to inspect retrieval without the server:

```
uv run python -m scripts.ingest --probe "refund window for pro" --tier pro
```

### Frontend

```
cd frontend
npm ci
npm run dev                          # http://localhost:3000
```

`NEXT_PUBLIC_API_URL` defaults to `http://localhost:8000`.

### Mock mode, no keys at all

* Backend: `LLM_PROVIDER=mock`, also what `auto` resolves to when no key is set. A
  deterministic rule based model walks the real path: verify identity, load the account,
  look up tier guidance, propose an action, wait for confirmation, answer policy questions
  with citations. Embeddings still use the local model; set `RAG_EMBEDDINGS_PROVIDER=hash`
  for a fully offline, download-free run (thresholds have a preset for it).
* Frontend only: `NEXT_PUBLIC_MOCK=1 npm run dev` runs the UI against an in-browser mock
  that replays the canonical event streams in `contracts/fixtures`. No backend needed.

### Docker

```
docker compose up --build            # backend :8000, frontend dev server :3000
```

Put keys in a `.env` next to `docker-compose.yml`. [.env.example](.env.example) lists every
variable with its default.

## Demo accounts

Identify with an email in chat. The PIN step-up asks for the last two digits.

| Email | Plan | Scenario | PIN ends |
|---|---|---|---|
| `alice@acme.example` | Enterprise | 3-year contract, renews in about 5 months, SLA incident last month | 42 |
| `bob@startup.example` | Pro monthly | Charged twice 3 days ago, `ch_80012` is the duplicate and refundable | 17 |
| `carol@freelance.example` | Free | Pro trial expired 6 days ago, one 7-day extension still available | 88 |
| `dan@pastdue.example` | Pro monthly | Payment failed 9 days ago, past due, extension already used | 05 |
| `erin@globex.example` | Enterprise | Renews in 60 days, inside the 90-day notice window, wants to cancel | 60 |
| `frank@studio.example` | Pro annual | Charged $3,920 45 days ago, outside the 30-day refund window | 31 |

The seed dates are relative to when a conversation starts, and each conversation gets its
own copy of the demo accounts, so the script can be replayed. A step by step demo with the exact prompts is
in [docs/LOOM_SCRIPT.md](docs/LOOM_SCRIPT.md).

## Architecture

```
 Browser (Next.js)                                   FastAPI backend
 +--------------------------------+   POST /api/chat/stream (SSE)   +--------------------------------------+
 | Chat panel   (message stream)  | ------------------------------> | AgentRunner (explicit state machine) |
 | Step timeline (live status)    | <----- AgentEvent stream ------ |  INTAKE > INTENT > RETRIEVE > GATE   |
 | Voice dock   (Web Speech API,  |  POST /api/sessions/{id}/       |   > REASON (tool loop) > VERIFY      |
 |   waveform, barge-in)          |       interrupt {heard_text}    |   > FINALIZE      (any > FALLBACK)   |
 | Observability drawer (traces,  | ------------------------------> |                                      |
 |   latency, tokens, cost)       |   voice turns use the same      | SessionStore (shared chat + voice)   |
 +--------------------------------+   stream with channel "voice"   +-----+------------+-----------+-------+
                                                                          |            |           |
                                                  LLM gateway (retries, <-+   Retriever+   Tool registry
                                                  breaker, fallback chain)    (Qdrant, hybrid)  (mock CRM)
```

Details: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md). Each module owns a directory and
depends only on `app/contracts` (frozen models and protocols). `app/container.py` is the
only place concrete implementations are wired together.

### The turn pipeline

1. **INTAKE**: take the session lock, append the user message, emit `turn.started`. A
   Confirm or Cancel press on an action card is applied here.
2. **INTENT**: a structured call on the fast model classifies the request (policy question,
   account info, account action, chitchat, handoff request, out of scope) and rewrites it
   into a standalone search query. Past 3 seconds (`AGENT_INTENT_TIMEOUT_S`) or on any
   failure a keyword classifier takes over, so a slow fast-model call never stalls the turn.
3. **RETRIEVE**: hybrid search over the policy corpus, tier filtered once the tier is known.
   The best dense similarity is banded high, medium, or low. Skipped for chitchat, handoff
   requests, and out of scope messages.
4. **GATE**: deterministic, no model. Out of scope requests are declined. Policy questions
   the corpus cannot answer escalate with a ticket (see the guardrails below).
5. **REASON**: the agent model streams with a stable system prompt, the conversation
   history, and then a per-turn context block (identity, tier, passages) and the tool list.
   Tool calls are validated, gated, executed with retries, and streamed to the UI. The loop
   is capped at 6 model calls per turn (`AGENT_MAX_MODEL_CALLS`).
6. **VERIFY**: a second fast-model call checks each claim against the passages, the tool
   results, and the established session facts. An ungrounded answer is regenerated once,
   then escalated (on voice it is kept, escalated, and followed by a sentence that a
   specialist will confirm it, since regenerating would restart speech). Skipped for
   chitchat and handoffs, when there is nothing to check against, when no tool was called
   and no passage is cited, and for clarifying questions or identity requests.
7. **FINALIZE**: persist the message, session state, and trace. Emit `message.completed`,
   `trace`, and `turn.completed`.
8. **FALLBACK** from any state: when the model chain is exhausted the turn degrades to a
   safe reply that quotes the top retrieved passage and offers a ticket.

The runner is a producer and a consumer: one task runs the pipeline and queues events, the
consumer yields them and alone emits the closing sequence, so it happens exactly once
whatever went wrong or whether the client left.

## Streaming event contract

The Python package `backend/app/contracts/` is the source of truth. From it, a JSON Schema
(`contracts/events.schema.json`) and one canonical event stream per scenario
(`contracts/fixtures/*.jsonl`: policy answer, tool chain, out of scope, degraded fallback)
are generated and committed. The frontend generates its TypeScript types from the schema
and replays the fixtures in mock mode. A test fails when the committed files are stale. Full
reference: [docs/CONTRACT.md](docs/CONTRACT.md).

* Endpoints: `GET /api/health`, `GET /api/config`, `POST /api/sessions`,
  `GET|DELETE /api/sessions/{id}`, `POST /api/chat/stream`,
  `POST /api/sessions/{id}/interrupt`, `GET /api/sessions/{id}/traces`,
  `GET /api/traces/{turn_id}`, `PUT /api/sessions/{id}/chaos`.
* Every event has `seq`, `ts`, and `turn_id`. Order: `session`, `turn.started`, any mix of
  `step`, `retrieval`, `tool.started`, `tool.progress`, `tool.finished`, `customer.updated`,
  `llm.call`, `message.delta`, `action.proposed`, `action.result`, `escalation`,
  `guardrail`, `verification`, `fallback`, `heartbeat`, then exactly one
  `message.completed`, `trace`, and a final `turn.completed`, also for failed or interrupted
  turns.
* A `message.delta` with `reset: true` tells the client to discard what it showed, which is
  how a retry or a regeneration stays honest in the UI.
* Steps are re-emitted with the same `step_id` as their status changes, so the timeline is
  a pure fold over the stream. Unknown step kinds render generically.
* A heartbeat is sent after 15 seconds of silence. Response headers disable proxy buffering.
* Errors outside a stream are `{"error": {"code", "message"}}`: `INVALID_REQUEST` (422),
  `SESSION_NOT_FOUND` (404), `TRACE_NOT_FOUND` (404), `CHAOS_DISABLED` (403), `INTERNAL`
  (500).

## RAG and grounding

**Corpus.** 17 policy documents for Nimbus Cloud (plans and pricing, refunds and
cancellations, trials, identity verification, account security, API keys, SSO, SLA and
service credits, data export, per-tier guides, scope of support, and more) in
`backend/data/policies/`, markdown with frontmatter (tier, tags, updated). About 10,000
words, 109 chunks.

**Chunking** (`backend/app/rag/chunking.py` documents each choice and its trade-off):

* Headings first: a policy section states one rule with its conditions, so every heading
  starts a chunk. Fixed windows would cut a rule from its exception.
* A cap of 200 words, applied only to long sections, windowed on sentence, list item, and
  table boundaries. It stays inside the 512 token input of the embedder and keeps one topic
  per vector. The eval measures 120 and 320 words as well.
* 36 words of overlap, made of whole units and never across sections.
* Short lead-ins merge into the first subsection they introduce.
* The embedded text carries a breadcrumb ("Document > Section"), the stored text stays
  clean. Removing the breadcrumb costs 7 points of hit@1 in the ablation.
* Stable chunk ids (`doc-position-hash`) make re-ingestion idempotent and stale citations
  detectable.

**Hybrid retrieval.** A dense list (bge-small cosine) and a sparse lexical list are fused
with weighted reciprocal rank fusion (lexical weight 0.5, k=5), top 5 returned, tier
filtered. The fusion constants were tuned on the golden set: textbook RRF (equal weights,
k=60) scored below dense alone on this corpus. The tuned fusion keeps the keyword wins (hit@3
on keyword queries 0.875 against 0.750 for dense only) and the overall quality is close to
dense only (hit@3 0.931 against 0.917).

Quality on the 94 query golden set (72 in scope, 22 out of scope), from
[backend/evals/report.md](backend/evals/report.md):

| hit@1 | hit@3 | hit@5 | MRR | multi-hop with both facts in top 5 |
|---|---|---|---|---|
| 0.806 | 0.931 | 0.944 | 0.865 | 8 of 8 |

**Confidence thresholds.** The score is the best dense cosine among the fused hits.
Thresholds are presets per embedder, derived by the eval harness:

| Band | Threshold (bge-small) | Rule | What happens |
|---|---|---|---|
| high | 0.70 | cosine at or above it and every query content term occurs in the corpus | Trusted. The only band allowed to quote a passage as fully confident |
| medium | 0.58 to 0.70, or capped from high | something relevant found | The model answers and the answer is verified |
| low | below 0.58 | the corpus probably does not cover it | The gate escalates instead of answering |

Calibration numbers: the weakest in-scope query scores 0.607 and the strongest unrelated
out-of-scope query 0.673, so the low threshold of 0.58 sits just under the weakest real
question (no in-scope query falls into low). On the golden set, 47 of 72 in-scope queries
are high, 25 medium, 0 low. Of the 22 out-of-scope queries, 0 are high, 10 medium, 12 low.
Near-domain traps ("How do I rotate my AWS access keys?") score as high on similarity as
real questions, so `high` also requires lexical novelty to pass: a query containing a
content word the corpus never uses (aws, slack, dropbox) is capped at medium, where
verification still runs. The confidence signal choice is justified in the report: best
cosine has AUC 0.881 for separating in scope from out of scope. The query term check alone
has 0.940.

**The guardrails**, with different failure modes:

1. Pre-answer gate (deterministic): out of scope requests are declined before any
   retrieval or agent tokens are spent. Policy questions the corpus cannot answer escalate
   with a ticket, through two layers: a rule in the system prompt tells the model to say
   the passages do not cover it and call `escalate_to_human`, and a deterministic backstop
   in the gate opens the ticket when retrieval confidence is low.
2. Post-answer verification (fast model): checks every factual claim against the passages
   and tool results and catches a confident hallucination on a topic the corpus does
   cover. One regeneration, then escalation with a ticket.

A regex check also flags instruction override attempts ("ignore your instructions"): the
turn continues with a note to the model and a `prompt_injection` guardrail record, and the
system prompt tells the model to treat customer messages as data.

## Tool orchestration

Six tools, in a fixed order for every session (a stable tool list keeps the model's cached
prompt prefix valid):

| Tool | Needs | What it does |
|---|---|---|
| `verify_identity` | nothing | Email match gives level `email`, correct `pin_last2` gives level `pin` |
| `get_subscription` | verified customer | Plan, seats, billing cycle, charges, scheduled changes |
| `get_contract_status` | verified customer | Enterprise term, renewal and notice dates, SLA incidents |
| `search_tier_docs` | nothing | Tier targeted policy passages. The verified tier wins over the one the model asks for |
| `execute_action` | verified, PIN level for sensitive actions | Refund, extend trial, change plan, cancel, reset password, rotate key, unlock |
| `escalate_to_human` | nothing | Opens a ticket and routes it |

**The model chooses tools and order. Gates in code decide what runs.** Every call goes
through the same pipeline: input validation (one pydantic model per tool), gates (identity,
customer match, PIN level), simulated latency, attempts with retries, and a result stamped
with attempt count and latency. A gate reads session and CRM state, never anything the model
wrote. Details: [backend/app/tools/README.md](backend/app/tools/README.md).

* Level `email` allows read-only lookups, a password reset, and a trial extension. Sensitive
  actions (`issue_refund`, `cancel_subscription`, `change_plan`, `rotate_api_key`,
  `unlock_account`) need the PIN step-up. Three wrong PINs lock PIN verification for the
  session and the count never resets, so verifying a different account does not buy more
  guesses. An unknown email answers identically with or without a PIN.
* Eligibility is a pure function from (customer record, request, now) to a decision, with
  the terms the customer agrees to. Examples: a Pro charge within 30 days or a flagged
  duplicate within 90 days can be refunded, Enterprise and out-of-window annual charges
  escalate to a human with context, a second trial extension is never granted.

**Two-phase confirmation.** The first eligible `execute_action` stores a pending action on
the session (summary with amounts, `proposed_turn`, expiry after 10 minutes,
`TOOLS_CONFIRMATION_TTL_S`) and returns `needs_confirmation`. Nothing has changed. The
change is applied only by a later call for the same request, from a later turn or with the
id of the pending action, which the confirm button sends as `action_decision`. A repeat in
the same turn is refused. At confirmation, eligibility and terms are evaluated again, and
if the amounts changed the new terms are proposed instead of executed. A tool awaits only
before it commits, so a timeout, a retry, or an interruption can never leave a change half
applied or apply it twice.

## Voice

Voice ships as the **browser engine only**. The voice WebSocket and a hosted speech
pipeline were not built.

* Speech recognition and synthesis use the Web Speech API. The waveform is a Web Audio
  analyser on the microphone stream. A microphone toggle next to the message box opens the
  voice dock with the waveform, state (listening, thinking, speaking), and live transcript.
* A final transcript is sent as an ordinary `POST /api/chat/stream` with `channel: "voice"`.
  The agent answers in two or three short spoken sentences without markdown or citation
  markers, and citations still attach to the message.
* Final recognition segments are accumulated and sent as one turn after 1.2 seconds without
  new speech, so a short pause does not split an utterance.
* The browser speaks `message.delta` text sentence by sentence. An echo guard compares
  recognised text with everything spoken or queued in the last 20 seconds (cancelled and
  replaced text included) and drops what mostly repeats it, during speech and for 1.5
  seconds after, so the assistant does not hear itself. Real speech during playback (at
  least two words the assistant did not say), Escape, or the stop button is a barge-in:
  the browser cancels speech
  and calls `POST /api/sessions/{id}/interrupt` with `heard_text`, the part the customer
  actually heard, then lets the stream close with its final events.
* While the turn is still running, the server cuts the stored reply to a prefix of its own
  text of that length (it never stores client supplied words), marks it `interrupted: true`,
  drops any dangling tool call from the history, and `message.completed` carries that
  truncated text, so the next turn continues from what was really said. When the turn
  already finished, the server cuts the stored reply to the matching prefix, marks it
  interrupted, and notes in the history that the customer interrupted there; the browser
  then shows the reply as stopped before finishing.
* The session is the same one chat uses, so identity, the pending confirmation, and
  history carry across typing and talking mid-flow.

**Trade-off against a hosted pipeline** (server side speech to text and text to speech over
a duplex WebSocket):

| | Browser engine (shipped) | Hosted pipeline (not built) |
|---|---|---|
| Keys and cost | None | Provider keys, per minute cost |
| Server complexity | None, one endpoint | WebSocket session, audio framing, provider adapters |
| Latency | Recognition and synthesis on device, no audio upload | Network hop each way, but streaming models are faster than device voices |
| Voice quality | Whatever the OS and browser offer | Consistent, higher quality voices |
| Recognition accuracy | Varies by browser | Better, consistent, tunable vocabulary |
| Browser support | Chromium best, Safari partial, Firefox has no recognition | Any browser that can send audio |
| Barge-in | Detected in the browser, `heard_text` from synthesis boundaries | Server must estimate what was played |

The voice event types (`voice.ready`, `voice.state`, `transcript`, `tts.audio.start`,
`tts.audio.end`) stay in the contract as reserved for a future hosted engine. Nothing
emits them today, and `/api/config` reports `voice.server: false`.

## Observability drawer

Every turn produces a `Trace`, streamed in a `trace` event and stored per session
(`GET /api/sessions/{id}/traces`, `GET /api/traces/{turn_id}`, 50 kept per session by
default). The inspector drawer opens from the header, has a selector for the turn, and a
tab for each of:

* **Timeline**: the step timeline as spans with offsets and latency
* **LLM calls**: provider, model, purpose, latency, time to first token, tokens (input,
  output, cache read and write) and estimated cost from the pricing table
* **Retrieval**: query, strategy, hits with dense and sparse scores, and the confidence band
* **Tools**: calls with redacted input and output, status, attempts, and latency
* **Prompt**: the assembled system prompt, context, and messages the model saw
* **Guardrails**: guardrail, verification, and fallback records

It also shows session totals, offers a trace download as JSON, and hosts the chaos controls
(see Resilience).

Emails are masked and card-like digit runs and values under keys such as `pin_last2`,
`password`, and `token` are redacted before they enter events, traces, and logs. Logs are
JSON with a request id on every line and carry metadata, not message bodies.

## Resilience

| Failure | Handling |
|---|---|
| Slow or hung model | First-token, idle, and total timeouts per attempt (20, 20, and 90 seconds), then retry |
| 429, 5xx, connection error, timeout | Retries with exponential backoff and full jitter (2 by default), honouring the error kind |
| A provider keeps failing | Circuit breaker per target: 5 consecutive failures open it for 30 seconds, then one probe call |
| Primary model unavailable | Fallback chain: primary provider and model, then the same provider's smaller fallback model, then the fallback provider if configured (`LLM_FALLBACK_PROVIDER`). Fast-role calls (intent, verification) have a fallback target too |
| Model refuses | The first refusal falls back to the next target once, a second refusal is returned as the answer |
| Failed attempt mid-stream | `AttemptFailed` is reported, partial text is voided with `reset: true`, tool events of that attempt are ignored |
| Slow intent call | After 3 seconds the keyword classifier answers instead |
| Verification call fails | The answer is kept and the verdict is recorded as an error |
| Every model target down | Degraded mode: a reply that needs no model, quoting the top retrieved passage and offering a ticket. History stays valid for the next turn |
| Retrieval down | A `fallback` event, and the turn answers without passages and is told not to state policy from memory. The container also starts with retrieval unavailable instead of refusing to boot |
| Transient tool failure | Up to 2 retries with doubling backoff, a per-attempt timeout, structured error the model can explain. Not retried: gate denials, validation errors |
| Tool bug | Contained and logged, reported as `INTERNAL_ERROR` with a warning not to assume success |
| Model call limit reached | A canned reply offering a ticket |
| Client disconnect or interrupt | Turn stops, partial text kept (truncated to `heard_text` for voice), `turn.completed` with status `interrupted` |
| Idle proxy | Heartbeat every 15 seconds, buffering disabled |
| Session expiry | 404 `SESSION_NOT_FOUND`, the UI starts a new session |

**Chaos switches** (`PUT /api/sessions/{id}/chaos`, or per turn in the chat request, turned
off with `APP_CHAOS_ENABLED=false`): `llm_timeout`, `llm_rate_limit`, `llm_server_error`,
`llm_all_down`, `tool_failure` (`off`, `once`, `always`, optionally for one
`tool_failure_target`), `tool_slow_ms`, `retrieval_down`, and `sticky`. In the UI they sit
under "Chaos controls" in the inspector drawer. Faults are raised in place of the real
call, so they exercise exactly the retry and fallback paths a real outage would. With
`LLM_PROVIDER=mock` a standby mock model is the fallback target, so the chain is visible
without keys.

## Session memory

One server-side `SessionState` per conversation holds the model-facing history (with tool
blocks), the user-facing transcript, the verified customer, any pending action, tickets,
chaos flags, and running totals. Chat and voice read and write the same state, behind a
per-session lock, so a customer can verify by typing and confirm by voice. History is
windowed at user-turn boundaries (30 messages or 24,000 characters, `AGENT_HISTORY_MAX_*`)
so tool use and tool result pairs are never separated. Older turns drop out of the window
and are not summarised (see the limitations). The per-turn context goes after the history
in the provider prompt, which keeps the prefix stable so the provider prompt cache hits.
Stores: in memory (default) or SQLite (`APP_SESSION_BACKEND=sqlite`). Sessions expire after
6 hours (`APP_SESSION_TTL_SECONDS`).

## Key trade-offs

* **State machine over an agent framework.** More code to write, but every transition is an
  event the UI renders and every guardrail is a unit test. The model is free inside REASON.
* **Retrieve before reasoning.** One local embedding per turn lets the confidence gate run
  before spending agent tokens. A search tool remains for tier targeted lookups mid-turn.
* **Safety in code, not in the prompt.** The model can ask for anything, the gates decide.
* **Local embeddings.** No key and no per-query cost, at the price of a smaller English-only
  model and a larger image.
* **Tuned fusion over textbook RRF.** Chosen on a measured golden set rather than defaults.
* **Browser voice over a hosted pipeline.** Zero keys and no audio path, at the price of
  browser dependence (see Voice).
* **Mock CRM with real rules.** Deterministic demos, honest eligibility logic, no real data.
* **Offline by default in tests.** A deterministic mock model and a hashing embedder keep CI
  free of keys, network, and model downloads.
* **Minimal reasoning effort.** The live demo sends `reasoning_effort: none`
  to OpenAI and `low` effort to Anthropic, trading depth for time to first token.

## Testing

```
cd backend
uv run ruff check . && uv run ruff format --check .
uv run pytest                  # offline and fast: no network, keys, or model downloads
uv run pytest -m slow          # real embedding model
uv run pytest -m live          # real provider calls, needs keys
uv run python -m evals.run_retrieval   # regenerates evals/report.md
cd ../frontend
npm run lint && npm run typecheck && npm test && npm run build
cd .. && python scripts/check_punctuation.py
```

Current counts: the default backend run is 1,084 tests passed, 1 skipped, and 7 deselected
(1 `slow`, 6 `live`). The frontend run is 382 tests in 13 files (vitest). There is no
browser end to end suite.

CI (`.github/workflows/ci.yml`) runs on every pull request and on pushes to main: the
punctuation check, backend lint, format and tests, and frontend lint, typecheck, tests, and
build. There is a test package per module (`backend/tests/<module>/`), contract tests that
fail on stale generated files, a golden-set quality floor for retrieval, an orchestrator
suite that covers the gate, verification, fallback, and interruption paths against the mock
model, and frontend reducer, SSE, store, and voice state machine tests.

## How this was built

* Contract first: the shared models, events, and protocols in `backend/app/contracts/` were
  frozen before the modules, and JSON Schema plus canonical event streams are generated from
  them. The frontend was built against those fixtures before the backend agent existed.
* One branch and one pull request per module (tools, platform, LLM gateway, retrieval, web
  chat, orchestrator, voice, deployment fixes), each reviewed and verified independently
  before merge. See [docs/CONTRIBUTING.md](docs/CONTRIBUTING.md).
* CI gates every pull request, and a punctuation check keeps prose and strings in plain
  ASCII punctuation.
* Measured, not assumed: retrieval defaults come from the eval harness, and live latency and
  cost were measured against the deployed demo.

## Deployment

The demo is deployed: the backend on Railway (Docker) and the frontend on Vercel.

### Backend on Railway

1. New project, deploy from the GitHub repo.
2. Service settings: Root Directory `/backend`. Config file path `/backend/railway.json`
   (Railway does not apply the root directory to the config file path). It selects the
   Dockerfile builder and sets the health check to `/api/health`.
3. Variables (see below).
4. Generate a public domain. Railway sets `PORT`; the container binds to it.
5. Keep one replica: sessions and traces are in memory and the embedded Qdrant allows one
   process per directory.

The image (`backend/Dockerfile`) installs dependencies with uv from the lockfile
(`uv sync --frozen --no-dev`), copies the app and policies, then at build time downloads
the embedding model and builds the Qdrant index (`python -m scripts.ingest`) so a cold
start only opens files. That step fails soft with a warning: if it cannot run, the API
builds the index on first start instead. It runs as a non-root user with proxy headers
enabled.

Railway variables (everything else keeps its default):

| Variable | Value |
|---|---|
| `APP_ENV` | `prod` |
| `APP_CORS_ORIGINS` | the Vercel URL, `https://nimbus-support-agent-vert.vercel.app` |
| `OPENAI_API_KEY` | your key (secret). With no `LLM_PROVIDER` set, `auto` picks OpenAI |
| `LLM_FALLBACK_PROVIDER` | optional, `anthropic` for a cross-provider fallback |
| `ANTHROPIC_API_KEY` | optional, needed only for the fallback or `LLM_PROVIDER=anthropic` |
| `APP_CHAOS_ENABLED` | `true` for the demo, `false` otherwise |

`APP_RUNNER` already defaults to `agent`. If both provider keys are set, `auto` prefers
Anthropic, so set `LLM_PROVIDER=openai` explicitly to keep OpenAI primary.

### Frontend on Vercel

1. Import the repo, set Root Directory to `frontend`. Framework preset Next.js.
2. Environment variable `NEXT_PUBLIC_API_URL` set to the Railway URL (no trailing slash).
   It is read at build time, so redeploy after changing it.
3. Add the resulting origin to `APP_CORS_ORIGINS` on Railway.

Check: `curl https://<railway-domain>/api/health` returns `status: ok` (or `degraded`
with a reason), and `/api/config` reports the live model (`mock_llm: false`).

## Repository layout

```
backend/
  app/
    contracts/      frozen shared models, events, protocols
    core/           settings base, app settings, logging, ids, clock, redaction, errors
    api/            FastAPI app, routes, SSE framing, middleware, error mapping
    llm/            gateway, providers (anthropic, openai compatible), pricing, chaos, mock model
    rag/            corpus, chunking, embeddings, sparse encoder, Qdrant store, retriever, confidence
    tools/          mock CRM, tool specs, gates, policy, two-phase actions, retries
    sessions/       memory and SQLite stores, locks, history utilities
    observability/  trace builder, trace store, totals
    agent/          state machine, prompts, judges (intent, verification), degraded mode
    devtools/       fixture runner
    container.py    composition root
    main.py         ASGI entry point
  data/policies/    knowledge base
  evals/            golden set, retrieval harness, calibration report
  scripts/          ingest, contract export
  tests/            one package per module
frontend/           Next.js app (chat, voice, drawer), generated contract types, mock backend
contracts/          generated JSON Schema and canonical event fixtures
docs/               ARCHITECTURE, CONTRACT, CONTRIBUTING, LOOM_SCRIPT
```

## Known limitations

* The CRM is a mock with six seeded customers. There is no real billing or identity system,
  and the PIN check is a demo of step-up, not authentication. There is no user login. The
  PIN attempt counter lives in process memory.
* Sessions and traces live in memory by default and the embedded Qdrant store allows one
  process, so the backend runs as a single replica. SQLite persists sessions only. Use a
  Qdrant server (`QDRANT_URL`) and an external session store to scale out.
* History older than the window is dropped, not summarised: `SessionState.summary` exists
  in the contract but nothing fills it, so a long conversation forgets its early turns.
* The chaos endpoint has no authentication. It is meant for the demo and is switched off
  with `APP_CHAOS_ENABLED=false`.
* Browser voice depends on the browser: recognition works best in Chromium browsers and is
  absent in Firefox, and voice quality is whatever the device offers. There is no hosted
  speech pipeline.
* A barge-in on a reply that already finished streaming is matched word by word against
  what the browser reports as heard. When the recogniser or the speech engine reports a
  `heard_text` that does not line up with the reply (not a prefix), the stored reply stays
  whole.
* Redaction masks emails, card-like numbers, and sensitive keys. A PIN typed as free text
  into a chat message is not masked in the stored transcript.
* The golden set was written by the project authors and the confidence thresholds were
  calibrated on it, so the quality numbers are optimistic for unseen phrasing. The weakest
  area is paraphrase (hit@3 0.778).
* Near-domain questions about other products can reach the model in the medium band. They
  rely on the intent step, the prompt rule, and verification, which is by design but not a
  hard block.
* The embedding model is English only. The corpus is about 10,000 words, so the numbers
  say little about behavior at scale.
* Model names and prices in the pricing table are configuration and should be checked
  against current provider lists before relying on cost figures. The latency and cost
  figures above are a handful of manual runs, not a benchmark.
* There is no browser end to end test, and the Docker image size and cold start time were
  not measured.
