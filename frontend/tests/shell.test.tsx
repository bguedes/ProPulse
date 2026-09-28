import { readFileSync } from "node:fs";
import { resolve } from "node:path";

import { render, screen, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { App } from "../src/App";
import { fakeSettings, osColourScheme, quietMorning, greenOnboarding } from "./support";

const APP_CSS = readFileSync(resolve(__dirname, "../src/styles/app.css"), "utf8");
const INDEX_HTML = readFileSync(resolve(__dirname, "../index.html"), "utf8");

function renderShell() {
  osColourScheme(false);
  return render(<App onboarding={greenOnboarding()} settings={fakeSettings(null)} morning={quietMorning()} />);
}

describe("the shell", () => {
  it("shows the brand and its subline in the masthead", () => {
    renderShell();

    const masthead = screen.getByRole("banner");
    expect(within(masthead).getByRole("heading", { level: 1 })).toHaveTextContent(/^ProPulse$/);
    expect(within(masthead).getByText("case files · vol. iv · fw 2026")).toBeInTheDocument();
    const toggle = within(masthead).getByRole("button", {
      name: "Daylight — switch to Lamplight",
    });
    expect(toggle).toHaveTextContent(/^DAYLIGHT$/);
    expect(toggle).not.toHaveAttribute("aria-pressed");
  });

  it("puts the Offers rail beside the main landmark, split by a rule", () => {
    renderShell();

    const rail = screen.getByRole("complementary", { name: "Offer rail" });
    const main = screen.getByRole("main");
    expect(within(rail).getByRole("listbox", { name: "Offers" })).toBeInTheDocument();
    expect(screen.queryAllByRole("complementary", { name: "Offers" })).toHaveLength(0); // distinct names
    expect(rail.parentElement).toBe(main.parentElement);
    expect(rail.parentElement?.className).toContain("grid-cols-[var(--spacing-rail)_1fr]");
    expect(rail.className).toContain("border-r");
  });

  it("carries the resize message verbatim, apart from the shell", () => {
    const { container } = renderShell();

    const notice = screen.getByText(
      "ProPulse requires a viewport of at least 1280×800. Please resize your window.",
    );
    expect(notice).toHaveClass("viewport-notice");
    expect(container.querySelector(".viewport-shell")?.contains(notice)).toBe(false);
  });

  it("puts no display utility on the swapped elements, which would outrank the media query", () => {
    const { container } = renderShell();
    const display = /^(?:block|inline|inline-block|flex|inline-flex|grid|inline-grid|hidden|contents|table)$/;

    for (const selector of [".viewport-shell", ".viewport-notice"]) {
      const element = container.querySelector(selector);
      expect(element).not.toBeNull();
      expect([...(element?.classList ?? [])].filter((name) => display.test(name))).toEqual([]);
    }
  });

  it("lets CSS media queries alone swap the shell for the resize message below 1280×800", () => {
    expect(APP_CSS).toMatch(
      /\.viewport-notice\s*\{\s*display:\s*none;\s*\}\s*@media \(width < 1280px\), \(height < 800px\) \{\s*\.viewport-shell\s*\{\s*display:\s*none;\s*\}\s*\.viewport-notice\s*\{\s*display:\s*block;\s*\}/,
    );
  });

  it("draws focus as a 2px outline at -2px, in the focus token", () => {
    expect(APP_CSS).toMatch(
      /:focus-visible\s*\{\s*outline:\s*2px solid var\(--color-focus\);\s*outline-offset:\s*-2px;\s*\}/,
    );
  });

  it("honours prefers-reduced-motion", () => {
    expect(APP_CSS).toContain("@media (prefers-reduced-motion: reduce)");
    expect(APP_CSS).toMatch(/animation:\s*none !important/);
    expect(APP_CSS).toMatch(/transition:\s*none !important/);
  });

  it("declares both colour schemes, a blank favicon and a pending first paint", () => {
    expect(INDEX_HTML).toContain('<meta name="color-scheme" content="light dark">');
    expect(INDEX_HTML).toContain('<link rel="icon" href="data:,">');
    expect(INDEX_HTML).toContain('<html lang="en" data-theme-pending>');
    expect(APP_CSS).toMatch(/:root\[data-theme-pending\] body\s*\{\s*visibility:\s*hidden;\s*\}/);
  });

  it("uses no viewport meta and no webfont", () => {
    expect(INDEX_HTML).not.toMatch(/name=["']viewport["']/);
    expect(INDEX_HTML).not.toMatch(/<link[^>]+(font|googleapis)/i);
    expect(APP_CSS).not.toMatch(/@font-face|@import\s+url\(/);
  });
});
