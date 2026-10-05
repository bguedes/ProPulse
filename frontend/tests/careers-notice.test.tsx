/**
 * Story 8.5: when a careers site changes, the morning list says so. The Watcher state's
 * `careers_degraded` becomes one inline notice, in text, until a later read clears it.
 */
import { act, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { App } from "../src/App";
import type { Fetcher } from "../src/api/http";
import { type CareersDegraded, readWatcher } from "../src/api/watcher";
import { CAREERS_NOTICE_LABEL, careersChanged } from "../src/copy/offers";
import { LIST_REFRESH_MS, morningApi } from "../src/offers/useMorningList";
import { fakeApp, type FakeApp, offer } from "./morning-support";
import { fakeSettings, greenOnboarding, osColourScheme } from "./support";

const THALES: CareersDegraded = {
  employer: "Thales",
  source: "sitemap",
  cause: "no_posting_urls",
  since: "2026-10-03T06:00:00Z",
};
const ACCENTURE: CareersDegraded = {
  employer: "Accenture",
  source: "cxs",
  cause: "no_parsed_postings",
  since: "2026-10-03T06:01:00Z",
};
const THALES_LINE =
  "Careers site changed: Thales, sitemap (no posting links found) since 3 October 2026. Its offers need a paste until the reader is fixed.";
const ACCENTURE_LINE =
  "Careers site changed: Accenture, Workday search (postings listed, none readable) since 3 October 2026. Offers still resolve through the sitemap, with fewer postings.";

afterEach(() => {
  vi.useRealTimers();
});

function renderApp(app: FakeApp) {
  osColourScheme(false);
  return render(
    <App onboarding={greenOnboarding()} settings={fakeSettings(null)} morning={morningApi(app.fetcher)} />,
  );
}

function answer(data: unknown): Fetcher {
  return () =>
    Promise.resolve(
      new Response(JSON.stringify({ ok: true, error: null, meta: {}, data }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      }),
    );
}

describe("the careers notice", () => {
  it("names each degraded employer, source and cause in plain words, as a status, not an alert", async () => {
    const app = fakeApp([offer(41)]);
    app.careersDegraded = [ACCENTURE, THALES];
    renderApp(app);

    const notice = await screen.findByRole("status", { name: CAREERS_NOTICE_LABEL });
    const lines = [...notice.querySelectorAll("li")].map((li) => li.textContent);
    expect(lines).toEqual([careersChanged(ACCENTURE), careersChanged(THALES)]);
    expect(notice.textContent).not.toMatch(/no_posting_urls|no_parsed_postings|cxs/);
    expect(notice.querySelectorAll("li")).toHaveLength(2);
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("shows nothing when no careers site is degraded", async () => {
    renderApp(fakeApp([offer(41)]));

    await screen.findByRole("listbox", { name: "Offers" });
    await waitFor(() => expect(screen.queryByRole("status", { name: CAREERS_NOTICE_LABEL })).toBeNull());
  });

  it("goes once a later read of the Watcher state finds the site well again", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const app = fakeApp([offer(41)]);
    app.careersDegraded = [THALES];
    renderApp(app);
    await screen.findByRole("status", { name: CAREERS_NOTICE_LABEL });

    app.careersDegraded = [];
    await act(async () => {
      await vi.advanceTimersByTimeAsync(LIST_REFRESH_MS + 1);
    });

    await waitFor(() => expect(screen.queryByRole("status", { name: CAREERS_NOTICE_LABEL })).toBeNull());
  });
});

describe("reading careers_degraded", () => {
  const state = { source_state: "ok", last_run: null };

  it("reads an absent list as none", async () => {
    await expect(readWatcher(answer(state))).resolves.toMatchObject({ careers_degraded: [] });
  });

  it("reads a valid list", async () => {
    await expect(readWatcher(answer({ ...state, careers_degraded: [THALES] }))).resolves.toMatchObject({
      careers_degraded: [THALES],
    });
  });

  it.each([
    ["not a list", { careers_degraded: "Thales" }],
    ["an unknown source", { careers_degraded: [{ ...THALES, source: "page" }] }],
    ["an entry without its cause", { careers_degraded: [{ ...THALES, cause: null }] }],
  ])("refuses %s", async (_, change) => {
    await expect(readWatcher(answer({ ...state, ...change }))).rejects.toMatchObject({ code: "unreadable" });
  });
});

describe("the careers notice copy", () => {
  const today = new Date("2026-10-04T00:00:00Z");

  it("reads each index source and the Workday search in their own words, since the day it began", () => {
    expect(careersChanged(THALES, new Date("2027-01-02T00:00:00Z"))).toBe(THALES_LINE);
    expect(careersChanged(ACCENTURE, new Date("2027-01-02T00:00:00Z"))).toBe(ACCENTURE_LINE);
  });

  it("reads an unknown cause in plain words too", () => {
    expect(careersChanged({ ...THALES, cause: "brand_new" }, today)).toBe(
      "Careers site changed: Thales, sitemap (an unexpected answer) since 3 October. Its offers need a paste until the reader is fixed.",
    );
  });

  it("names every source in plain words", () => {
    expect(careersChanged({ ...THALES, source: "board", cause: "wrong_shape" }, today)).toContain(
      "Thales, job board API (answer in an unexpected shape)",
    );
    expect(careersChanged({ ...THALES, source: "detail", cause: "posting_unparseable" }, today)).toContain(
      "Thales, posting pages (posting pages no longer readable)",
    );
    expect(careersChanged(ACCENTURE, today)).toContain("Offers still resolve through the sitemap");
  });

  it("names the causes of an employer declared from a pasted URL (story 8.6b)", () => {
    expect(careersChanged({ ...THALES, cause: "no_sitemap_in_robots" }, today)).toContain(
      "Thales, sitemap (no sitemap listed in its robots.txt)",
    );
    expect(careersChanged({ ...THALES, cause: "robots_unavailable" }, today)).toContain(
      "Thales, sitemap (its robots.txt could not be read)",
    );
    expect(careersChanged({ ...THALES, cause: "robots_crawl_delay_too_long" }, today)).toContain(
      "Thales, sitemap (its robots.txt asks for too long a crawl delay)",
    );
  });
});
