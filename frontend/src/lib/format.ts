/** Display formatting. Fixed en-US formats so server and client render the same text. */

const integer = new Intl.NumberFormat("en-US", { maximumFractionDigits: 0 });
const compact = new Intl.NumberFormat("en-US", { notation: "compact", maximumFractionDigits: 1 });
const clock = new Intl.DateTimeFormat("en-US", { hour: "numeric", minute: "2-digit" });

export const EMPTY = "n/a";

/** 420 ms, 2.26 s, 1 m 05 s. */
export function formatDuration(ms: number | null | undefined): string {
  if (ms === null || ms === undefined || !Number.isFinite(ms)) {
    return EMPTY;
  }
  if (ms < 1) {
    return ms <= 0 ? "0 ms" : "<1 ms";
  }
  if (ms < 1000) {
    return `${Math.round(ms)} ms`;
  }
  if (ms < 60_000) {
    return `${(ms / 1000).toFixed(ms < 10_000 ? 2 : 1)} s`;
  }
  const minutes = Math.floor(ms / 60_000);
  const seconds = Math.round((ms % 60_000) / 1000);
  return `${minutes} m ${String(seconds).padStart(2, "0")} s`;
}

/** Costs here are fractions of a cent, so small values keep four decimals. */
export function formatUsd(value: number | null | undefined): string {
  if (value === null || value === undefined || !Number.isFinite(value)) {
    return EMPTY;
  }
  if (value === 0) {
    return "$0.00";
  }
  return value < 1 ? `$${value.toFixed(4)}` : `$${value.toFixed(2)}`;
}

export function formatCount(value: number | null | undefined): string {
  return value === null || value === undefined ? EMPTY : integer.format(value);
}

/** 980, 4K, 12.4K. */
export function formatCompact(value: number | null | undefined): string {
  if (value === null || value === undefined) {
    return EMPTY;
  }
  return value < 1000 ? integer.format(value) : compact.format(value);
}

export function formatScore(value: number | null | undefined, digits = 2): string {
  return value === null || value === undefined ? EMPTY : value.toFixed(digits);
}

export function formatClock(iso: string | null | undefined): string {
  if (!iso) {
    return "";
  }
  const time = new Date(iso);
  return Number.isNaN(time.getTime()) ? "" : clock.format(time);
}

/** snake_case or dotted identifiers to words: "needs_confirmation" becomes "Needs confirmation". */
export function humanize(value: string): string {
  const spaced = value.replace(/[_.]+/g, " ").trim();
  return spaced === "" ? "" : spaced.charAt(0).toUpperCase() + spaced.slice(1);
}

export function pluralize(count: number, singular: string, plural = `${singular}s`): string {
  return `${formatCount(count)} ${count === 1 ? singular : plural}`;
}

/** Stable, readable JSON for tool payloads and traces. */
export function prettyJson(value: unknown): string {
  return JSON.stringify(value, null, 2) ?? "";
}
