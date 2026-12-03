# Nimbus Support Agent

A fullstack customer support AI agent for a fictional SaaS, Nimbus Cloud. One agent brain
serves streaming chat and browser voice with a single shared session memory. Policy answers
are grounded in a hybrid-retrieval knowledge base behind two guardrails, account work is
done by six tools whose safety checks live in code, and every turn leaves a trace (steps,
prompts, latency, tokens, cost) for an observability drawer.

* Live demo: `<DEMO_URL>` (placeholder, fill in after deploy)
* Loom walkthrough: `<LOOM_URL>` (placeholder, script in [docs/LOOM_SCRIPT.md](docs/LOOM_SCRIPT.md))

> Status notes for reviewers: lines starting with `VERIFY:` mark claims about parts that
> were still being finished when this README was written. They are confirmed or removed in
> the final pass.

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
APP_RUNNER=agent LLM_PROVIDER=mock uv run uvicorn app.main:app --reload
```

The API listens on http://localhost:8000 (`/api/health`, `/api/config`, OpenAPI at `/docs`).
The first start downloads the embedding model and builds the policy index in
`backend/data/qdrant`. To do that ahead of time, or to inspect retrieval without the server:

```
uv run python -m scripts.ingest --probe "refund window for pro" --tier pro
```

VERIFY: `APP_RUNNER` defaults to `fixture` in `app/core/app_settings.py` (a runner that
replays canned event streams) and `APP_RUNNER=agent` is rejected by the composition root in
the platform branch until the orchestrator is wired. Confirm the final default and whether
the `APP_RUNNER=agent` prefix above is still needed.

### Frontend

```
cd frontend
npm ci
npm run dev                          # http://localhost:3000
```

`NEXT_PUBLIC_API_URL` defaults to `http://localhost:8000`.

### Mock mode, no keys at all

* Backend: `LLM_PROVIDER=mock` (also what `auto` resolves to when no key is set). A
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

Put keys in a `.env` next to `docker-compose.yml`. See [.env.example](.env.example) for
every variable.

## Demo accounts and a suggested script

Identify with an email in chat. The PIN step-up asks for the last two digits.

| Email | Plan | Scenario | PIN ends |
|---|---|---|---|
| `alice@acme.example` | Enterprise | 3-year contract, renews in about 5 months, SLA incident last month | 42 |
| `bob@startup.example` | Pro monthly | Charged twice 3 days ago, `ch_80012` is the duplicate and refundable | 17 |
| `carol@freelance.example` | Free | Pro trial expired 6 days ago, one 7-day extension still available | 88 |
| `dan@pastdue.example` | Pro monthly | Payment failed 9 days ago, past due, extension already used | 05 |
| `erin@globex.example` | Enterprise | Renews in 60 days, inside the 90-day notice window, wants to cancel | 60 |
| `frank@studio.example` | Pro annual | Charged $3,920 45 days ago, outside the 30-day refund window | 31 |

Suggested script (about five minutes, longer version in [docs/LOOM_SCRIPT.md](docs/LOOM_SCRIPT.md)):

1. "I was charged twice this month, my email is bob@startup.example." Watch the step
   timeline and tool cards: identity, subscription, tier docs, then a refund proposal.
2. Reply with the PIN digits when asked, then confirm in a later message. The refund
   executes only after the confirmation turn.
3. Ask "What is the refund window for Pro?" and open the citations and the retrieval panel.
4. Ask "What is the weather in Phoenix?" (declined) and a policy-shaped question the
   corpus does not cover (escalation with a ticket).
5. Switch to voice, ask a question, and interrupt the answer mid-sentence.
6. Turn on a chaos switch (rate limit, all providers down, flaky tools) and send again.
7. Open the observability drawer for the last turn.

VERIFY: the chat, step timeline, tool cards, confirmation card, and citation chips exist in
the frontend branch. The voice dock, the observability drawer, and the chaos controls were
not yet in the frontend tree when this was written, so steps 5 to 7 describe the intended
UI. Confirm each one against the merged UI.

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

1. **INTAKE**: take the session lock, append the user message, emit `turn.started`.
2. **INTENT**: a structured call on the fast model classifies the request and rewrites it
   into a standalone search query.
3. **RETRIEVE**: hybrid search over the policy corpus, tier filtered once the tier is known.
   The best dense similarity is banded high, medium, or low.
4. **GATE**: deterministic, no model. Out of scope requests are declined, policy questions
   with low confidence are escalated to a human.
5. **REASON**: the agent model streams with a stable system prompt, a per-turn context block
   (identity, tier, passages) and the tool list. Tool calls are validated, gated, executed
   with retries, and streamed to the UI. The loop is capped.
6. **VERIFY**: a second fast-model call checks each claim against the passages and tool
   results. An ungrounded answer is regenerated once, then escalated.
7. **FINALIZE**: persist the message, session state, and trace. Emit `trace` and
   `turn.completed`.
8. **FALLBACK** from any state: when the model chain is exhausted the turn degrades to a
   safe reply that quotes the best policy passage when confidence is high and offers a
   ticket.

VERIFY: the state machine itself (`backend/app/agent`) was not in any branch when this was
written. Steps 2 to 8 are the design in docs/ARCHITECTURE.md. Confirm each against the
merged orchestrator, including the cap on the tool loop and the single regeneration.

## Streaming event contract

The Python package `backend/app/contracts/` is the source of truth. From it, a JSON Schema
(`contracts/events.schema.json`) and one canonical event stream per scenario
(`contracts/fixtures/*.jsonl`) are generated and committed. The frontend generates its
TypeScript types from the schema and replays the fixtures in mock mode. A test fails when
the committed files are stale. Full reference: [docs/CONTRACT.md](docs/CONTRACT.md).

* Endpoints: `GET /api/health`, `GET /api/config`, `POST /api/sessions`,
  `GET|DELETE /api/sessions/{id}`, `POST /api/chat/stream`,
  `POST /api/sessions/{id}/interrupt`, `GET /api/sessions/{id}/traces`,
  `GET /api/traces/{turn_id}`, `PUT /api/sessions/{id}/chaos`.
* Every event has `seq`, `ts`, and `turn_id`. Order: `session`, `turn.started`, any mix of
  `step`, `retrieval`, `tool.*`, `llm.call`, `message.delta`, `action.*`, `escalation`,
  `guardrail`, `verification`, `fallback`, `heartbeat`, then exactly one
  `message.completed`, `trace`, and a final `turn.completed`, also for failed or interrupted
  turns.
* A `message.delta` with `reset: true` tells the client to discard what it showed, which is
  how a retry or a regeneration stays honest in the UI.
* Steps are re-emitted with the same `step_id` as their status changes, so the timeline is
  a pure fold over the stream. Unknown step kinds render generically.
* A heartbeat is sent after 15 seconds of silence. Response headers disable proxy buffering.

## RAG and grounding

**Corpus.** 17 policy documents for Nimbus Cloud (plans and pricing, refunds and
cancellations, trials, identity verification, account security, API keys, SSO, SLA and
service credits, data export, per-tier guides, scope of support, and more) in
`backend/data/policies/`, markdown with frontmatter (tier, tags, updated). Together they
produce 109 chunks.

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
k=60) scored below dense alone on this corpus. The tuned fusion keeps the keyword wins (hit@3 on
keyword queries 0.875 against 0.750 for dense only) and the overall quality is close to
dense only (hit@3 0.931 against 0.917).

Quality on the 94 query golden set (72 in scope, 22 out of scope), from
`backend/evals/report.md`:

| hit@1 | hit@3 | hit@5 | MRR | multi-hop with both facts in top 5 |
|---|---|---|---|---|
| 0.806 | 0.931 | 0.944 | 0.865 | 8 of 8 |

**Confidence thresholds.** The score is the best dense cosine among the fused hits.
Thresholds are presets per embedder, derived by the eval harness:

| Band | Threshold (bge-small) | Rule | What happens |
|---|---|---|---|
| high | 0.70 | cosine at or above it and every query content term occurs in the corpus | Trusted. The only band allowed to quote a passage when the model chain is down |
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

**The two guardrails**, with different failure modes:

1. Pre-answer gate (deterministic): stops answers the corpus cannot support, before any
   agent tokens are spent. Low confidence policy questions escalate, out of scope requests
   are declined.
2. Post-answer verification (fast model): checks every factual claim against the passages
   and tool results and catches a confident hallucination on a topic the corpus does
   cover. One regeneration, then escalation.

VERIFY: the gate and the verification live in the agent module, which was not in any
branch. Confirm both exist and that the out of scope decline happens in the intent step.
The retrieval, banding, and the numbers above are in the RAG branch and its report.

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

* Sensitive actions (`issue_refund`, `cancel_subscription`, `change_plan`, `rotate_api_key`,
  `unlock_account`) need the PIN step-up. Three wrong PINs lock PIN verification for the
  session and the count never resets, so verifying a different account does not buy more
  guesses. An unknown email answers identically with or without a PIN.
* Eligibility is a pure function from (customer record, request, now) to a decision, with
  the terms the customer agrees to. Examples: a Pro charge within 30 days or a flagged
  duplicate within 90 days can be refunded, Enterprise and out-of-window annual charges
  escalate to a human with context, a second trial extension is never granted.

**Two-phase confirmation.** The first eligible `execute_action` stores a pending action on
the session (summary with amounts, `proposed_turn`, expiry) and returns
`needs_confirmation`. Nothing has changed. The change is applied only by a later call for
the same request, from a later turn or with the id of the pending action, which the
confirm button sends. A repeat in the same turn is refused. At confirmation, eligibility and
terms are evaluated again, and if the amounts changed the new terms are proposed instead of
executed. A tool awaits only before it commits, so a timeout, a retry, or an interruption
can never leave a change half applied or apply it twice.

VERIFY: the tool layer is complete in its branch. Confirm that the orchestrator calls
`CrmToolRegistry` through the `ToolRegistry` protocol and that the confirm button path
(`action_decision`) reaches `execute_action` as described.

## Voice

Voice ships as the **browser engine only**.

* Speech recognition and synthesis use the Web Speech API. The waveform is a Web Audio
  analyser on the microphone stream.
* A final transcript is sent as an ordinary `POST /api/chat/stream` with `channel: "voice"`.
  The agent answers in short spoken prose without markdown or citation markers, citations
  still attach to the message.
* The browser speaks `message.delta` text sentence by sentence. On barge-in it cancels
  speech, aborts the stream, and calls `POST /api/sessions/{id}/interrupt` with `heard_text`,
  the part the customer actually heard. The server stores that truncated text with
  `interrupted: true` and drops any dangling tool call from the history, so the next turn
  continues from what was really said.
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
| Barge-in | Detected in the browser, exact `heard_text` from synthesis boundaries | Server must estimate what was played |

The voice event types (`voice.ready`, `voice.state`, `transcript`, `tts.audio.start`,
`tts.audio.end`) stay in the contract as reserved for a future hosted engine. Nothing
emits them today.

VERIFY: the voice UI was not in the frontend tree when this was written. Confirm the
waveform, interim transcript, and barge-in against the merged frontend.

## Observability drawer

Every turn produces a `Trace`, streamed in a `trace` event and stored per session
(`GET /api/sessions/{id}/traces`, `GET /api/traces/{turn_id}`, 50 kept by default). The
drawer shows, for a turn:

* the step timeline as spans with offsets and latency
* each model call: provider, model, latency, time to first token, tokens (input, output,
  cache read and write) and estimated cost from the pricing table
* retrieval: query, strategy, hits with dense and sparse scores, and the confidence band
* tool calls with redacted input and output, status, attempts, and latency
* the guardrail and verification outcomes, fallbacks taken, and the assembled prompt
* turn and session totals

Inputs and outputs are redacted before they enter events and traces (emails masked, PIN
digits removed). Logs are JSON with a request id on every line.

VERIFY: the drawer component was not in the frontend tree when this was written. The trace
model, builder, store, totals, and endpoints are in the platform branch. Confirm the panels
listed above against the merged drawer.

## Resilience

| Failure | Handling |
|---|---|
| Slow or hung model | First-token, idle, and total timeouts per attempt, then retry |
| 429, 5xx, connection error, timeout | Retries with exponential backoff and full jitter (2 by default), honouring the error kind |
| A provider keeps failing | Circuit breaker per target: 5 consecutive failures open it for 30 seconds, then one probe call |
| Primary model unavailable | Fallback chain: primary provider and model, then the same provider's smaller fallback model (agent role), then the fallback provider if configured (`LLM_FALLBACK_PROVIDER`) |
| Model refuses | The first refusal falls back to the next target once, a second refusal is returned as the answer |
| Failed attempt mid-stream | `AttemptFailed` is reported, partial text is voided with `reset: true`, tool events of that attempt are ignored |
| Every model target down | Degraded mode: a reply that needs no model, quoting the best policy passage when confidence is high, offering a ticket. History stays valid for the next turn |
| Retrieval down | Reported as `RETRIEVAL_UNAVAILABLE` with a `fallback` event, the turn degrades instead of failing |
| Transient tool failure | Up to 2 retries with doubling backoff, a per-attempt timeout, structured error the model can explain. Not retried: gate denials, validation errors |
| Tool bug | Contained and logged, reported as `INTERNAL_ERROR` with a warning not to assume success |
| Client disconnect or interrupt | Turn stops, partial text kept (truncated to `heard_text` for voice), `turn.completed` with status `interrupted` |
| Idle proxy | Heartbeat every 15 seconds, buffering disabled |
| Session expiry | 404 `SESSION_NOT_FOUND`, the UI starts a new session |

**Chaos switches** (`PUT /api/sessions/{id}/chaos`, or per turn in the chat request, turned
off with `APP_CHAOS_ENABLED=false`): `llm_timeout`, `llm_rate_limit`, `llm_server_error`,
`llm_all_down`, `tool_failure` (`off`, `once`, `always`, optionally for one
`tool_failure_target`), `tool_slow_ms`, `retrieval_down`, and `sticky`. Faults are raised in
place of the real call, so they exercise exactly the retry and fallback paths a real outage
would. With `LLM_PROVIDER=mock` a standby mock model is the fallback target, so the chain is
visible without keys.

VERIFY: the gateway, the tool retries, and the chaos plumbing are in their branches. Confirm
the retrieval failure and degraded-mode rows against the orchestrator.

## Session memory

One server-side `SessionState` per conversation holds the model-facing history (with tool
blocks), the user-facing transcript, the verified customer, any pending action, tickets,
chaos flags, and running totals. Chat and voice read and write the same state, behind a
per-session lock, so a customer can verify by typing and confirm by voice. History is
trimmed at user-turn boundaries so tool use and tool result pairs are never separated, and
trimmed content is carried as a rolling summary. Stores: in memory (default) or SQLite
(`APP_SESSION_BACKEND=sqlite`). Sessions expire after 6 hours (`APP_SESSION_TTL_SECONDS`).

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

CI (`.github/workflows`) runs the punctuation check, backend lint, format and tests, and
frontend lint, typecheck, tests, and build. There is a test per module (`backend/tests/<module>/`),
contract tests that fail on stale generated files, a golden-set quality floor for retrieval,
and frontend reducer, SSE, and store tests.

VERIFY: add the final test counts and whether an end-to-end browser test exists
(`frontend/e2e` was empty).

## Deployment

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

Railway variables:

| Variable | Value |
|---|---|
| `APP_RUNNER` | `agent` |
| `APP_ENV` | `prod` |
| `APP_CORS_ORIGINS` | the Vercel URL, for example `https://nimbus-support.vercel.app` |
| `LLM_PROVIDER` | `openai` |
| `OPENAI_API_KEY` | your key (secret) |
| `LLM_FALLBACK_PROVIDER` | optional, `anthropic` for a cross-provider fallback |
| `ANTHROPIC_API_KEY` | optional, needed only for the fallback or `LLM_PROVIDER=anthropic` |
| `APP_CHAOS_ENABLED` | `true` for the demo, `false` otherwise |

### Frontend on Vercel

1. Import the repo, set Root Directory to `frontend`. Framework preset Next.js.
2. Environment variable `NEXT_PUBLIC_API_URL` set to the Railway URL (no trailing slash).
   It is read at build time, so redeploy after changing it.
3. Add the resulting origin to `APP_CORS_ORIGINS` on Railway.

Check: `curl https://<railway-domain>/api/health` returns `status: ok` (or `degraded`
with a reason), and `/api/config` reports the live model.

VERIFY: not yet deployed. The Docker image was not built on the machine that wrote this
(no Docker daemon was running), so the build, the image size, and the cold-start time are
unconfirmed. Fill in the measured numbers after the first deploy.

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
    agent/          state machine, prompts, guardrails, degraded mode (in progress)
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
  and the PIN check is a demo of step-up, not authentication. There is no user login.
* Sessions and traces live in memory by default and the embedded Qdrant store allows one
  process, so the backend runs as a single replica. SQLite persists sessions only. Use a
  Qdrant server (`QDRANT_URL`) and an external session store to scale out.
* The chaos endpoint has no authentication. It is meant for the demo and is switched off
  with `APP_CHAOS_ENABLED=false`.
* Browser voice depends on the browser: recognition works best in Chromium browsers and is
  absent in Firefox, and voice quality is whatever the device offers. There is no hosted
  speech pipeline.
* The golden set was written by the project authors and the confidence thresholds were
  calibrated on it, so the quality numbers are optimistic for unseen phrasing. The weakest
  area is paraphrase (hit@3 0.778).
* Near-domain questions about other products can reach the model in the medium band. They
  rely on the intent step and verification, which is by design but not a hard block.
* The embedding model is English only. The corpus is about 10,000 words, so the numbers
  say little about behavior at scale.
* Model names and prices in the pricing table are configuration and should be checked
  against current provider lists before relying on cost figures.

VERIFY: confirm the list against the final state, in particular anything the orchestrator
or the frontend added or left out.
