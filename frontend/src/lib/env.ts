/**
 * Build-time configuration. Next.js inlines NEXT_PUBLIC_* at build time, so each variable
 * is read with a literal property access.
 */

const DEFAULT_API_URL = "http://localhost:8000";

export function normalizeBaseUrl(value: string | undefined): string {
  const trimmed = (value ?? "").trim();
  return (trimmed === "" ? DEFAULT_API_URL : trimmed).replace(/\/+$/, "");
}

export function parseMockSpeed(value: string | undefined): number {
  const speed = Number(value);
  return Number.isFinite(speed) && speed > 0 ? speed : 1;
}

export const API_BASE_URL = normalizeBaseUrl(process.env.NEXT_PUBLIC_API_URL);

/** When true the app talks to the in-browser mock backend instead of the network. */
export const IS_MOCK = process.env.NEXT_PUBLIC_MOCK === "1";

/** Playback speed multiplier for mock streams. 1 keeps the pacing recorded in the fixtures. */
export const MOCK_SPEED = parseMockSpeed(process.env.NEXT_PUBLIC_MOCK_SPEED);
