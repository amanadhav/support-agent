# Loom walkthrough script (target 7 minutes 20 seconds, hard limits 5 to 8)

Live demo: https://nimbus-support-agent-vert.vercel.app

Screen plus webcam. Use Chrome or Edge (voice needs the Web Speech API), headphones for the
voice segment, a fresh tab, and the inspector drawer closed at the start. Second window: the
README architecture diagram. Rehearse once and note the real latency and cost, so the
narration quotes what the screen shows (typical: first token 1.4 to 1.8 seconds for a policy
turn, about 3 seconds with a tool round, about $0.003 per policy turn, about $0.03 for the
whole refund journey).

## Before recording

* `GET /api/health` on the backend is `ok`, and `GET /api/config` shows `mock_llm: false`
  with the OpenAI models (`gpt-5.6-terra`, `gpt-6-luna`) and `chaos_enabled: true`. If it
  says `mock_llm: true`, the provider key is missing on the host: fix that first.
* The mock CRM is freshly started. Seed dates are relative to server start and a refund
  already executed on Bob does not repeat, so restart the backend if you rehearsed the
  refund.
* Pick the unanswerable question and run it once. Suggested: "Can we install Nimbus on our
  own servers?" The corpus has nothing on on-premise installs. Confirm in the Retrieval tab
  that the answer is an escalation with a ticket, and swap the question if it is not.
* Microphone allowed for the site, speakers off or headphones on.

## 0:00 to 0:25  Framing (webcam on)

* "This is Nimbus Support Agent, a customer support agent for a fictional SaaS. Streaming
  chat and voice share one agent and one session. Policy answers are grounded behind two
  guardrails, account actions go through six tools with the safety checks in code, and every
  turn is traceable."
* Show the README architecture diagram for five seconds, then switch to the app. Name the
  stack once: Next.js on Vercel, FastAPI on Railway, OpenAI for the live demo, Qdrant with
  local embeddings.

## 0:25 to 2:10  Live chat with step updates, and multi-step tools with confirmation

Account: `bob@startup.example`, PIN ends 17.

1. Type: `I was charged twice this month. My email is bob@startup.example`
   * Point at the step timeline filling live: understanding the request, searching support
     policies, checking scope, writing the answer.
   * Point at the tool cards turning done one by one: `verify_identity`, then
     `get_subscription`. The header chip now shows Bob, Pro plan, email verified.
   * Say: "The agent looked up the charges itself instead of asking me for an id. It found
     the duplicate, `ch_80012`."
2. The agent asks for the PIN step-up. Type: `The last two digits of my PIN are 17`
   * Say: "Refunds are a sensitive action. The gate needs PIN level, and the model cannot talk
     its way around it. Three wrong PINs lock verification for the session."
3. The agent proposes the refund and the confirmation card appears ("Needs your
   confirmation") with the amount and terms. Point at the card.
   * Say: "Nothing has changed yet. The tool only stored a pending action."
4. Click Confirm on the card (typing `yes, go ahead` also works). Point at the receipt card
   with the refund reference.
   * Say: "Confirmation is two phase and enforced in code. A repeat in the same turn is
     refused, and eligibility is checked again at confirmation."

## 2:10 to 3:15  Voice with interruption

Same conversation, so Bob is still verified.

1. Click the microphone button next to the message box. Point at the voice dock: the
   waveform reacting, the state label (Listening), and the live transcript.
2. Say: "What plan am I on?" Point at the voice tag on the message, and that the agent
   already knows Bob. Say: "Same session, same brain. A voice turn is the same chat stream
   with channel voice, answered in short spoken sentences."
3. Say: "Explain how refunds work for Pro, including the window and duplicate charges."
   While it is speaking, in the first or second sentence, talk over it: "Actually, just the
   duplicate charge part."
   * Point at the state going Speaking, then back to Listening and Thinking, and the speech
     stopping at once. The next answer continues from there.
   * Say: "The browser reports exactly what I heard to the interrupt endpoint, and the
     server keeps that truncated text, so the history matches what I actually heard. An echo
     guard stops the assistant interrupting itself."
4. Say the trade-off in two sentences: "Voice is the browser engine: no keys and no audio on
   the server, at the cost of browser dependence and device voice quality. A hosted pipeline
   is the next step and the contract already reserves its events."
5. Click the microphone button again to turn voice off.

## 3:15 to 4:30  RAG and guardrails

1. Type: `What is the refund window for Pro?`
   * Point at the citation chips under the answer and open one. Open the inspector later for
     the scores. Say: "Answers cite the policy section they came from."
2. Type: `What is the weather in Phoenix today?`
   * Point at the decline and the step timeline: no agent model call. Say: "Out of scope is
     declined before any retrieval or agent tokens are spent."
3. Type the pre-checked question: `Can we install Nimbus on our own servers?`
   * Point at the answer saying it is not covered, and the ticket card with the ticket id.
     Say: "The corpus does not cover it, so the agent escalates with a ticket instead of
     guessing: a prompt rule plus a deterministic backstop."
4. Two sentences on the design: "Chunks follow section headings, 200 word cap, 36 word
   overlap, breadcrumb in the embedded text. Retrieval is hybrid with tuned fusion, and the
   0.70 and 0.58 confidence thresholds come from a 94 query golden set: hit@3 is 0.931."
5. One sentence on the second guardrail: "After the answer, a verification call checks each
   claim against the passages and tool results. An ungrounded answer is regenerated once,
   then escalated."

## 4:30 to 5:10  Observability drawer

1. Click the inspector button in the header. Use the turn selector to pick the refund turn
   ("Turn 1: I was charged twice...").
2. Walk the tabs quickly: Timeline (spans with latency), LLM calls (purpose, model, time to
   first token, tokens including cache reads, cost), Tools (redacted inputs, attempts),
   Retrieval (hits with dense and sparse scores and the band), Prompt (what the model saw),
   Guardrails. Point at the session totals.
3. Say: "That whole refund journey cost about three cents, and I can see which step took the
   time." Quote the numbers on screen.

## 5:10 to 5:55  Chaos switch and fallback

Open "Chaos controls" in the drawer.

1. Switch on "Model rate limit" and send `What is the refund window for Pro?` Point at the
   fallback notice in the conversation ("Trying a backup model") and the `fallback` entry in
   the Guardrails tab. The answer comes from the smaller fallback model.
2. Switch on "All models down" and send the same question. Point at the degraded notice and
   the reply quoting the closest policy passage with a ticket offer. Say: "No model needed."
3. Set the tool failure select to "Once" and send `Which plan am I on, and how many seats?`
   Point at the tool card with two attempts and a successful result.
4. Say: "Timeouts, retries with jitter, a circuit breaker per provider, a fallback chain, a
   final mode with no model, and tool retries. Every hop is an event in the trace." Flags
   clear after one reply unless "Keep flags after a turn" is on.

## 5:55 to 6:25  Enterprise escalation

Click New conversation in the header. Account: `alice@acme.example`, PIN ends 42.

1. Type: `I was invoiced for contract year 3 and I want a refund. My email is alice@acme.example`
2. When asked for the PIN, type: `The last two digits of my PIN are 42`
3. Point at the `execute_action` tool card (the refund is not proposed) and the ticket card
   for the customer success manager. Say: "Enterprise refunds are contract matters. The eligibility
   policy in code refuses and escalates with context, whatever the model says."

## 6:25 to 7:20  Architecture and trade-offs (webcam on)

* Back to the diagram. Three trade-offs, one sentence each:
  1. State machine over an agent framework: every transition is an event, guardrails are unit
     tests, the model is free inside the tool loop and fenced outside it.
  2. Safety in code, not the prompt: identity, PIN level, and two-phase confirmation.
  3. Local embeddings and a measured golden set: no per-query cost, honest numbers.
* Honest limitations in one breath: mock CRM, single replica with in-memory sessions,
  browser dependent voice, a golden set written by the authors, and the voice interrupt only
  trims the stored reply while the turn is still running.
* Close: "Code, README, and the eval report are in the repo. Thanks for watching."

## Recovery notes

* If the live model is slow, say so and show the first-token latency in the LLM calls tab,
  which is a better demo than hiding it.
* If voice is unavailable in the browser (Firefox has no recognition), keep the segment to
  the trade-off sentences and show the voice section of the README.
* If the reply finishes before you interrupt, the barge-in still stops the speech but the
  stored text stays whole. Interrupt in the first or second sentence.
* If a demo account was already used, restart the backend to reseed the mock CRM.
