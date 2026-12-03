"use client";

import { FlaskConical } from "lucide-react";
import { useId } from "react";

import { useChat } from "@/components/chat/store-context";
import { SwitchField } from "@/components/ui/switch";
import type { ChaosFlags } from "@/contract/protocol";
import { chaosActive } from "@/state/store";

const SWITCHES: {
  key: keyof Pick<
    ChaosFlags,
    | "llm_timeout"
    | "llm_rate_limit"
    | "llm_server_error"
    | "llm_all_down"
    | "retrieval_down"
    | "sticky"
  >;
  label: string;
  description?: string;
}[] = [
  { key: "llm_timeout", label: "Model timeout" },
  { key: "llm_rate_limit", label: "Model rate limit" },
  { key: "llm_server_error", label: "Model server error" },
  {
    key: "llm_all_down",
    label: "All models down",
    description: "Forces the degraded answer path.",
  },
  { key: "retrieval_down", label: "Retrieval down" },
  {
    key: "sticky",
    label: "Keep flags after a turn",
    description: "Otherwise they clear after the next reply.",
  },
];

const FIELD =
  "h-8 w-full rounded-md border border-line-strong bg-surface px-2 text-xs text-fg disabled:opacity-50";

/** Failure injection for the demo: edits the session's ChaosFlags through the chaos endpoint. */
export function ChaosPanel() {
  const chaos = useChat((state) => state.chaos);
  const saving = useChat((state) => state.chaosSaving);
  const error = useChat((state) => state.chaosError);
  const update = useChat((state) => state.updateChaos);
  const failureId = useId();
  const targetId = useId();
  const slowId = useId();
  return (
    <details
      className="group rounded-lg border border-line"
      data-testid="chaos-panel"
    >
      <summary className="flex items-center gap-2 px-3 py-2">
        <FlaskConical aria-hidden className="size-3.5 text-fg-subtle" />
        <span className="text-xs font-semibold">Chaos controls</span>
        <span className="text-2xs text-fg-subtle">
          {chaosActive(chaos) ? "Active" : "Off"}
        </span>
      </summary>
      <div className="grid gap-3 border-t border-line px-3 py-3">
        <div className="grid gap-2.5">
          {SWITCHES.map(({ key, label, description }) => (
            <SwitchField
              key={key}
              label={label}
              description={description}
              checked={chaos[key]}
              disabled={saving}
              onCheckedChange={(checked) => void update({ [key]: checked })}
            />
          ))}
        </div>
        <div className="grid grid-cols-2 gap-2">
          <div className="grid gap-1">
            <label htmlFor={failureId} className="text-2xs text-fg-subtle">
              Tool failure
            </label>
            <select
              id={failureId}
              className={FIELD}
              value={chaos.tool_failure}
              disabled={saving}
              onChange={(event) =>
                void update({
                  tool_failure: event.target
                    .value as ChaosFlags["tool_failure"],
                })
              }
            >
              <option value="off">Off</option>
              <option value="once">Once</option>
              <option value="always">Always</option>
            </select>
          </div>
          <div className="grid gap-1">
            <label htmlFor={slowId} className="text-2xs text-fg-subtle">
              Tool delay (ms)
            </label>
            <input
              key={`slow-${chaos.tool_slow_ms}`}
              id={slowId}
              type="number"
              min={0}
              step={100}
              className={FIELD}
              defaultValue={chaos.tool_slow_ms}
              disabled={saving}
              onBlur={(event) => {
                const value = Math.max(
                  0,
                  Math.round(Number(event.target.value) || 0),
                );
                if (value !== chaos.tool_slow_ms) {
                  void update({ tool_slow_ms: value });
                }
              }}
            />
          </div>
          <div className="col-span-2 grid gap-1">
            <label htmlFor={targetId} className="text-2xs text-fg-subtle">
              Tool to fail (blank for any)
            </label>
            <input
              key={`target-${chaos.tool_failure_target ?? ""}`}
              id={targetId}
              type="text"
              className={FIELD}
              placeholder="refund_charge"
              defaultValue={chaos.tool_failure_target ?? ""}
              disabled={saving}
              onBlur={(event) => {
                const value = event.target.value.trim() || null;
                if (value !== chaos.tool_failure_target) {
                  void update({ tool_failure_target: value });
                }
              }}
            />
          </div>
        </div>
        {error ? (
          <p role="alert" className="text-xs text-danger">
            {error}
          </p>
        ) : null}
      </div>
    </details>
  );
}
