/** Static data the mock backend serves from GET /api/config. */

import type { ChaosFlags, ConfigResponse, DemoAccount } from "@/contract/protocol";

export const MOCK_DEMO_ACCOUNTS: DemoAccount[] = [
  {
    email: "alice@acme.example",
    name: "Alice Moreno",
    tier: "enterprise",
    pin_hint: "PIN ends 42",
    scenario: "Enterprise contract in good standing",
  },
  {
    email: "bob@startup.example",
    name: "Bob Tran",
    tier: "pro",
    pin_hint: "PIN ends 17",
    scenario: "Duplicate charge this month",
  },
  {
    email: "carol@freelance.example",
    name: "Carol Diaz",
    tier: "free",
    pin_hint: "PIN ends 88",
    scenario: "Trial expired",
  },
  {
    email: "dan@pastdue.example",
    name: "Dan Okafor",
    tier: "pro",
    pin_hint: "PIN ends 05",
    scenario: "Invoice past due",
  },
  {
    email: "erin@globex.example",
    name: "Erin Walsh",
    tier: "enterprise",
    pin_hint: "PIN ends 60",
    scenario: "Inside the renewal window",
  },
  {
    email: "frank@studio.example",
    name: "Frank Li",
    tier: "pro",
    pin_hint: "PIN ends 31",
    scenario: "Annual plan, outside the refund window",
  },
];

export const MOCK_CONFIG: ConfigResponse = {
  version: "mock",
  mock_llm: true,
  llm: { mode: "fixture replay", agent_model: "claude-sonnet-5-5", fast_model: "claude-haiku-5-5" },
  rag: {
    strategy: "hybrid-rrf",
    embedding_model: "fixture",
    top_k: 5,
    high_threshold: 0.66,
    low_threshold: 0.57,
    documents: null,
    chunks: null,
  },
  voice: {
    browser: true,
    server: false,
    stt: null,
    tts: null,
    input_sample_rate: null,
    output_sample_rate: null,
  },
  chaos_enabled: true,
  demo_accounts: MOCK_DEMO_ACCOUNTS,
};

export const NO_CHAOS: ChaosFlags = {
  llm_timeout: false,
  llm_rate_limit: false,
  llm_server_error: false,
  llm_all_down: false,
  tool_failure: "off",
  tool_failure_target: null,
  tool_slow_ms: 0,
  retrieval_down: false,
  sticky: false,
};
