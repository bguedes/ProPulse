/**
 * A paused Offer says why, and when it will be tried again (epic-2 review J5 / D4): the row's
 * score cell shows a paused mark captioned `paused` instead of `—` / `rel.`, its accessible name
 * says "paused" and why, and the detail pane's relevance names the reason and the retry.
 */
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterAll, afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";

import { App } from "../src/App";
import { calendarDay, pauseReason, relevance, spokenScore } from "../src/copy/offers";
import { morningApi } from "../src/offers/useMorningList";
import { fakeApp, type FakeApp, offer } from "./morning-support";
import { fakeSettings, greenOnboarding, osColourScheme } from "./support";

const TODAY = new Date("2026-09-28T12:00:00Z");
const OCTOBER = "2026-10-01";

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

function parked(): FakeApp {
  return fakeApp([
    offer(1, { score: 80, score_band: "high" }),
    offer(2, { paused: { reason: "cost_cap", retry_on: OCTOBER } }),
    offer(3, { paused: { reason: "max_failures", retry_on: OCTOBER } }),
    offer(4, { paused: { reason: "precondition", retry_on: OCTOBER } }),
    offer(5),
  ]);
}

beforeEach(() => {
  vi.useFakeTimers({ toFake: ["Date"] });
  vi.setSystemTime(TODAY);
});

afterEach(() => {
  vi.useRealTimers();
});

describe("a paused Offer in the rail", () => {
  it("shows a paused mark captioned `paused` and says why in its name", async () => {
    renderApp(parked());

    const [scored, capped, failed, missing, waiting] = await rows();
    const cell = (row: HTMLElement | undefined) => row?.querySelector('[data-part="score"]');

    expect(cell(capped)).toHaveTextContent("‖paused");
    expect(cell(capped)).toHaveAttribute("data-paused", "cost_cap");
    expect(capped).toHaveAccessibleName(
      "File № 002, Company 2, Role 2, seen 2h, paused, cost cap reached, retried on 1 October, or raise the cap and restart",
    );
    expect(failed).toHaveAccessibleName(
      "File № 003, Company 3, Role 3, seen 2h, paused, scoring failed 3 times, retried on 1 October",
    );
    expect(missing).toHaveAccessibleName(
      "File № 004, Company 4, Role 4, seen 2h, paused, waiting for criteria or CV, retried when they change or on 1 October",
    );
    expect(cell(waiting)).toHaveTextContent("—rel.");
    expect(cell(waiting)).not.toHaveAttribute("data-paused");
    expect(waiting).toHaveAccessibleName("File № 005, Company 5, Role 5, seen 2h, not scored yet");
    expect(cell(scored)).toHaveTextContent("80rel.");
  });

  it("never shows a scored Offer as paused", async () => {
    renderApp(
      fakeApp([
        offer(1, {
          score: 70,
          score_band: "mid",
          paused: { reason: "precondition", retry_on: OCTOBER },
        }),
      ]),
    );

    const [row] = await rows();
    expect(row?.querySelector('[data-part="score"]')).not.toHaveAttribute("data-paused");
    expect(row?.querySelector('[data-part="score"]')).toHaveTextContent("70rel.");
    expect(row).toHaveAccessibleName("File № 001, Company 1, Role 1, seen 2h, Score 70 out of 100");
  });
});

describe("a paused Offer in the detail pane", () => {
  it.each([
    [1, "Relevance paused: cost cap reached, retried on 1 October, or raise the cap and restart"],
    [2, "Relevance paused: scoring failed 3 times, retried on 1 October"],
    [3, "Relevance paused: waiting for criteria or CV, retried when they change or on 1 October"],
  ])("names the reason and the retry of row %i in the relevance fact", async (index, expected) => {
    const user = userEvent.setup();
    renderApp(parked());

    const picked = (await rows())[index];
    await user.click(picked as HTMLElement);

    const main = screen.getByRole("main");
    expect(await within(main).findByText(expected)).toBeInTheDocument();
  });
});

describe("the pause copy", () => {
  const zone = process.env["TZ"];

  beforeAll(() => {
    process.env["TZ"] = "America/Los_Angeles"; // a negative offset: a parsed Date would slip a day
  });

  afterAll(() => {
    if (zone === undefined) delete process.env["TZ"];
    else process.env["TZ"] = zone;
  });

  it("reads a calendar date without a time zone, even west of UTC", () => {
    expect(new Date(OCTOBER).getDate()).toBe(30); // the pinned zone is in effect
    expect(calendarDay(OCTOBER, TODAY)).toBe("1 October");
    expect(calendarDay("2026-12-01", TODAY)).toBe("1 December");
  });

  it("names the year of a retry in another year", () => {
    const december = new Date("2026-12-15T12:00:00Z");
    expect(pauseReason({ reason: "max_failures", retry_on: "2027-01-01" }, december)).toBe(
      "scoring failed 3 times, retried on 1 January 2027",
    );
    expect(calendarDay("2027-01-01", new Date("2027-01-01T00:00:00Z"))).toBe("1 January");
  });

  it("keeps the unpaused wording", () => {
    expect(spokenScore(null)).toBe("not scored yet");
    expect(spokenScore(undefined, null)).toBe("not scored yet");
    expect(relevance(null)).toBe("Relevance not scored yet");
    expect(relevance(42, { reason: "cost_cap", retry_on: OCTOBER })).toBe("Relevance 42 / 100");
  });
});
