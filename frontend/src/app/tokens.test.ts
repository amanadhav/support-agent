// @vitest-environment node
import { readFileSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

import { describe, expect, it } from "vitest";

/**
 * Accessibility guard for the colour tokens: every text and background pair the interface
 * uses must meet WCAG 2.1 AA (4.5:1 for text, 3:1 for the focus indicator) in both themes.
 */

const css = readFileSync(
  path.join(path.dirname(fileURLToPath(import.meta.url)), "globals.css"),
  "utf8",
);

type Tokens = Record<string, string>;

function tokensOf(selector: string): Tokens {
  const start = css.indexOf(`${selector} {`);
  if (start === -1) {
    throw new Error(`no ${selector} block in globals.css`);
  }
  const block = css.slice(start, css.indexOf("}", start));
  const tokens: Tokens = {};
  for (const match of block.matchAll(/--([a-z-]+):\s*([^;]+);/g)) {
    if (match[1] && match[2]) {
      tokens[match[1]] = match[2].trim();
    }
  }
  return tokens;
}

/** Relative luminance of an `oklch(L C H)` colour, via linear sRGB. */
function luminance(value: string): number {
  const match = /^oklch\(([\d.]+) ([\d.]+) ([\d.]+)\)$/.exec(value);
  if (!match) {
    throw new Error(`unsupported colour: ${value}`);
  }
  const [lightness, chroma, hue] = [Number(match[1]), Number(match[2]), Number(match[3])];
  const a = chroma * Math.cos((hue * Math.PI) / 180);
  const b = chroma * Math.sin((hue * Math.PI) / 180);
  const l = (lightness + 0.3963377774 * a + 0.2158037573 * b) ** 3;
  const m = (lightness - 0.1055613458 * a - 0.0638541728 * b) ** 3;
  const s = (lightness - 0.0894841775 * a - 1.291485548 * b) ** 3;
  const clamp = (channel: number) => Math.min(1, Math.max(0, channel));
  const red = clamp(4.0767416621 * l - 3.3077115913 * m + 0.2309699292 * s);
  const green = clamp(-1.2684380046 * l + 2.6097574011 * m - 0.3413193965 * s);
  const blue = clamp(-0.0041960863 * l - 0.7034186147 * m + 1.707614701 * s);
  return 0.2126 * red + 0.7152 * green + 0.0722 * blue;
}

function contrast(tokens: Tokens, foreground: string, background: string): number {
  const fg = tokens[foreground];
  const bg = tokens[background];
  if (!fg || !bg) {
    throw new Error(`missing token ${foreground} or ${background}`);
  }
  const [lighter, darker] = [luminance(fg), luminance(bg)].sort((x, y) => y - x) as [number, number];
  return (lighter + 0.05) / (darker + 0.05);
}

const SURFACES = ["canvas", "surface", "raised", "sunken"];

const TEXT_PAIRS: Array<[string, string]> = [
  ...["fg", "fg-muted", "fg-subtle"].flatMap((text) =>
    SURFACES.map((surface): [string, string] => [text, surface]),
  ),
  ["accent-fg", "accent"],
  ["accent-fg", "accent-hover"],
  ...["canvas", "surface", "raised", "sunken", "accent-soft"].map(
    (surface): [string, string] => ["accent-text", surface],
  ),
  ...["success", "warning", "danger"].flatMap((status) =>
    [...SURFACES, `${status}-soft`].map((surface): [string, string] => [status, surface]),
  ),
  ...["accent-soft", "success-soft", "warning-soft", "danger-soft"].flatMap((soft) => [
    ["fg", soft] as [string, string],
    ["fg-muted", soft] as [string, string],
  ]),
];

describe.each([
  ["light", ':root,\n[data-theme="light"]'],
  ["dark", '[data-theme="dark"]'],
])("%s theme", (_name, selector) => {
  const tokens = tokensOf(selector);

  it("defines every colour token", () => {
    const light = tokensOf(':root,\n[data-theme="light"]');
    expect(Object.keys(tokens).sort()).toEqual(Object.keys(light).sort());
  });

  it.each(TEXT_PAIRS)("%s on %s meets AA for text", (foreground, background) => {
    expect(contrast(tokens, foreground, background)).toBeGreaterThanOrEqual(4.5);
  });

  it.each(SURFACES)("the focus ring stands out on %s", (surface) => {
    expect(contrast(tokens, "accent-text", surface)).toBeGreaterThanOrEqual(3);
  });
});

describe("contrast maths", () => {
  it("matches the WCAG reference values for black and white", () => {
    expect(luminance("oklch(1 0 0)")).toBeCloseTo(1, 3);
    expect(luminance("oklch(0 0 0)")).toBeCloseTo(0, 5);
    const tokens = { white: "oklch(1 0 0)", black: "oklch(0 0 0)" };
    expect(contrast(tokens, "black", "white")).toBeCloseTo(21, 1);
  });
});
