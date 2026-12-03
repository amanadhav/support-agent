import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { ChatStoreProvider } from "@/components/chat/store-context";
import { createApiClient } from "@/lib/api";
import { createMemoryStorage } from "@/lib/storage";
import { MockBackend } from "@/mock/backend";
import { createChatStore, type ChatStoreApi } from "@/state/store";
import { replayFixture } from "@/state/testing";

import { inspect } from "./inspection";
import { Inspector } from "./inspector";

beforeEach(() => {
  // jsdom has no matchMedia. A wide viewport docks the drawer.
  vi.stubGlobal("matchMedia", (query: string) => ({
    matches: true,
    media: query,
    addEventListener: () => undefined,
    removeEventListener: () => undefined,
  }));
});

function createStore(): ChatStoreApi {
  const backend = new MockBackend({ speed: Infinity, now: () => Date.now() });
  const api = createApiClient({ baseUrl: "http://mock.test", fetch: backend.fetch });
  return createChatStore({ api, storage: createMemoryStorage() });
}

function renderInspector(store: ChatStoreApi) {
  render(
    <ChatStoreProvider store={store}>
      <Inspector open onClose={() => undefined} />
    </ChatStoreProvider>,
  );
}

async function storeWithTurn(message: string): Promise<ChatStoreApi> {
  const store = createStore();
  await store.getState().init();
  await store.getState().send(message);
  return store;
}

describe("inspect", () => {
  it("prefers the server trace for a finished turn", () => {
    const view = inspect(replayFixture("policy_answer").turns[0]!);
    expect(view.source).toBe("trace");
    expect(view.spans.length).toBeGreaterThan(0);
    expect(view.retrieval?.hits.length).toBeGreaterThan(0);
  });

  it("falls back to live events while the trace has not arrived", () => {
    const turn = replayFixture("tool_chain").turns[0]!;
    const view = inspect({ ...turn, trace: null, phase: "running" });
    expect(view.source).toBe("live");
    expect(view.trace).toBeNull();
    expect(view.toolCalls).toHaveLength(Object.keys(turn.tools).length);
    expect(view.prompt).toBeNull();
  });
});

describe("Inspector", () => {
  it("explains itself before any message is sent", () => {
    renderInspector(createStore());
    expect(screen.getByText("Send a message to see its trace here.")).toBeInTheDocument();
  });

  it("wraps the tab strip instead of scrolling it sideways", async () => {
    renderInspector(await storeWithTurn("What is the refund window for the Pro plan?"));
    const list = screen.getByRole("tablist", { name: "Trace sections" });
    expect(list).toHaveClass("flex-wrap");
    expect(list).not.toHaveClass("overflow-x-auto");
    expect(within(list).getAllByRole("tab")).toHaveLength(6);
  });

  it("walks every tab for a retrieval turn", async () => {
    const user = userEvent.setup();
    renderInspector(await storeWithTurn("What is the refund window for the Pro plan?"));

    const totals = screen.getByLabelText("Session totals");
    expect(within(totals).getByText("Turns")).toBeInTheDocument();

    expect(screen.getAllByTestId("span-row").length).toBeGreaterThan(0);

    await user.click(screen.getByRole("tab", { name: "LLM calls" }));
    expect(screen.getAllByTestId("llm-call").length).toBeGreaterThan(0);

    await user.click(screen.getByRole("tab", { name: "Retrieval" }));
    expect(screen.getAllByTestId("retrieval-hit").length).toBeGreaterThan(0);
    expect(screen.getAllByRole("meter").length).toBeGreaterThan(0);

    await user.click(screen.getByRole("tab", { name: "Prompt" }));
    expect(screen.getByLabelText("System prompt")).toBeInTheDocument();
    expect(screen.getAllByRole("button", { name: /Copy/ }).length).toBeGreaterThan(0);

    await user.click(screen.getByRole("tab", { name: "Guardrails" }));
    expect(screen.getByText("Verification")).toBeInTheDocument();

    await user.click(screen.getByRole("tab", { name: "Tools" }));
    expect(screen.getByText("No tools were called in this turn.")).toBeInTheDocument();

    expect(screen.getByRole("button", { name: /Download trace JSON/ })).toBeEnabled();
  });

  it("lists tool records with their payloads for an account turn", async () => {
    const user = userEvent.setup();
    renderInspector(await storeWithTurn("I was charged twice. My email is bob@startup.example"));
    await user.click(screen.getByRole("tab", { name: "Tools" }));
    const records = screen.getAllByTestId("tool-record");
    expect(records.length).toBeGreaterThan(1);
    expect(within(records[0]!).getByLabelText(/input$/)).toBeInTheDocument();
  });

  it("switches the inspected turn from the selector", async () => {
    const user = userEvent.setup();
    const store = await storeWithTurn("What is the refund window for the Pro plan?");
    await store.getState().send("What is the weather in Phoenix today?");
    renderInspector(store);
    const select = screen.getByRole("combobox", { name: "Inspect turn" });
    expect(select).toHaveValue(store.getState().conversation.turns[1]!.id);
    await user.selectOptions(select, store.getState().conversation.turns[0]!.id);
    expect(store.getState().drawer.turnId).toBe(store.getState().conversation.turns[0]!.id);
  });

  it("shows the chaos panel when the service enables it", async () => {
    const store = createStore();
    await store.getState().init();
    renderInspector(store);
    expect(screen.getByTestId("chaos-panel")).toBeInTheDocument();
  });

  it("hides the chaos panel when chaos is disabled", async () => {
    const store = createStore();
    await store.getState().init();
    const config = store.getState().config!;
    store.setState({ config: { ...config, chaos_enabled: false } });
    renderInspector(store);
    expect(screen.queryByTestId("chaos-panel")).not.toBeInTheDocument();
  });

  it("edits chaos flags through the store", async () => {
    const user = userEvent.setup();
    const store = createStore();
    await store.getState().init();
    renderInspector(store);
    await user.click(screen.getByText("Chaos controls"));
    await user.click(screen.getByRole("switch", { name: /Retrieval down/ }));
    await vi.waitFor(() => expect(store.getState().chaos.retrieval_down).toBe(true));
  });
});
