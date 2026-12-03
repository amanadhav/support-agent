# Architecture

Nimbus Support Agent is a customer support AI agent for a fictional SaaS, Nimbus Cloud.
One agent "brain" on the backend serves two channels, streaming chat and voice, and
shares one session memory between them. Voice runs on the browser's own speech engine and
reaches the backend over the same streaming endpoint as chat.

## System overview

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

## One turn, step by step

1. **INTAKE**: take the session lock, append the user message, emit `turn.started`.
2. **INTENT**: a structured call on the fast model classifies the request (policy question,
   account info, account action, chitchat, handoff request, out of scope) and rewrites it
   into a standalone search query. After 3 seconds (`AGENT_INTENT_TIMEOUT_S`) or on failure
   a keyword classifier answers instead.
3. **RETRIEVE**: hybrid search (dense + BM25, reciprocal rank fusion) over the policy corpus,
   filtered to the customer's tier once it is known. The top dense similarity is banded into
   high, medium, or low confidence.
4. **GATE** (deterministic, no model): out of scope requests are declined. Policy questions
   the corpus cannot answer are escalated with a ticket instead of answered: a system prompt
   rule tells the model to do so, and a deterministic backstop opens the ticket when
   retrieval confidence is low.
5. **REASON**: the agent model streams with the stable system prompt, the history, and then
   a per-turn context block (identity, tier, passages) and the tool list. The context goes
   after the history so the provider prompt cache keeps hitting. Tool calls are validated,
   gated, executed with retries, and streamed to the UI as they progress. The loop is capped
   at 6 model calls (`AGENT_MAX_MODEL_CALLS`).
6. **VERIFY**: a second fast-model call checks every factual claim against the retrieved
   passages, tool results, and session facts. An ungrounded answer is regenerated once, then
   escalated.
7. **FINALIZE**: persist the assistant message, session state, and the trace. Emit `trace`
   and `turn.completed`.
8. **FALLBACK** (from any state): when the model chain is exhausted the turn degrades to a
   safe reply that quotes the top retrieved passage and offers a ticket. History stays valid
   for the next turn.

## Module map

Each module owns its directory and depends only on `app/contracts` plus the modules listed.
Nothing imports another module's internals. `app/container.py` is the only place that
wires concrete implementations together.

| Path | Responsibility | May import |
|---|---|---|
| `backend/app/contracts/` | Frozen shared models, events, and protocols | nothing |
| `backend/app/core/` | Settings base, app settings, logging, ids, clock, errors, PII redaction | contracts |
| `backend/app/llm/` | Provider adapters, resilient gateway, pricing, offline mock model | contracts, core |
| `backend/app/rag/` | Corpus, chunking, embeddings, Qdrant store, retriever, confidence, ingest, evals | contracts, core |
| `backend/app/tools/` | Mock CRM data, tool specs, validation, gating, retries, tool chaos | contracts, core |
| `backend/app/sessions/` | Session stores, locks, history window utilities | contracts, core |
| `backend/app/observability/` | Trace builder, trace store, cost roll-ups | contracts, core |
| `backend/app/agent/` | State machine, prompts, intent and grounding judges, degraded mode | contracts, core (others through protocols) |
| `backend/app/api/` | FastAPI routes, SSE framing, error mapping | contracts, core |
| `backend/app/container.py` | Composition root | everything |
| `backend/data/policies/` | Knowledge base (markdown with frontmatter) | n/a |
| `backend/tests/` | One test package per module: `tests/<module>/` | n/a |
| `frontend/` | Next.js app: chat, voice, drawer | contract schema and fixtures |
| `contracts/` | Generated JSON Schema and canonical event fixtures | generated |

## Key decisions

1. **Explicit state machine instead of an agent framework.** Every transition emits a
   protocol event, guardrails are plain code that can be unit tested, and the whole loop
   stays readable. The model is autonomous inside REASON (it picks tools and order), and
   boxed in by deterministic gates around it.
2. **One brain, two channels.** Chat and voice both call `AgentRunner.run_turn` through
   `POST /api/chat/stream`; voice turns set `channel: "voice"`. Session memory is
   server-side and channel agnostic, so a conversation can move between typing and talking
   mid-flow.
3. **Retrieve before reasoning.** One local embedding per turn lets the confidence gate run
   before any agent tokens are spent, and the model always has passages in context. A
   search tool stays available for tier-targeted lookups mid-reasoning.
4. **Two grounding guardrails with different failure modes.** The pre-answer gate stops
   answers the corpus cannot support. The post-answer verification catches a confident
   hallucination on a topic the corpus does cover.
5. **Safety lives in code, not in the prompt.** Account tools are gated on verified
   identity, sensitive actions need the PIN step-up, and every side effect needs a
   confirmation that arrives in a later turn than the proposal. The model cannot talk its
   way past any of these.
6. **Resilience is layered.** Per-attempt timeouts, retries with backoff and jitter, a
   circuit breaker per provider, a fallback chain across models and providers, and a final
   degraded mode that needs no model at all. Tools retry transient failures and report
   structured errors the model can explain.
7. **Voice ships as a browser engine only.** Speech recognition and synthesis use the Web
   Speech API, the waveform comes from Web Audio, and barge-in is detected in the browser.
   The backend never sees audio: a final transcript is just a chat message with
   `channel: "voice"`, and an interruption is `POST /api/sessions/{id}/interrupt` with the
   `heard_text` the customer actually heard. This needs no keys and adds no server audio
   path. A hosted speech pipeline (duplex WebSocket, server side speech to text and text to
   speech) was designed but is not built. Its event types (`voice.ready`, `voice.state`,
   `transcript`, `tts.audio.start`, `tts.audio.end`) and `VoiceCapabilities.server` stay in
   the frozen contract as reserved for a future hosted engine, and nothing emits them.
8. **Everything runs offline.** `LLM_PROVIDER=mock` swaps in a deterministic stand-in model
   and tests use a hashing embedder, so CI and UI work need no keys and no network.

## Configuration conventions

Settings are read from environment variables (and `.env` at the repo root). Each module
defines its own `pydantic-settings` class next to its code. Names are flat with a module
prefix:

| Prefix | Module |
|---|---|
| `APP_` | core and api (runner, CORS, log level, sessions, trace retention, chaos switch) |
| `AGENT_` | agent (model call cap, history window, intent timeout, verification switch) |
| `LLM_` | llm (provider chain, models, timeouts, retries) |
| `RAG_` | rag (embedding provider, chunking, thresholds, top k) |
| `TOOLS_` | tools (latency simulation, retry policy, confirmation expiry) |

Standard vendor names are used unprefixed: `ANTHROPIC_API_KEY`, `OPENAI_API_KEY`,
`OPENAI_BASE_URL`, `QDRANT_URL`, `QDRANT_API_KEY`. `APP_RUNNER` defaults to `agent` (the
orchestrator); `fixture` replays canned event streams for development. Every variable with
its default is listed in `.env.example`. The frontend reads `NEXT_PUBLIC_API_URL`,
`NEXT_PUBLIC_MOCK`, and `NEXT_PUBLIC_MOCK_SPEED` at build time.

## Local ports

| Service | Port |
|---|---|
| Backend (uvicorn) | 8000 |
| Frontend (next dev) | 3000 |
| Qdrant server (optional, docker compose) | 6333 |
