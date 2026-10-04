/**
 * The cross-cutting rules every surface inherits (story 2.9), pinned on the source: the banned
 * interactions, no motion classes, one modal, the retired primitives, and the large viewport.
 */
import { existsSync, readFileSync } from "node:fs";
import { resolve } from "node:path";

import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import { App } from "../src/App";
import { morningApi } from "../src/offers/useMorningList";
import { fakeApp, offer } from "./morning-support";
import { literals, readSource, SRC, sourceFiles } from "./source-scan";
import { fakeSettings, greenOnboarding, osColourScheme } from "./support";

/** The generated API types are not code of ours. */
const CODE = sourceFiles().filter((path) => path !== "api/schema.ts");
const COMPONENTS = CODE.filter((path) => path.endsWith(".tsx"));
const APP_CSS = readFileSync(resolve(SRC, "styles/app.css"), "utf8");

function hits(pattern: RegExp, files: string[] = CODE): string[] {
  return files.filter((path) => pattern.test(readSource(path)));
}

describe("the banned interactions", () => {
  it.each([
    ["drag", /\bdraggable\b|\bonDrag\w*|\bdragstart\b|\bDataTransfer\b/],
    ["infinite scroll", /\bIntersectionObserver\b|\bonScroll\b|["']scroll["']|\bonWheel\b/],
    ["a command palette", /registerChord\(\s*["'](?:mod|ctrl|meta|cmd)/i],
    ["a router", /react-router|\bhistory\.pushState\b|\bwindow\.location\.hash\b/],
  ])("has no %s anywhere in src", (_, pattern) => {
    expect(hits(pattern)).toEqual([]);
  });

  it("has exactly one dialog, the cost cap modal", () => {
    expect(hits(/role=["']dialog["']|role:\s*["']dialog["']/)).toEqual([
      "components/CostCapModal.tsx",
    ]);
    expect(hits(/aria-modal/)).toEqual(["components/CostCapModal.tsx"]);
  });

  it("has no hover-only affordance: no hover:hidden/visible/opacity reveal and no title tooltip", () => {
    const classes = COMPONENTS.flatMap((path) =>
      literals(readSource(path)).flatMap((literal) => literal.text.split(/\s+/)),
    );
    expect(classes.filter((name) => /^(?:group-)?hover:(?:block|flex|visible|opacity-|inline)/.test(name))).toEqual([]);
    expect(hits(/\btitle=\{|\btitle="/, COMPONENTS)).toEqual([]);
  });

  it("registers only the chords of surfaces that exist", () => {
    const chords = CODE.filter((path) => path !== "keyboard/chords.ts").flatMap((path) =>
      [...readSource(path).matchAll(/registerChord\(\s*["']([^"']+)["']/g)].map((m) => m[1]),
    );
    expect(chords).toEqual(["g d"]);
  });
});

describe("the motion budget", () => {
  it("puts no transition, animate- or duration- class on any component", () => {
    const motion = /^(?:[\w-]+:)*!?(?:transition(?:-[\w-]+)?|animate-[\w-]+|duration-[\w-]+|ease-[\w-]+)$/;
    const found = COMPONENTS.flatMap((path) =>
      literals(readSource(path))
        .flatMap((literal) => literal.text.split(/\s+/))
        .filter((name) => motion.test(name))
        .map((name) => `${path}: ${name}`),
    );
    expect(found).toEqual([]);
  });

  it("keeps the reduced-motion rule", () => {
    expect(APP_CSS).toContain("@media (prefers-reduced-motion: reduce)");
    const rules = APP_CSS.replace(/\/\*[\s\S]*?\*\//g, "");
    expect(rules).toMatch(/animation: none !important;/);
    expect(rules).not.toMatch(/transition:(?!\s*none)/);
  });

  it("allows one motion only, the deliberation overlay's slide-in (story 4.4)", () => {
    const rules = APP_CSS.replace(/\/\*[\s\S]*?\*\//g, "");
    expect([...rules.matchAll(/@keyframes\s+([\w-]+)/g)].map((m) => m[1])).toEqual(["ensemble-slide-in"]);
    expect([...rules.matchAll(/animation:\s*([^;]+);/g)].map((m) => m[1]).filter((value) => !value?.startsWith("none"))).toEqual([
      "ensemble-slide-in 160ms ease-out",
    ]);
  });
});

describe("the retired primitives", () => {
  it.each(["components/OnboardingButton.tsx", "components/InlineError.tsx"])(
    "%s is gone",
    (path) => {
      expect(existsSync(resolve(SRC, path))).toBe(false);
    },
  );

  it("hand-rolls no alert: every role=alert is the error banner's", () => {
    expect(hits(/role=["']alert["']/)).toEqual(["components/InlineErrorBanner.tsx"]);
  });

  it("hand-rolls no ghost button: the inverting hover lives in GhostButton and PrimaryButton alone", () => {
    // PrimaryButton is the vermillion primary action (Copy Package, a found posting's
    // confirmation); its hover turns ink like a ghost's.
    expect(hits(/hover:bg-text-primary/, COMPONENTS)).toEqual([
      "components/GhostButton.tsx",
      "components/PrimaryButton.tsx",
    ]);
  });
});

describe("the viewport", () => {
  it("keeps one breakpoint only, the resize notice below 1280×800", () => {
    const queries = [...APP_CSS.matchAll(/@media\s*([^{]+)\{/g)].map((m) => m[1]?.trim());
    expect(queries).toEqual(["(prefers-reduced-motion: reduce)", "(width < 1280px), (height < 800px)"]);
  });

  it("above the design target, keeps the rail at 380px and the prose at 72ch", async () => {
    osColourScheme(false);
    const app = fakeApp([offer(41, { score: 94, score_band: "high", rationale: "Matches." })]);
    render(
      <App onboarding={greenOnboarding()} settings={fakeSettings(null)} morning={morningApi(app.fetcher)} />,
    );
    const list = await screen.findByRole("listbox", { name: "Offers" });
    await userEvent.click(await within(list).findByRole("option"));
    await screen.findByRole("heading", { level: 2, name: "Role 41" });

    const rail = screen.getByRole("complementary", { name: "Offer rail" });
    const columns = rail.parentElement?.className ?? "";
    expect(columns).toContain("grid-cols-[var(--spacing-rail)_1fr]");
    expect(columns).not.toMatch(/\b(?:sm|md|lg|xl|2xl):/);
    const sections = screen.getByRole("main").querySelectorAll("section");
    expect(sections.length).toBeGreaterThan(0);
    for (const section of sections) expect(section).toHaveClass("max-w-[var(--spacing-measure)]");
  });

  it("uses no responsive variant anywhere: larger screens get margin, not density", () => {
    const classes = COMPONENTS.flatMap((path) =>
      literals(readSource(path)).flatMap((literal) => literal.text.split(/\s+/)),
    );
    expect(classes.filter((name) => /^(?:sm|md|lg|xl|2xl|min-\[|max-\[)[^:]*:/.test(name))).toEqual([]);
  });
});
