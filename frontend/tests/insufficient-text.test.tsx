/**
 * An Offer with too little text to score says so (quick fix QF-2): its row's score cell shows the
 * text tag `texte insuffisant` instead of a numeral, `—` or the paused mark, never by colour
 * alone; its accessible name says it; it stays in the default list; and the detail pane's
 * relevance fact names it rather than "not scored yet". A stale Score in the payload never shows.
 */
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import { App } from "../src/App";
import {
  INSUFFICIENT_TEXT_NEXT_STEP,
  INSUFFICIENT_TEXT_TAG,
  relevance,
  spokenScore,
} from "../src/copy/offers";
import { morningApi } from "../src/offers/useMorningList";
import { fakeApp, type FakeApp, offer } from "./morning-support";
import { fakeSettings, greenOnboarding, osColourScheme } from "./support";

function renderApp(app: FakeApp) {
  osColourScheme(false);
  return render(
    <App onboarding={greenOnboarding()} settings={fakeSettings(null)} morning={morningApi(app.fetcher)} />,
  );
}

async function rows(): Promise<HTMLElement[]> {
  const list = await screen.findByRole("listbox", { name: "Offers" });
  await waitFor(() => expect(within(list).queryAllByRole("option").length).toBeGreaterThan(0));
  return within(list).getAllByRole("option");
}

function thinList(): FakeApp {
  return fakeApp([
    offer(1, { score: 80, score_band: "high" }),
    offer(2, { insufficient_text: true, description: null }),
    offer(3),
  ]);
}

const cell = (row: HTMLElement | undefined) => row?.querySelector('[data-part="score"]');

describe("a thin Offer in the rail", () => {
  it("shows the text tag in place of a numeral, with its own style, and says it in its name", async () => {
    renderApp(thinList());

    const [scored, thin, unscored] = await rows();

    expect(cell(thin)).toHaveTextContent(INSUFFICIENT_TEXT_TAG);
    expect(cell(thin)).toHaveAttribute("data-insufficient-text");
    const tag = cell(thin)?.querySelector('[data-part="insufficient-text"]');
    expect(tag).toHaveTextContent("texte insuffisant");
    expect(tag).toHaveClass("border"); // a bordered tag: text plus a style, not a colour alone
    expect(tag).toHaveClass("whitespace-nowrap"); // one line, right-aligned like the numerals
    expect(tag).toHaveAttribute("lang", "fr");
    expect(cell(thin)).toHaveClass("text-right");
    expect(cell(thin)).not.toHaveTextContent("—");
    expect(cell(thin)).not.toHaveTextContent("rel.");
    expect(thin).toHaveAccessibleName("File № 002, Company 2, Role 2, seen 2h, texte insuffisant");

    expect(cell(scored)).toHaveTextContent("80rel.");
    expect(cell(scored)).not.toHaveAttribute("data-insufficient-text");
    expect(cell(unscored)).toHaveTextContent("—rel.");
    expect(unscored).toHaveAccessibleName("File № 003, Company 3, Role 3, seen 2h, not scored yet");
  });

  it("never shows a stale numeral or a pause on a thin Offer", async () => {
    renderApp(
      fakeApp([
        offer(1, {
          insufficient_text: true,
          score: 25,
          score_band: "low",
          paused: { reason: "precondition", retry_on: "2026-10-01" },
        }),
      ]),
    );

    const [row] = await rows();
    expect(cell(row)).toHaveTextContent(INSUFFICIENT_TEXT_TAG);
    expect(cell(row)).not.toHaveTextContent("25");
    expect(cell(row)).not.toHaveAttribute("data-band");
    expect(cell(row)).not.toHaveAttribute("data-paused");
    expect(row).toHaveAccessibleName("File № 001, Company 1, Role 1, seen 2h, texte insuffisant");
  });
});

describe("a thin Offer in the detail pane", () => {
  it("names the missing text in French and gives the next step on one line", async () => {
    const user = userEvent.setup();
    renderApp(thinList());

    const thin = (await rows())[1];
    await user.click(thin as HTMLElement);

    const main = screen.getByRole("main");
    const fact = await within(main).findByText(INSUFFICIENT_TEXT_TAG);
    expect(fact).toHaveAttribute("lang", "fr");
    expect(fact).toHaveClass("whitespace-nowrap");
    expect(fact.parentElement).toHaveTextContent("Relevance: texte insuffisant");
    const next = within(main).getByText("Colle l'annonce ou son URL");
    expect(next).toHaveAttribute("lang", "fr");
    expect(within(main).queryByText("Relevance not scored yet")).toBeNull();
  });

  it("shows no tag nor next step for a scored Offer", async () => {
    const user = userEvent.setup();
    renderApp(thinList());

    await user.click((await rows())[0] as HTMLElement);

    const main = screen.getByRole("main");
    expect(await within(main).findByText("Relevance 80 / 100")).toBeInTheDocument();
    expect(within(main).queryByText(INSUFFICIENT_TEXT_NEXT_STEP)).toBeNull();
  });
});

describe("a thin Offer whose posting was found", () => {
  it("shows the to-confirm state instead of the tag", async () => {
    renderApp(fakeApp([offer(1, { insufficient_text: true, description: null, hydration: "fetched" })]));

    const [row] = await rows();
    expect(row?.querySelector('[data-part="insufficient-text"]')).toBeNull();
    expect(row?.querySelector('[data-part="to-confirm"]')).toHaveTextContent("to confirm");
    expect(cell(row)).toHaveTextContent("—rel.");
    expect(row).toHaveAccessibleName("File № 001, Company 1, Role 1, seen 2h, not scored yet, to confirm");
  });
});

describe("the thin-text copy", () => {
  it("takes precedence over a Score and a pause", () => {
    expect(spokenScore(30, null, true)).toBe("texte insuffisant");
    expect(spokenScore(30, null, false)).toBe("Score 30 out of 100");
    expect(relevance(null)).toBe("Relevance not scored yet");
  });
});
