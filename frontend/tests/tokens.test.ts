/**
 * Token discipline: tokens.css is the only place a literal colour appears, and nothing casts a
 * shadow, blurs, fades through a gradient or rounds beyond 4px. The scan covers every .ts, .tsx
 * and .css file of the frontend except tokens.css itself and this file, whose patterns would
 * match themselves.
 */
import { readdirSync, readFileSync } from "node:fs";
import { extname, join, relative, resolve } from "node:path";

import { describe, expect, it } from "vitest";

const ROOT = resolve(__dirname, "..");
const TOKENS = join(ROOT, "src", "styles", "tokens.css");
const SELF = resolve(__filename);
const SKIPPED_DIRS = new Set(["node_modules", "dist", "coverage"]);
const SCANNED = new Set([".ts", ".tsx", ".css"]);
const MAX_RADIUS_PX = 4;
const PX_PER_REM = 16;

interface Rule {
  name: string;
  find: (source: string) => string[];
}

function matches(pattern: RegExp): (source: string) => string[] {
  return (source) => [...source.matchAll(pattern)].map((match) => match[0]);
}

function radiusAbove4px(source: string): string[] {
  const found: string[] = [];
  for (const match of source.matchAll(/border(?:-[a-z]+)*-radius\s*:\s*([^;}]+)/gi)) {
    for (const length of (match[1] ?? "").matchAll(/([\d.]+)(px|rem|em|%)/gi)) {
      const value = Number(length[1]);
      const unit = (length[2] ?? "").toLowerCase();
      const px = unit === "px" ? value : unit === "%" ? Infinity : value * PX_PER_REM;
      if (value > 0 && px > MAX_RADIUS_PX) found.push(match[0]);
    }
  }
  for (const match of source.matchAll(/\brounded(?:-[a-z]{1,2})?-\[([\d.]+)(px|rem|em|%)\]/gi)) {
    const value = Number(match[1]);
    const unit = (match[2] ?? "").toLowerCase();
    const px = unit === "px" ? value : unit === "%" ? Infinity : value * PX_PER_REM;
    if (px > MAX_RADIUS_PX) found.push(match[0]);
  }
  return found;
}

const RULES: readonly Rule[] = [
  { name: "hex colour", find: matches(/#(?:[0-9a-f]{8}|[0-9a-f]{6}|[0-9a-f]{3,4})\b/gi) },
  {
    name: "functional colour",
    find: matches(/\b(?:rgba?|hsla?|hwb|lab|lch|oklab|oklch|color-mix)\(/gi),
  },
  { name: "box-shadow", find: matches(/box-shadow|\b(?:drop-|inset-|text-)?shadow-(?!none\b)[\w[]/gi) },
  { name: "backdrop-filter or blur", find: matches(/backdrop-filter|\bbackdrop-[\w[]|\bblur(?:-[\w[]+|\()/gi) },
  {
    name: "gradient",
    find: matches(/\b(?:repeating-)?(?:linear|radial|conic)-gradient\(|\bbg-(?:gradient|linear|radial|conic)-/gi),
  },
  { name: "radius above 4px", find: radiusAbove4px },
  { name: "radius utility above 4px", find: matches(/\brounded(?:-[a-z]{1,2})?-(?:lg|xl|[2-4]xl|full)\b/gi) },
  { name: "literal arbitrary length", find: matches(/-\[(?:length:)?[\d.]+(?:px|rem|em)\]/gi) },
];

function sourceFiles(dir: string): string[] {
  return readdirSync(dir, { withFileTypes: true }).flatMap((entry) => {
    const path = join(dir, entry.name);
    if (entry.isDirectory()) return SKIPPED_DIRS.has(entry.name) ? [] : sourceFiles(path);
    return SCANNED.has(extname(entry.name)) ? [path] : [];
  });
}

function violations(source: string): string[] {
  return RULES.flatMap((rule) => rule.find(source).map((hit) => `${rule.name}: ${hit}`));
}

describe("token discipline", () => {
  const files = sourceFiles(ROOT).filter((path) => path !== TOKENS && path !== SELF);

  it("scans the components, the styles and the configuration", () => {
    const scanned = files.map((path) => relative(ROOT, path).replaceAll("\\", "/"));

    expect(scanned).toEqual(
      expect.arrayContaining([
        "src/App.tsx",
        "src/components/Masthead.tsx",
        "src/components/ThemeToggle.tsx",
        "src/components/ResizeNotice.tsx",
        "src/components/OfferRail.tsx",
        "src/components/OfferRow.tsx",
        "src/components/OfferDetail.tsx",
        "src/components/EmptyState.tsx",
        "src/components/SkeletonRows.tsx",
        "src/components/WatcherButton.tsx",
        "src/styles/app.css",
        "vite.config.ts",
      ]),
    );
    expect(scanned.some((path) => path.includes("node_modules/"))).toBe(false);
  });

  it.each(sourceFiles(ROOT).filter((path) => path !== TOKENS && path !== SELF))(
    "%s holds no literal colour, shadow, blur, gradient or radius above 4px",
    (path) => {
      expect(violations(readFileSync(path, "utf8"))).toEqual([]);
    },
  );

  it.each([
    ["a hex literal", `color: ${"#"}C63F1B;`],
    ["a short hex literal", `className="text-[${"#"}fff]"`],
    ["rgb()", `color: ${"rgb"}(0 0 0);`],
    ["rgba()", `color: ${"rgba"}(0, 0, 0, 0.5);`],
    ["hsl()", `color: ${"hsl"}(10 50% 50%);`],
    ["a box-shadow", `${"box"}-shadow: 0 1px 0 var(--color-rule);`],
    ["a shadow utility", `className="${"shadow"}-md"`],
    ["a backdrop-filter", `${"backdrop"}-filter: none;`],
    ["a blur utility", `className="${"blur"}-sm"`],
    ["a gradient", `background: ${"linear"}-gradient(var(--a), var(--b));`],
    ["a 6px radius", `border-${"radius"}: 6px;`],
    ["a 0.5rem radius", `border-${"radius"}: 0.5rem;`],
    ["a round radius", `border-${"radius"}: 50%;`],
    ["a large radius utility", `className="${"rounded"}-lg"`],
    ["a full radius utility", `className="${"rounded"}-full"`],
    ["an arbitrary radius utility", `className="${"rounded"}-[8px]"`],
    ["a literal arbitrary width", `className="max-w-${"["}480px]"`],
    ["a literal arbitrary border", `className="border-l-${"["}3px]"`],
  ])("catches %s", (_, source) => {
    expect(violations(source)).not.toEqual([]);
  });

  it.each([
    ["the 4px radius", `border-${"radius"}: 4px;`],
    ["the 2px radius", `className="${"rounded"}-sm"`],
    ["a token", "color: var(--color-accent-signal);"],
    ["an id selector", "#root { min-height: 100%; }"],
  ])("allows %s", (_, source) => {
    expect(violations(source)).toEqual([]);
  });
});

describe("tokens.css", () => {
  const tokens = readFileSync(TOKENS, "utf8");
  const lamplight = /:root\[data-theme="lamplight"\]\s*\{([^}]*)\}/.exec(tokens)?.[1] ?? "";
  const osDark =
    /@media \(prefers-color-scheme: dark\)\s*\{\s*:root:not\(\[data-theme\]\)\s*\{([^}]*)\}/.exec(
      tokens,
    )?.[1] ?? "";
  const theme = /@theme static \{([^}]*)\}/.exec(tokens)?.[1] ?? "";
  const declared = (block: string): string[] =>
    [...block.matchAll(/(--[\w-]+):/g)].map((match) => match[1] ?? "").sort();
  const colourRoles = declared(theme).filter((name) => name.startsWith("--color-"));

  it("gives every colour role a lamplight value", () => {
    expect(colourRoles.length).toBeGreaterThan(15);
    expect(declared(lamplight)).toEqual(colourRoles);
  });

  it("applies the same lamplight values to a dark OS before the script runs", () => {
    expect(osDark).not.toBe("");
    expect(declared(osDark)).toEqual(declared(lamplight));
    const normalise = (block: string) => block.replace(/\s+/g, " ").trim();
    expect(normalise(osDark)).toBe(normalise(lamplight));
  });

  it.each([
    ["--ink", "#1B1A17"],
    ["--paper", "#F5F0E4"],
    ["--paper-aged", "#EDE6D3"],
    ["--paper-ruled", "#E4DAC1"],
    ["--vermillion", "#BA3B19"],
    ["--ink-faded", "#746549"],
    ["--ink-margin", "#91826A"],
    ["--ink-mid", "#4A4640"],
    ["--cost-warn", "#81631E"],
    ["--ink-dark", "#F5F0E4"],
    ["--paper-dark", "#1B1A17"],
    ["--paper-aged-dark", "#26241F"],
    ["--paper-ruled-dark", "#3A3630"],
    ["--vermillion-dark", "#E36343"],
    ["--ink-faded-dark", "#B5A98B"],
    ["--ink-margin-dark", "#8A806E"],
    ["--ink-mid-dark", "#D9CFB8"],
    ["--cost-warn-dark", "#D4A64A"],
  ])("carries %s: %s", (name, value) => {
    expect(tokens).toContain(`${name}: ${value};`);
  });

  it.each([
    ["surface-base", "paper"],
    ["surface-card", "paper-aged"],
    ["surface-ruled", "paper-ruled"],
    ["text-primary", "ink"],
    ["text-secondary", "ink-mid"],
    ["text-annotation", "ink-faded"],
    ["text-muted", "ink-margin"],
    ["rule", "ink"],
    ["rule-faint", "paper-ruled"],
    ["accent-signal", "vermillion"],
    ["focus", "vermillion"],
    ["state-cost-ok", "ink-faded"],
    ["state-cost-warn", "cost-warn"],
    ["state-cost-over", "vermillion"],
    ["state-error", "vermillion"],
    ["score-high", "vermillion"],
    ["score-mid", "ink"],
    ["score-low", "ink-faded"],
  ])("maps %s onto %s by daylight and its dark step by lamplight", (role, step) => {
    expect(tokens).toContain(`--color-${role}: var(--${step});`);
    expect(lamplight).toContain(`--color-${role}: var(--${step}-dark);`);
  });

  it("carries the three font stacks", () => {
    expect(tokens).toContain('--font-serif: Georgia, Cambria, "Times New Roman", serif;');
    expect(tokens).toContain(
      '--font-sans: system-ui, -apple-system, "Segoe UI", Roboto, sans-serif;',
    );
    expect(tokens).toContain('--font-mono: "SF Mono", Menlo, Consolas, "Courier New", monospace;');
  });

  it.each([
    ["masthead", "26px", "700", "0.02em", null],
    ["dossier-title", "32px", "700", "-0.01em", "1.15"],
    ["body-prose", "15px", "400", null, "1.55"],
    ["body-narrative", "14px", "400", null, "1.65"],
    ["section-label", "11px", "400", "0.2em", null],
    ["data-tag", "10px", "400", "0.15em", null],
  ])("carries the %s step of the ramp", (step, size, weight, tracking, leading) => {
    expect(tokens).toContain(`--text-${step}: ${size};`);
    expect(tokens).toContain(`--text-${step}--font-weight: ${weight};`);
    if (tracking !== null) expect(tokens).toContain(`--text-${step}--letter-spacing: ${tracking};`);
    if (leading !== null) expect(tokens).toContain(`--text-${step}--line-height: ${leading};`);
  });

  const RAMP = [
    "masthead",
    "dossier-title",
    "body-prose",
    "body-narrative",
    "section-label",
    "data-tag",
  ];
  const HELPERS = [
    "card-title",
    "card-employer",
    "score-numeric",
    "masthead-meta",
    "row-meta",
    "score-caption",
    "candidate-name",
    "margin-annotation",
  ];
  const sizes = [...theme.matchAll(/--text-([\w-]+?):\s*([^;]+);/g)]
    .filter((match) => !(match[1] ?? "").includes("--"))
    .map((match) => match[1] ?? "");

  it("keeps the ramp at exactly six steps, the helper sizes apart", () => {
    expect(RAMP).toHaveLength(6);
    expect(sizes.slice(0, 6)).toEqual(RAMP);
    expect(sizes.slice(6)).toEqual(HELPERS);
  });

  it.each([
    ["card-title", "15px", "700"],
    ["card-employer", "13px", "400"],
    ["score-numeric", "22px", "700"],
    ["masthead-meta", "12px", "400"],
    ["row-meta", "11px", "400"],
    ["score-caption", "9px", "400"],
    ["candidate-name", "17px", "700"],
    ["margin-annotation", "12px", "400"],
  ])("carries the %s helper size", (name, size, weight) => {
    expect(theme).toContain(`--text-${name}: ${size};`);
    expect(theme).toContain(`--text-${name}--font-weight: ${weight};`);
  });

  it("carries the spacing scale, the rail, the measure and the radii", () => {
    const spacing = ["0px", "4px", "8px", "12px", "16px", "24px", "32px", "48px"];
    spacing.forEach((value, step) => expect(tokens).toContain(`--spacing-${step}: ${value};`));
    expect(tokens).toContain("--spacing-rail: 380px;");
    expect(tokens).toContain("--spacing-measure: 72ch;");
    expect(tokens).toContain("--spacing-row-y: 14px;");
    expect(tokens).toContain("--spacing-tab: 40px;");
    expect(tokens).toContain("--radius-none: 0px;");
    expect(tokens).toContain("--radius-sm: 2px;");
    expect(tokens).toContain("--radius-md: 4px;");
  });

  it("drops Tailwind's default theme", () => {
    expect(tokens).toMatch(/@theme static \{\s*--\*: initial;/);
  });
});
