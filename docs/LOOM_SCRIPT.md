# Loom walkthrough script (target 7 minutes, hard limits 5 to 8)

Screen plus webcam. Use the deployed app, a fresh session, headphones for the voice segment,
and the observability drawer closed at the start. Keep Chrome or Edge for voice. Second
monitor: README architecture diagram and the backend logs. Rehearse once and note the real
numbers (latency, cost) so the narration quotes what the screen shows.

Before recording:

* Backend health: `GET /api/health` is `ok` and `GET /api/config` shows the live OpenAI models.
* Chaos switches are available (`APP_CHAOS_ENABLED=true`).
* Mock CRM freshly started (the seed dates are relative to server start, and a refund
  already executed on Bob will not repeat).
* Pick the low confidence question in advance and run it once to confirm it lands in the
  low band (the retrieval panel shows the score). Candidate: a policy-shaped question the
  corpus does not cover, such as on-premise installation.

## 0:00 to 0:30  Framing (webcam on)

* "This is Nimbus Support Agent, a customer support agent for a fictional SaaS. Streaming
  chat and voice share one agent and one session memory. Policy answers are grounded behind
  two guardrails, account actions go through six tools with gates in code, and every turn is
  traceable."
* Show the README architecture diagram for five seconds. Name the stack: Next.js on Vercel,
  FastAPI on Railway, OpenAI for the live demo with an Anthropic adapter, Qdrant with local
  embeddings.

## 0:30 to 2:15  Chat with live steps, and multi-step tools with confirmation

* Send: "I was charged twice this month, my email is bob@startup.example".
* Narrate the step timeline as it fills: intent, retrieve (point at the confidence band),
  gate, reason. Tool cards appear and turn green one by one: `verify_identity`,
  `get_subscription`, `search_tier_docs`.
* The agent finds the duplicate charge `ch_80012` and asks for the PIN step-up. Reply with
  the last two digits, `17`. Say: "Refunds are a sensitive action. The gate needs the PIN
  level and the model cannot talk its way around it."
* The agent proposes the refund and the confirmation card appears with amount and terms.
  Say: "Nothing has changed yet. The change can only be applied from a later turn."
* Click Confirm (or type "yes, go ahead"). Show the receipt card with the reference.
* One sentence: "If I had repeated the request in the same turn, the tool layer would have
  refused. Confirmation is two-phase and enforced in code."

## 2:15 to 3:30  RAG and guardrails

* Send: "What is the refund window for Pro?" Open the citations and the retrieval panel:
  five passages, dense and sparse scores, band high. The answer cites the policy.
* Send: "What is the weather in Phoenix?" The out of scope decline, no agent tokens spent.
* Send the pre-checked low confidence question. Show the low band and the escalation with a
  ticket id: "The corpus does not cover it, so the gate escalates instead of guessing."
* Two sentences on the design: "Chunks follow section headings, 200 word cap, 36 word
  overlap, breadcrumb in the embedded text. Retrieval is hybrid with tuned fusion. Thresholds
  of 0.70 and 0.58 come from a 94 query golden set: no in-scope question lands in low, no
  out-of-scope one lands in high."
* One sentence on the second guardrail: "After the answer, a verification call checks each
  claim against the passages. A confident hallucination on a covered topic is regenerated
  once, then escalated."

## 3:30 to 5:00  Voice with interruption

* Open the voice dock. Show the waveform reacting and the interim transcript.
* Say: "What plan am I on?" The agent already knows Bob from the chat. Point at the voice
  tag on the message and the shorter spoken style: "Same session, same brain. Voice turns go
  over the same stream endpoint with channel voice."
* Ask something with a long answer: "Explain the difference between Pro and Enterprise
  support response times." While it speaks, interrupt: "Actually, just the Pro one."
* Show the speech stop immediately and the next answer continuing from what was heard. Say:
  "The browser reports exactly what I heard through the interrupt endpoint, the server keeps
  that truncated text, so the history matches reality."
* Trade-off in two sentences: "Voice is the browser engine: no keys and no audio on the
  server, at the cost of browser dependence and device voice quality. A hosted pipeline is
  the next step and the contract already reserves its events."

## 5:00 to 5:50  Observability drawer

* Open the drawer on the multi-step refund turn. Walk through: span timeline with latency,
  LLM calls table (purpose, model, time to first token, tokens, cost), tool calls with
  redacted inputs and attempts, retrieval hits and scores, the prompt the model saw, turn
  and session totals.
* Say: "A full tool turn cost about X cents and took Y seconds, and I can see which step
  took the time." (Quote the numbers on screen.)

## 5:50 to 6:40  Chaos and fallbacks

* Turn on the rate limit switch for the primary model and send a message. Show the
  `fallback` step, the notice in the conversation, and the answer from the fallback target.
* Turn on "all providers down" and send "What is the refund window for Pro?". Show degraded
  mode: a reply quoting the best policy passage with a ticket offer, no model needed.
* Turn on tool failure "once" and ask for the subscription again. Show the tool card with
  two attempts and a successful result.
* Say: "Timeouts, retries with jitter, a circuit breaker per provider, a fallback chain across
  models and providers, a final mode with no model, and tool retries. Every hop is an event
  and appears in the trace."

## 6:40 to 7:20  Architecture and trade-offs (webcam on)

* Back to the diagram. Three trade-offs, one sentence each:
  1. State machine over an agent framework: every transition is an event, guardrails are unit
     tests, the model is free inside the tool loop and fenced outside it.
  2. Safety in code, not the prompt: identity, PIN level, and two-phase confirmation.
  3. Local embeddings and a measured golden set: no per-query cost, honest numbers.
* Honest limitations in one breath: mock CRM, single replica with in-memory sessions,
  browser dependent voice, golden set written by me.

## 7:20 to 7:40  Close

* "Code, README, and the eval report are in the repo. Thanks for watching."

## Recovery notes

* If the live model is slow, say so and show the first-token latency in the drawer, which is
  a better demo than hiding it.
* If voice is unavailable in the browser, keep the segment short and show the chat flow with
  the voice trade-off section of the README instead.
* If a demo account was already used, restart the backend to reseed the mock CRM.
