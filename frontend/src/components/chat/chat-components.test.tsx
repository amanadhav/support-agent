import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import type { PendingAction } from "@/contract/protocol";
import { announcement } from "@/components/chat/conversation";
import { replayFixture } from "@/state/testing";
import type { ToolView, TurnView } from "@/state/types";

import { CitationChip } from "./citation-chip";
import { Composer } from "./composer";
import { ConfirmationCard } from "./confirmation-card";
import { linkCitations, Markdown } from "./markdown";
import { StepTimeline, summarizeSteps } from "./step-timeline";
import { ToolCard } from "./tool-card";

function onlyTurn(name: "policy_answer" | "tool_chain" | "fallback_degraded" | "out_of_scope"): TurnView {
  const turn = replayFixture(name).turns[0];
  if (!turn) {
    throw new Error("fixture produced no turn");
  }
  return turn;
}

const ACTION: PendingAction = {
  action_id: "act_1",
  action: "issue_refund",
  params: { charge_id: "ch_1", amount_usd: 588 },
  summary: "Refund the duplicate charge",
  proposed_turn: 1,
  created_at: "2026-01-15T17:00:00Z",
  expires_at: null,
};

describe("linkCitations", () => {
  it("turns bare markers into citation links and leaves real links alone", () => {
    expect(linkCitations("See [1] and [2]. Also [docs](https://x.test).")).toBe(
      "See [1](#cite-1) and [2](#cite-2). Also [docs](https://x.test).",
    );
  });
});

describe("Markdown", () => {
  const citations = [{ n: 1, chunk_id: "c1", doc_id: "d1", title: "Refund policy", section: "Windows" }];

  it("renders a known marker as a chip and an unknown one as plain text", () => {
    render(<Markdown text={"Refunds are allowed [1] within reason [7]."} citations={citations} />);
    expect(screen.getByRole("button", { name: "Source 1: Refund policy" })).toBeInTheDocument();
    expect(screen.getByText("[7]")).toBeInTheDocument();
  });

  it("renders gfm and opens external links safely", () => {
    render(<Markdown text={"**bold** [site](https://example.test)"} citations={[]} />);
    expect(screen.getByText("bold").tagName).toBe("STRONG");
    expect(screen.getByRole("link", { name: "site" })).toHaveAttribute("rel", "noreferrer noopener");
  });
});

describe("CitationChip", () => {
  it("reveals the title, section, and snippet on click", async () => {
    const user = userEvent.setup();
    render(
      <CitationChip
        citation={{ n: 2, chunk_id: "c2", doc_id: "d", title: "Billing guide", section: "Duplicates" }}
        chunk={{
          chunk_id: "c2",
          doc_id: "d",
          title: "Billing guide",
          section: "Duplicates",
          tier: "all",
          text: "Duplicate charges are reversed.",
          rank: 1,
          score: 0.8,
          dense_score: null,
          sparse_score: null,
        }}
      />,
    );
    expect(screen.queryByText("Duplicate charges are reversed.")).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: /Source 2/ }));
    expect(await screen.findByText("Duplicate charges are reversed.")).toBeInTheDocument();
    expect(screen.getByText("Duplicates")).toBeInTheDocument();
  });
});

describe("ToolCard", () => {
  const running: ToolView = {
    callId: "c1",
    name: "get_subscription",
    input: { email: "b***@startup.example" },
    status: "running",
    attempts: 2,
    progress: [{ message: "Looking up the account", pct: 0.5 }],
    pct: 0.5,
    output: null,
    error: null,
    latencyMs: null,
    startMs: 0,
  };

  it("shows live progress and the attempt count while running", () => {
    render(<ToolCard tool={running} />);
    expect(screen.getByText(/Looking up the account \(50%\)/)).toBeInTheDocument();
    expect(screen.getByText("2 attempts")).toBeInTheDocument();
    expect(screen.getByRole("progressbar")).toHaveAttribute("aria-valuenow", "50");
  });

  it("expands to the redacted input and output after finishing", async () => {
    const user = userEvent.setup();
    render(
      <ToolCard
        tool={{ ...running, status: "ok", progress: [], output: { plan: "pro" }, latencyMs: 380 }}
      />,
    );
    expect(screen.getByText("380 ms")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { expanded: false }));
    expect(screen.getByLabelText("Input")).toHaveTextContent("b***@startup.example");
    expect(screen.getByLabelText("Output")).toHaveTextContent('"plan": "pro"');
  });

  it("surfaces the error of a failed call", () => {
    render(
      <ToolCard
        tool={{
          ...running,
          status: "error",
          error: { code: "UPSTREAM", message: "Billing unavailable", retryable: true },
        }}
      />,
    );
    expect(screen.getByText(/Billing unavailable/)).toBeInTheDocument();
  });
});

describe("StepTimeline", () => {
  it("collapses to a one-line summary when the turn is complete, and can be reopened", async () => {
    const user = userEvent.setup();
    const turn = onlyTurn("tool_chain");
    render(<StepTimeline turn={turn} />);
    expect(screen.queryByRole("list", { name: "Agent steps" })).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: /Steps/ })).toHaveTextContent(summarizeSteps(turn));
    await user.click(screen.getByRole("button", { name: /Steps/ }));
    const list = screen.getByRole("list", { name: "Agent steps" });
    expect(within(list).getAllByTestId("tool-card").length).toBeGreaterThan(0);
  });

  it("stays open and describes the running step while the turn is live", () => {
    const done = onlyTurn("policy_answer");
    const live: TurnView = {
      ...done,
      phase: "running",
      steps: [{ ...done.steps[0]!, status: "running", label: "Searching the knowledge base", latencyMs: null }],
    };
    render(<StepTimeline turn={live} />);
    expect(screen.getByRole("list", { name: "Agent steps" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /Steps/ })).toHaveTextContent("Searching the knowledge base...");
  });
});

describe("ConfirmationCard", () => {
  it("sends the chosen decision", async () => {
    const user = userEvent.setup();
    const onDecide = vi.fn();
    render(<ConfirmationCard action={ACTION} resolution={undefined} active disabled={false} onDecide={onDecide} />);
    await user.click(screen.getByRole("button", { name: "Confirm" }));
    await user.click(screen.getByRole("button", { name: "Cancel" }));
    expect(onDecide.mock.calls).toEqual([["confirm"], ["cancel"]]);
  });

  it("disables the decision while a request is in flight", () => {
    render(<ConfirmationCard action={ACTION} resolution={undefined} active disabled onDecide={vi.fn()} />);
    expect(screen.getByRole("button", { name: "Confirm" })).toBeDisabled();
  });

  it("drops the buttons once the action is resolved", () => {
    render(
      <ConfirmationCard
        action={ACTION}
        resolution={{ actionId: "act_1", action: "issue_refund", status: "executed", receipt: null, message: null }}
        active={false}
        disabled={false}
        onDecide={vi.fn()}
      />,
    );
    expect(screen.queryByRole("button", { name: "Confirm" })).not.toBeInTheDocument();
    expect(screen.getByText("Executed")).toBeInTheDocument();
  });
});

describe("Composer", () => {
  it("sends on Enter, keeps Shift+Enter for new lines, and clears the draft", async () => {
    const user = userEvent.setup();
    const onSend = vi.fn();
    render(<Composer busy={false} onSend={onSend} onStop={vi.fn()} />);
    const field = screen.getByRole("textbox", { name: "Message" });
    await user.type(field, "line one{Shift>}{Enter}{/Shift}line two");
    expect(onSend).not.toHaveBeenCalled();
    await user.keyboard("{Enter}");
    expect(onSend).toHaveBeenCalledWith("line one\nline two");
    expect(field).toHaveValue("");
  });

  it("does not send blank drafts", async () => {
    const user = userEvent.setup();
    const onSend = vi.fn();
    render(<Composer busy={false} onSend={onSend} onStop={vi.fn()} />);
    await user.type(screen.getByRole("textbox", { name: "Message" }), "   {Enter}");
    expect(onSend).not.toHaveBeenCalled();
    expect(screen.getByRole("button", { name: "Send message" })).toBeDisabled();
  });

  it("shows a counter near the limit and blocks sending past it", async () => {
    const user = userEvent.setup();
    const onSend = vi.fn();
    render(<Composer busy={false} onSend={onSend} onStop={vi.fn()} />);
    const field = screen.getByRole("textbox", { name: "Message" });
    expect(screen.queryByTestId("char-counter")).not.toBeInTheDocument();
    await user.click(field);
    await user.paste("a".repeat(3700));
    expect(screen.getByTestId("char-counter")).toHaveTextContent("300 left");
    await user.paste("a".repeat(400));
    expect(screen.getByTestId("char-counter")).toHaveTextContent("100 over the limit");
    await user.keyboard("{Enter}");
    expect(onSend).not.toHaveBeenCalled();
  });

  it("swaps send for stop while a reply streams", async () => {
    const user = userEvent.setup();
    const onStop = vi.fn();
    render(<Composer busy onSend={vi.fn()} onStop={onStop} />);
    expect(screen.queryByRole("button", { name: "Send message" })).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Stop reply" }));
    expect(onStop).toHaveBeenCalledOnce();
  });

  it("mounts the voice slot", () => {
    render(<Composer busy={false} onSend={vi.fn()} onStop={vi.fn()} voiceSlot={<span>voice here</span>} />);
    const slot = screen.getByText("voice here").closest('[data-slot="voice-toggle"]');
    expect(slot).not.toBeNull();
  });
});

describe("announcement", () => {
  it("announces state while live and the full reply once complete, never partial text", () => {
    const done = replayFixture("policy_answer");
    expect(announcement(done)).toMatch(/^Assistant replied: /);
    const live = { ...done, turns: [{ ...done.turns[0]!, phase: "running" as const }] };
    expect(announcement(live)).toBe("Assistant is replying.");
  });
});
