/** Applies tool chaos flags to a script, the way the real tool registry would behave. */

import type { ChaosFlags } from "@/contract/protocol";

import type { TimedEvent } from "./script";

function targets(chaos: ChaosFlags, toolName: string): boolean {
  return chaos.tool_failure_target === null || chaos.tool_failure_target === toolName;
}

/** `tool_slow_ms`: every targeted tool call takes that much longer to finish. */
function slowTools(script: TimedEvent[], chaos: ChaosFlags): void {
  for (const item of script) {
    const event = item.event;
    if (event.type === "tool.finished" && targets(chaos, event.record.name)) {
      item.delayMs += chaos.tool_slow_ms;
      event.record.latency_ms += chaos.tool_slow_ms;
    } else if (event.type === "trace") {
      for (const record of event.trace.tool_calls) {
        if (targets(chaos, record.name)) {
          record.latency_ms += chaos.tool_slow_ms;
        }
      }
    }
  }
}

/** `tool_failure: once`: the first targeted call fails its first attempt, then succeeds. */
function failFirstAttempt(script: TimedEvent[], chaos: ChaosFlags): TimedEvent[] {
  const index = script.findIndex(
    (item) => item.event.type === "tool.started" && targets(chaos, item.event.name),
  );
  const started = script[index]?.event;
  if (!started || started.type !== "tool.started") {
    return script;
  }
  const base = { seq: 0, ts: 0, turn_id: started.turn_id };
  const retry: TimedEvent[] = [
    {
      delayMs: 220,
      event: {
        ...base,
        type: "tool.progress",
        call_id: started.call_id,
        name: started.name,
        message: "Attempt 1 failed, retrying",
        pct: null,
      },
    },
    {
      delayMs: 20,
      event: {
        ...base,
        type: "fallback",
        record: {
          reason: "tool_failure",
          from_target: started.name,
          to_target: "retry",
          user_notice: null,
        },
      },
    },
    {
      delayMs: 260,
      event: { ...started, attempt: 2 },
    },
  ];
  const out = [...script.slice(0, index + 1), ...retry, ...script.slice(index + 1)];
  for (const item of out) {
    const event = item.event;
    if (event.type === "tool.finished" && event.record.call_id === started.call_id) {
      event.record.attempts = 2;
    } else if (event.type === "trace") {
      for (const record of event.trace.tool_calls) {
        if (record.call_id === started.call_id) {
          record.attempts = 2;
        }
      }
      event.trace.fallbacks.push({
        reason: "tool_failure",
        from_target: started.name,
        to_target: "retry",
        user_notice: null,
      });
    }
  }
  return out;
}

/** The script is owned by the caller and is modified in place where possible. */
export function applyToolChaos(script: TimedEvent[], chaos: ChaosFlags): TimedEvent[] {
  if (chaos.tool_slow_ms > 0) {
    slowTools(script, chaos);
  }
  return chaos.tool_failure === "once" ? failFirstAttempt(script, chaos) : script;
}
