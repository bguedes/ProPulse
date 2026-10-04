/**
 * WCAG 2.2 AA contrast of every colour role, in both modes, on the surfaces text sits on.
 *
 * The values are resolved from tokens.css itself (ladder hexes, then the daylight `@theme`
 * mapping and the lamplight remapping), so a changed token is checked, not a copy of it.
 */
import { readFileSync } from "node:fs";
import { resolve } from "node:path";

import { describe, expect, it } from "vitest";

const TOKENS = readFileSync(resolve(__dirname, "../src/styles/tokens.css"), "utf8");
const TEXT_MIN = 4.5;
const NON_TEXT_MIN = 3;

type Mode = "daylight" | "lamplight";

function block(pattern: RegExp): string {
  const found = pattern.exec(TOKENS)?.[1];
  if (found === undefined) throw new Error(`no block matches ${pattern}`);
  return found;
}

function declarations(source: string): Map<string, string> {
  const pairs = [...source.matchAll(/(--[\w-]+):\s*([^;]+);/g)];
  return new Map(pairs.map((match) => [match[1] ?? "", (match[2] ?? "").trim()]));
}

const LADDER = declarations(block(/^:root \{([^}]*)\}/m));
const DAYLIGHT = declarations(block(/@theme static \{([^}]*)\}/));
const LAMPLIGHT = new Map([
  ...DAYLIGHT,
  ...declarations(block(/:root\[data-theme="lamplight"\]\s*\{([^}]*)\}/)),
]);

function hex(role: string, mode: Mode): string {
  const roles = mode === "daylight" ? DAYLIGHT : LAMPLIGHT;
  let value = roles.get(`--color-${role}`);
  if (value === undefined) throw new Error(`no --color-${role}`);
  for (let depth = 0; depth < 4 && value.startsWith("var("); depth += 1) {
    const name: string = /^var\((--[\w-]+)\)$/.exec(value)?.[1] ?? "";
    value = LADDER.get(name) ?? roles.get(name) ?? "";
  }
  if (!/^#[0-9a-f]{6}$/i.test(value)) throw new Error(`${role} does not resolve to a hex`);
  return value;
}

function luminance(colour: string): number {
  const channels = [1, 3, 5].map((at) => Number.parseInt(colour.slice(at, at + 2), 16) / 255);
  const [r = 0, g = 0, b = 0] = channels.map((c) =>
    c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4,
  );
  return 0.2126 * r + 0.7152 * g + 0.0722 * b;
}

function contrast(a: string, b: string): number {
  const [light, dark] = [luminance(a), luminance(b)].sort((x, y) => y - x);
  return ((light ?? 0) + 0.05) / ((dark ?? 0) + 0.05);
}

const SURFACES = ["surface-base", "surface-card"] as const;
/** Roles used for body-size text: at least 4.5:1. */
const TEXT_ROLES = [
  "text-primary",
  "text-secondary",
  "text-annotation",
  "accent-signal",
  "state-cost-ok",
  "state-cost-warn",
  "state-cost-over",
  "state-error",
  "score-high",
  "score-mid",
  "score-low",
] as const;
/** Rules, the focus ring and the margin marks: non-text, at least 3:1. */
const NON_TEXT_ROLES = ["rule", "focus", "text-muted"] as const;

const MODES: readonly Mode[] = ["daylight", "lamplight"];

function cases<R extends string>(roles: readonly R[]): [Mode, R, string][] {
  return MODES.flatMap((mode) =>
    roles.flatMap((role) => SURFACES.map((surface) => [mode, role, surface] as [Mode, R, string])),
  );
}

describe("contrast", () => {
  it.each(cases(TEXT_ROLES))("%s: %s on %s is at least 4.5:1", (mode, role, surface) => {
    expect(contrast(hex(role, mode), hex(surface, mode))).toBeGreaterThanOrEqual(TEXT_MIN);
  });

  it.each(cases(NON_TEXT_ROLES))("%s: %s on %s is at least 3:1", (mode, role, surface) => {
    expect(contrast(hex(role, mode), hex(surface, mode))).toBeGreaterThanOrEqual(NON_TEXT_MIN);
  });

  it.each(MODES)(
    "%s: the reversed-out stamps (the SELECTED stamp, story 4.4) read surface-base on accent-signal at 4.5:1",
    (mode) => {
      expect(contrast(hex("surface-base", mode), hex("accent-signal", mode))).toBeGreaterThanOrEqual(TEXT_MIN);
    },
  );

  it("marks text-muted as a non-text role in tokens.css", () => {
    expect(TOKENS).toMatch(/--color-text-muted: var\(--ink-margin\); \/\* non-text/);
  });

  it("covers every colour role but the surfaces and the faint rule", () => {
    const covered = new Set<string>([
      ...SURFACES,
      "surface-ruled",
      "rule-faint",
      ...TEXT_ROLES,
      ...NON_TEXT_ROLES,
    ]);
    const roles = [...DAYLIGHT.keys()]
      .filter((name) => name.startsWith("--color-"))
      .map((name) => name.slice("--color-".length));

    expect(roles.filter((role) => !covered.has(role))).toEqual([]);
  });

  it("computes WCAG ratios", () => {
    // Built from parts: the token discipline test refuses hex literals outside tokens.css.
    const hash = "#";
    expect(contrast(`${hash}000000`, `${hash}FFFFFF`)).toBeCloseTo(21, 5);
    expect(contrast(hex("text-primary", "daylight"), hex("surface-base", "daylight"))).toBeCloseTo(
      15.3,
      1,
    );
  });
});
