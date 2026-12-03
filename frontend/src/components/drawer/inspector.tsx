"use client";

import { Download, X } from "lucide-react";
import { Dialog, Tabs } from "radix-ui";
import { useId, type ReactNode } from "react";

import { useChat } from "@/components/chat/store-context";
import { Button } from "@/components/ui/button";
import { useMediaQuery } from "@/lib/use-media-query";
import { DRAWER_TABS, type DrawerTab } from "@/state/store";
import type { TurnView } from "@/state/types";

import { ChaosPanel } from "./chaos-panel";
import { GuardrailsTab } from "./guardrails-tab";
import { inspect, type Inspection } from "./inspection";
import { LlmTab } from "./llm-tab";
import { PromptTab } from "./prompt-tab";
import { RetrievalTab } from "./retrieval-tab";
import { SessionTotalsGrid } from "./session-totals";
import { TimelineTab } from "./timeline-tab";
import { ToolsTab } from "./tools-tab";

export const INSPECTOR_TITLE_ID = "inspector-title";

const TAB_LABELS: Record<DrawerTab, string> = {
  timeline: "Timeline",
  llm: "LLM calls",
  retrieval: "Retrieval",
  tools: "Tools",
  prompt: "Prompt",
  guardrails: "Guardrails",
};

function isDrawerTab(value: string): value is DrawerTab {
  return (DRAWER_TABS as readonly string[]).includes(value);
}

function turnLabel(turn: TurnView, index: number): string {
  const text = turn.user.text.length > 36 ? `${turn.user.text.slice(0, 36)}...` : turn.user.text;
  return `Turn ${index + 1}: ${text}`;
}

/** Saves the raw trace as a JSON file. */
function downloadTrace(inspection: Inspection) {
  const trace = inspection.trace;
  if (!trace) {
    return;
  }
  const url = URL.createObjectURL(new Blob([JSON.stringify(trace, null, 2)], { type: "application/json" }));
  const link = document.createElement("a");
  link.href = url;
  link.download = `trace-${trace.turn_id}.json`;
  link.click();
  URL.revokeObjectURL(url);
}

function TabPanel({ tab, inspection }: { tab: DrawerTab; inspection: Inspection }) {
  switch (tab) {
    case "timeline":
      return <TimelineTab inspection={inspection} />;
    case "llm":
      return <LlmTab inspection={inspection} />;
    case "retrieval":
      return <RetrievalTab inspection={inspection} />;
    case "tools":
      return <ToolsTab inspection={inspection} />;
    case "prompt":
      return <PromptTab inspection={inspection} />;
    case "guardrails":
      return <GuardrailsTab inspection={inspection} />;
  }
}

function InspectorBody({ onClose, title }: { onClose: () => void; title: ReactNode }) {
  const conversation = useChat((state) => state.conversation);
  const drawer = useChat((state) => state.drawer);
  const chaosEnabled = useChat((state) => state.config?.chaos_enabled ?? false);
  const selectTurn = useChat((state) => state.selectTurn);
  const setTab = useChat((state) => state.setDrawerTab);
  const selectId = useId();

  const { turns } = conversation;
  const selected = turns.find((turn) => turn.id === drawer.turnId) ?? turns.at(-1);
  const inspection = selected ? inspect(selected) : null;

  return (
    <div className="flex h-full min-h-0 flex-col">
      <div className="flex h-14 shrink-0 items-center justify-between gap-2 border-b border-line px-4">
        {title}
        <Button variant="ghost" size="icon" aria-label="Close inspector" onClick={onClose}>
          <X aria-hidden />
        </Button>
      </div>
      <div className="min-h-0 flex-1 overflow-y-auto">
        <div className="grid grid-cols-[minmax(0,1fr)] gap-4 px-4 py-4">
          <SessionTotalsGrid totals={conversation.totals} />
          {chaosEnabled ? <ChaosPanel /> : null}
          {inspection && selected ? (
            <>
              <div className="grid gap-1">
                <label htmlFor={selectId} className="text-2xs font-medium tracking-wide text-fg-subtle uppercase">
                  Inspect turn
                </label>
                <select
                  id={selectId}
                  value={selected.id}
                  onChange={(event) => selectTurn(event.target.value === turns.at(-1)?.id ? null : event.target.value)}
                  className="h-8 w-full rounded-md border border-line-strong bg-surface px-2 text-xs"
                >
                  {turns.map((turn, index) => (
                    <option key={turn.id} value={turn.id}>
                      {turnLabel(turn, index)}
                    </option>
                  ))}
                </select>
              </div>
              <Tabs.Root
                value={drawer.tab}
                onValueChange={(value) => {
                  if (isDrawerTab(value)) {
                    setTab(value);
                  }
                }}
              >
                <Tabs.List
                  aria-label="Trace sections"
                  className="-mx-4 flex gap-1 overflow-x-auto border-b border-line px-4"
                >
                  {DRAWER_TABS.map((tab) => (
                    <Tabs.Trigger
                      key={tab}
                      value={tab}
                      className="-mb-px shrink-0 border-b-2 border-transparent px-2.5 py-2 text-xs font-medium text-fg-muted hover:text-fg data-[state=active]:border-accent data-[state=active]:text-fg"
                    >
                      {TAB_LABELS[tab]}
                    </Tabs.Trigger>
                  ))}
                </Tabs.List>
                {DRAWER_TABS.map((tab) => (
                  <Tabs.Content key={tab} value={tab} className="pt-4">
                    <TabPanel tab={tab} inspection={inspection} />
                  </Tabs.Content>
                ))}
              </Tabs.Root>
              <Button
                size="sm"
                className="justify-self-start"
                disabled={!inspection.trace}
                onClick={() => downloadTrace(inspection)}
              >
                <Download aria-hidden />
                Download trace JSON
              </Button>
            </>
          ) : (
            <p className="rounded-lg border border-dashed border-line-strong px-3 py-4 text-xs text-fg-subtle">
              Send a message to see its trace here.
            </p>
          )}
        </div>
      </div>
    </div>
  );
}

export interface InspectorProps {
  open: boolean;
  onClose: () => void;
}

/**
 * The observability drawer. Docked beside the conversation on wide screens, a modal overlay
 * on small ones, where Radix traps focus and returns it to the toggle on close.
 */
export function Inspector({ open, onClose }: InspectorProps) {
  const docked = useMediaQuery("(min-width: 1024px)");
  if (!open) {
    return null;
  }
  if (docked) {
    return (
      <aside
        id="inspector"
        aria-labelledby={INSPECTOR_TITLE_ID}
        onKeyDown={(event) => {
          if (event.key === "Escape") {
            onClose();
          }
        }}
        className="w-[26rem] shrink-0 border-l border-line bg-surface"
      >
        <InspectorBody
          onClose={onClose}
          title={
            <h2 id={INSPECTOR_TITLE_ID} tabIndex={-1} className="text-sm font-semibold outline-none">
              Inspector
            </h2>
          }
        />
      </aside>
    );
  }
  return (
    <Dialog.Root open onOpenChange={(next) => (next ? undefined : onClose())}>
      <Dialog.Portal>
        <Dialog.Overlay className="fixed inset-0 z-40 animate-fade-in bg-fg/40" />
        <Dialog.Content
          id="inspector"
          aria-describedby={undefined}
          className="fixed inset-y-0 right-0 z-50 w-full max-w-md animate-slide-in border-l border-line bg-surface shadow-panel"
        >
          <InspectorBody
            onClose={onClose}
            title={
              <Dialog.Title id={INSPECTOR_TITLE_ID} className="text-sm font-semibold">
                Inspector
              </Dialog.Title>
            }
          />
        </Dialog.Content>
      </Dialog.Portal>
    </Dialog.Root>
  );
}
