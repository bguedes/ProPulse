/**
 * Story 9.3: an Offer whose clear match confirmed itself automatically reads like a confirmed one,
 * with a `confirmée automatiquement` tag in the rail; its Brief names the posting used and offers
 * `Ce n'est pas elle`, which walks the existing rejection.
 */
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import { App } from "../src/App";
import { type AutoMatch, type OfferDetail, readOffer } from "../src/api/offers";
import { AutoMatchStrip } from "../src/components/AutoMatchStrip";
import { morningApi } from "../src/offers/useMorningList";
import { briefOf, fakeApp, type FakeApp, offer, postingMatch } from "./morning-support";
import { fakeSettings, greenOnboarding, osColourScheme } from "./support";

const URL = "https://boards.greenhouse.io/acme/jobs/4012345";

function autoMatch(changes: Partial<AutoMatch> = {}): AutoMatch {
  return {
    ...postingMatch(1, { host: "boards.greenhouse.io", title: "Architecte IA", location: "Paris" }),
    url: URL,
    rejectable: true,
    ...changes,
  };
}

function autoOffer(displayNo: number, match: AutoMatch = autoMatch()): OfferDetail {
  return offer(displayNo, {
    hydration: "driven",
    description: "The posting read automatically.",
    apply_url: URL,
    auto_confirmed: true,
    auto_match: match,
  });
}

function renderApp(app: FakeApp) {
  osColourScheme(false);
  return render(
    <App onboarding={greenOnboarding()} settings={fakeSettings(null)} morning={morningApi(app.fetcher)} />,
  );
}

async function pick(app: FakeApp): Promise<HTMLElement> {
  const list = await screen.findByRole("listbox", { name: "Offers" });
  await waitFor(() => expect(within(list).queryAllByRole("option").length).toBeGreaterThan(0));
  await waitFor(() => expect(app.log).toContain("GET /api/watcher"));
  await userEvent.setup().click(within(list).getAllByRole("option")[0] as HTMLElement);
  const main = screen.getByRole("main");
  await within(main).findByRole("heading", { level: 2 });
  return main;
}

describe("the rail", () => {
  it("tags an auto-confirmed row like a confirmed one, plus a small French tag", async () => {
    const app = fakeApp([autoOffer(7), offer(8)]);
    renderApp(app);
    const list = await screen.findByRole("listbox", { name: "Offers" });
    await waitFor(() => expect(within(list).queryAllByRole("option").length).toBe(2));

    const [first, second] = within(list).getAllByRole("option") as [HTMLElement, HTMLElement];

    const tag = first.querySelector('[data-part="auto-confirmed"]');
    expect(tag).toHaveTextContent("confirmée automatiquement");
    expect(tag).toHaveAttribute("lang", "fr");
    expect(tag?.closest('[data-part="meta"]')).not.toBeNull();
    expect(first.querySelector('[data-part="to-confirm"]')).toBeNull();
    expect(first.getAttribute("aria-label")).toMatch(/, confirmée automatiquement$/);
    expect(second.querySelector('[data-part="auto-confirmed"]')).toBeNull();
  });
});

describe("the Brief", () => {
  it("names the posting used, links it, and offers Ce n'est pas elle", async () => {
    const app = fakeApp([autoOffer(7)]);
    renderApp(app);

    const main = await pick(app);

    const strip = main.querySelector('[data-part="auto-match"]') as HTMLElement;
    expect(strip).not.toBeNull();
    expect(strip.closest('[data-part="brief-header"]')).not.toBeNull();
    expect(within(strip).getByText(
      "Annonce lue sur boards.greenhouse.io : Architecte IA · Paris — confirmée automatiquement",
    )).toBeInTheDocument();
    const link = within(strip).getByRole("link", { name: URL });
    expect(link).toHaveAttribute("href", URL);
    expect(link).toHaveAttribute("target", "_blank");
    const reject = within(strip).getByRole("button", { name: "Ce n'est pas elle" });
    expect(reject.tagName).toBe("BUTTON");
    expect(reject).toBeEnabled();
  });

  it("is reached by keyboard: the link, its copy, then Ce n'est pas elle", async () => {
    const app = fakeApp([autoOffer(7)]);
    const user = userEvent.setup();
    renderApp(app);
    const main = await pick(app);
    const strip = main.querySelector('[data-part="auto-match"]') as HTMLElement;

    within(strip).getByRole("link", { name: URL }).focus();
    await user.tab();
    await user.tab();

    expect(within(strip).getByRole("button", { name: "Ce n'est pas elle" })).toHaveFocus();
  });

  it("sets it aside through the existing rejection, then proposes the next posting", async () => {
    const app = fakeApp([autoOffer(7)]);
    app.nextMatches.set(7, [postingMatch(2, { location: "Lyon" })]);
    const user = userEvent.setup();
    renderApp(app);
    const main = await pick(app);
    const before = app.log.length;

    await user.click(within(main).getByRole("button", { name: "Ce n'est pas elle" }));

    await waitFor(() =>
      expect(main.querySelector('[data-part="posting-match-line"]')).toHaveTextContent(
        "Found on careers.thalesgroup.com: Architecte IA 2 · Lyon",
      ),
    );
    expect(app.log[before]).toBe("POST /api/offers/7/posting-match/reject");
    expect(app.bodies.at(-1)).toEqual({ read_id: autoMatch().read_id, kind: "auto_confirmed" });
    expect(main.querySelector('[data-part="auto-match"]')).toBeNull();
    const rail = screen.getByRole("listbox", { name: "Offers" });
    await waitFor(() => expect(within(rail).queryByText("confirmée automatiquement")).toBeNull());
  });

  it("asks before setting aside a posting whose package was generated", async () => {
    const row = autoOffer(7);
    const app = fakeApp([row]);
    app.briefs.set(7, briefOf(row, { application: { status: "identified", submitted: null, package_version: 1 } }));
    const user = userEvent.setup();
    renderApp(app);
    const main = await pick(app);
    await waitFor(() => expect(app.log).toContain("GET /api/offers/7/brief"));
    const before = app.log.length;

    await user.click(within(main).getByRole("button", { name: "Ce n'est pas elle" }));

    const ask = await within(main).findByRole("group", { name: "Ce n'est pas elle" });
    expect(ask).toHaveTextContent("Le dossier préparé pour cette annonce sera écarté. Continuer ?");
    expect(app.log.slice(before).some((line) => line.startsWith("POST"))).toBe(false);
    await user.click(within(ask).getByRole("button", { name: "Annuler" }));
    expect(within(main).queryByRole("group", { name: "Ce n'est pas elle" })).toBeNull();

    await user.click(within(main).getByRole("button", { name: "Ce n'est pas elle" }));
    await user.click(within(main).getByRole("button", { name: "Continuer" }));

    await waitFor(() => expect(app.log).toContain("POST /api/offers/7/posting-match/reject"));
    expect(app.bodies.at(-1)).toEqual({ read_id: autoMatch().read_id, kind: "auto_confirmed" });
  });

  it("shows a refused rejection in the strip, in French", async () => {
    const app = fakeApp([autoOffer(7)]);
    app.matchRefusal = {
      status: 409,
      code: "application_submitted",
      message: "Offer #7's application is already marked submitted: its posting is kept",
    };
    const user = userEvent.setup();
    renderApp(app);
    const main = await pick(app);

    await user.click(within(main).getByRole("button", { name: "Ce n'est pas elle" }));

    await waitFor(() =>
      expect(within(main).getByText(/^Annonce non écartée : .*its posting is kept\.$/)).toBeInTheDocument(),
    );
  });

  it("keeps the posting of a submitted Application, without the button", async () => {
    const app = fakeApp([autoOffer(7, autoMatch({ rejectable: false }))]);
    renderApp(app);

    const main = await pick(app);

    const strip = main.querySelector('[data-part="auto-match"]') as HTMLElement;
    expect(within(strip).queryByRole("button", { name: "Ce n'est pas elle" })).toBeNull();
    expect(strip).toHaveTextContent("Candidature marquée envoyée : l'annonce est conservée.");
  });

  it("is absent from an Offer the user confirmed", async () => {
    const app = fakeApp([offer(7, { hydration: "driven" })]);
    renderApp(app);

    const main = await pick(app);

    expect(main.querySelector('[data-part="auto-match"]')).toBeNull();
  });
});

describe("the strip", () => {
  it("drops the location segment when it is unknown and disables the button while busy", () => {
    render(
      <AutoMatchStrip match={autoMatch({ location: null })} busy error={null} onReject={() => undefined} />,
    );

    expect(screen.getByText(/^Annonce lue sur boards\.greenhouse\.io : Architecte IA — confirmée automatiquement$/))
      .toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Ce n'est pas elle" })).toBeDisabled();
  });
});

describe("the client", () => {
  it("refuses an auto-confirmed posting on an Offer that is not driven, or not flagged", async () => {
    const fetched = fakeApp([offer(7, { hydration: "snippet_only", auto_match: autoMatch() })]);
    await expect(readOffer(7, fetched.fetcher)).rejects.toThrow();
    const unflagged = fakeApp([offer(8, { hydration: "driven", auto_match: autoMatch() })]);
    await expect(readOffer(8, unflagged.fetcher)).rejects.toThrow();
    const unlinked = fakeApp([autoOffer(9, autoMatch({ url: "" }))]);
    await expect(readOffer(9, unlinked.fetcher)).rejects.toThrow();
    const good = fakeApp([autoOffer(10)]);
    expect((await readOffer(10, good.fetcher)).auto_match?.url).toBe(URL);
  });
});
