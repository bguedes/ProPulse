/**
 * Story 8.4b: a `fetched` Offer's found posting, confirmed in one click or set aside; the rail's
 * `to confirm` pill; generation waits with its reason stated; the paste form is never removed.
 */
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import { App } from "../src/App";
import { confirmMatch, readOffer, rejectMatch } from "../src/api/offers";
import { morningApi } from "../src/offers/useMorningList";
import {
  deferred,
  fakeApp,
  type FakeApp,
  fetchedOffer,
  offer,
  postingMatch,
} from "./morning-support";
import { fakeSettings, greenOnboarding, osColourScheme } from "./support";

function renderApp(app: FakeApp) {
  osColourScheme(false);
  return render(
    <App onboarding={greenOnboarding()} settings={fakeSettings(null)} morning={morningApi(app.fetcher)} />,
  );
}

async function pick(app: FakeApp, index = 0): Promise<HTMLElement> {
  const list = await screen.findByRole("listbox", { name: "Offers" });
  await waitFor(() => expect(within(list).queryAllByRole("option").length).toBeGreaterThan(0));
  await waitFor(() => expect(app.log).toContain("GET /api/watcher"));
  await userEvent.setup().click(within(list).getAllByRole("option")[index] as HTMLElement);
  const main = screen.getByRole("main");
  await within(main).findByRole("heading", { level: 2 });
  return main;
}

function found(): FakeApp {
  return fakeApp([fetchedOffer(7)]);
}

describe("the confirmation strip", () => {
  it("opens the header with where the posting was found, after a single GET", async () => {
    const app = found();
    renderApp(app);
    const list = await screen.findByRole("listbox", { name: "Offers" });
    await waitFor(() => expect(within(list).queryAllByRole("option").length).toBe(1));
    await waitFor(() => expect(app.log).toContain("GET /api/watcher"));
    const before = app.log.length;

    await userEvent.setup().click(within(list).getByRole("option"));

    const main = screen.getByRole("main");
    await within(main).findByRole("heading", { level: 2 });
    expect(app.log.slice(before)).toEqual(["GET /api/offers/7"]); // no Brief, no fetch
    const header = main.querySelector("header") as HTMLElement;
    const strip = header.firstElementChild as HTMLElement;
    expect(strip).toHaveAttribute("data-part", "posting-match");
    expect(strip).toHaveTextContent("Found on careers.thalesgroup.com: Architecte IA 1 · Paris");
    const confirm = within(strip).getByRole("button", { name: "That's the one" });
    const reject = within(strip).getByRole("button", { name: "Not this one" });
    expect(confirm.tagName).toBe("BUTTON");
    expect(reject.tagName).toBe("BUTTON");
    expect(within(header).getByText("posting found, to confirm")).toBeInTheDocument();
  });

  it("drops the location segment when it is unknown", async () => {
    const app = fakeApp([fetchedOffer(7, postingMatch(1, { location: null }))]);
    renderApp(app);

    const main = await pick(app);

    const line = main.querySelector('[data-part="posting-match-line"]');
    expect(line).toHaveTextContent(/^Found on careers\.thalesgroup\.com: Architecte IA 1$/);
  });

  it("is reached by keyboard in order: confirm, set aside, then the dream file", async () => {
    const app = found();
    const user = userEvent.setup();
    renderApp(app);
    const main = await pick(app);
    const confirm = within(main).getByRole("button", { name: "That's the one" });

    confirm.focus();
    await user.tab();
    expect(within(main).getByRole("button", { name: "Not this one" })).toHaveFocus();
    await user.tab();
    expect(within(main).getByRole("button", { name: "Dream file" })).toHaveFocus();
  });

  it("keeps generation disabled with its reason, and the paste form visible", async () => {
    const app = found();
    renderApp(app);

    const main = await pick(app);

    const generate = within(main).getByRole("button", { name: "Generate package" });
    expect(generate).toBeDisabled();
    expect(generate).toHaveAccessibleDescription(
      "Confirm the posting found on careers.thalesgroup.com to generate.",
    );
    expect(within(main).getByText("Confirm the posting found on careers.thalesgroup.com to generate.")).toBeVisible();
    const form = within(main).getByRole("region", { name: "Full text" });
    expect(form).toHaveTextContent("Offer #7 has only a snippet: paste its full text below");
  });

  it("is absent from a snippet-only Offer with nothing found", async () => {
    const app = fakeApp([offer(8, { description: null })]);
    renderApp(app);

    const main = await pick(app);

    expect(main.querySelector('[data-part="posting-match"]')).toBeNull();
    expect(within(main).queryByRole("button", { name: "Generate package" })).toBeNull();
  });
});

describe("confirming", () => {
  it("posts the read shown, reads the Offer again, and its Brief replaces the strip", async () => {
    const app = found();
    const user = userEvent.setup();
    renderApp(app);
    const main = await pick(app);
    const before = app.log.length;

    await user.click(within(main).getByRole("button", { name: "That's the one" }));

    await waitFor(() => expect(within(main).getByText("Application Brief · File № 007")).toBeInTheDocument());
    expect(app.log[before]).toBe("POST /api/offers/7/posting-match/confirm");
    expect(app.bodies.at(-1)).toEqual({ read_id: postingMatch().read_id });
    expect(app.log.slice(before)).toContain("GET /api/offers/7");
    expect(main.querySelector('[data-part="posting-match"]')).toBeNull();
    expect(screen.getByText("Posting confirmed, queued for scoring.")).toHaveAttribute("role", "status");
    await waitFor(() => expect(within(main).getByRole("heading", { level: 2 })).toHaveFocus());
    const rail = screen.getByRole("listbox", { name: "Offers" });
    await waitFor(() => expect(within(rail).queryByText("to confirm")).toBeNull());
    expect(app.log.filter((line) => line.startsWith("POST")).length).toBe(1);
  });

  it("sends one confirmation while one is in flight", async () => {
    const app = found();
    const gate = deferred<void>();
    app.matchGate = gate;
    const user = userEvent.setup();
    renderApp(app);
    const main = await pick(app);
    const confirm = within(main).getByRole("button", { name: "That's the one" });
    const reject = within(main).getByRole("button", { name: "Not this one" });

    await user.click(confirm);
    await waitFor(() => expect(confirm).toHaveAttribute("aria-busy", "true"));
    expect(confirm).toBeDisabled();
    expect(reject).toBeDisabled();
    await user.click(confirm);
    await user.click(reject);
    gate.resolve();

    await waitFor(() => expect(within(main).getByText("Application Brief · File № 007")).toBeInTheDocument());
    expect(app.log.filter((line) => line.startsWith("POST")).length).toBe(1);
  });

  it("shows a refusal in the strip and reads the Offer again", async () => {
    const app = found();
    app.matchRefusal = {
      status: 409,
      code: "posting_match_changed",
      message: "the posting found for Offer #7 has changed since it was shown: read the Offer again",
    };
    const user = userEvent.setup();
    renderApp(app);
    const main = await pick(app);
    const before = app.log.length;

    await user.click(within(main).getByRole("button", { name: "That's the one" }));

    const alert = await within(main).findByRole("alert");
    expect(alert).toHaveTextContent("Posting not confirmed: the posting found for Offer #7 has changed");
    await waitFor(() => expect(app.log.slice(before)).toContain("GET /api/offers/7"));
  });
});

describe("setting aside", () => {
  it("disables both buttons while the rejection, which may read the next posting, is in flight", async () => {
    const app = found();
    const gate = deferred<void>();
    app.matchGate = gate;
    app.nextMatches.set(7, [postingMatch(2)]);
    const user = userEvent.setup();
    renderApp(app);
    const main = await pick(app);
    const confirm = within(main).getByRole("button", { name: "That's the one" });
    const reject = within(main).getByRole("button", { name: "Not this one" });

    await user.click(reject);

    await waitFor(() => expect(reject).toBeDisabled());
    expect(confirm).toBeDisabled();
    await user.click(reject);
    gate.resolve();
    await waitFor(() =>
      expect(within(main).getByRole("button", { name: "Not this one" })).toBeEnabled(),
    );
    expect(main.querySelector('[data-part="posting-match-line"]')).toHaveTextContent("Architecte IA 2");
    expect(app.log.filter((line) => line.startsWith("POST")).length).toBe(1);
  });

  it("shows the next posting found, then the paste form alone once none is left", async () => {
    const app = found();
    app.nextMatches.set(7, [postingMatch(2, { location: "Lyon" })]);
    const user = userEvent.setup();
    renderApp(app);
    const main = await pick(app);

    await user.click(within(main).getByRole("button", { name: "Not this one" }));

    await waitFor(() =>
      expect(main.querySelector('[data-part="posting-match-line"]')).toHaveTextContent(
        "Found on careers.thalesgroup.com: Architecte IA 2 · Lyon",
      ),
    );
    expect(app.bodies.at(-1)).toEqual({ read_id: postingMatch(1).read_id });

    await user.click(within(main).getByRole("button", { name: "Not this one" }));

    await waitFor(() => expect(main.querySelector('[data-part="posting-match"]')).toBeNull());
    expect(app.bodies.at(-1)).toEqual({ read_id: postingMatch(2).read_id });
    const form = within(main).getByRole("region", { name: "Full text" });
    expect(form).toHaveTextContent(
      "No other posting matched on careers.thalesgroup.com. Paste the posting text and apply URL.",
    );
    expect(within(main).queryByRole("button", { name: "Generate package" })).toBeNull();
    await waitFor(() => expect(within(main).getByRole("heading", { level: 2 })).toHaveFocus());
    const rail = screen.getByRole("listbox", { name: "Offers" });
    await waitFor(() => expect(within(rail).queryByText("to confirm")).toBeNull());
  });
});

describe("the rail", () => {
  it("tags a fetched row with a mono `to confirm` pill, named in its accessible name", async () => {
    const app = fakeApp([fetchedOffer(7), offer(8, { description: null })]);
    renderApp(app);
    const list = await screen.findByRole("listbox", { name: "Offers" });
    await waitFor(() => expect(within(list).queryAllByRole("option").length).toBe(2));

    const [first, second] = within(list).getAllByRole("option") as [HTMLElement, HTMLElement];

    const pill = first.querySelector('[data-part="to-confirm"]');
    expect(pill).toHaveTextContent("to confirm");
    expect(pill).toHaveClass("font-mono");
    expect(pill?.closest('[data-part="meta"]')).not.toBeNull();
    expect(first.getAttribute("aria-label")).toMatch(/, to confirm$/);
    expect(second.querySelector('[data-part="to-confirm"]')).toBeNull();
    expect(second.getAttribute("aria-label")).not.toContain("to confirm");
  });
});

describe("the client", () => {
  it("refuses a detail whose found posting and hydration disagree", async () => {
    const app = fakeApp([offer(7, { hydration: "fetched", posting_match: null })]);
    await expect(readOffer(7, app.fetcher)).rejects.toThrow();
    const stray = fakeApp([offer(8, { hydration: "snippet_only", posting_match: postingMatch() })]);
    await expect(readOffer(8, stray.fetcher)).rejects.toThrow();
  });

  it("confirms and sets aside through the two routes", async () => {
    const app = fakeApp([fetchedOffer(7)]);
    app.nextMatches.set(7, []);

    const rejected = await rejectMatch(7, postingMatch().read_id, app.fetcher);
    expect(rejected.posting_match).toBeNull();
    expect(rejected.hydration).toBe("snippet_only");

    const again = fakeApp([fetchedOffer(9)]);
    const confirmed = await confirmMatch(9, postingMatch().read_id, again.fetcher);
    expect(confirmed.hydration).toBe("driven");
    expect(again.log).toEqual(["POST /api/offers/9/posting-match/confirm"]);
  });
});
