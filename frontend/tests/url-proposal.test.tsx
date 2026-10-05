/**
 * Story 8.6b: a pasted apply URL proposes its employer. Where the paste refusal used to be, a URL
 * on an undeclared host proposes `{host} n'est pas déclaré. Déclarer {employer} (…) et lire cette
 * offre ?` with `Déclarer et lire` and `Annuler`; LinkedIn and job boards are refused by name,
 * and nothing is proposed. The API client checks every answer.
 */
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import { App } from "../src/App";
import {
  acceptUrlProposal,
  type AppEntry,
  readUrlProposal,
  type RegistryProposals,
  type UrlProposal,
} from "../src/api/employers";
import type { Fetcher } from "../src/api/http";
import {
  alreadyDeclared,
  CANCEL_URL_PROPOSAL,
  DECLARE_AND_READ_URL,
  declaredInApp,
  declaredUrlNotRead,
  declaredWithoutSitemap,
  DISMISS_NOTICE,
  proposalTail,
  urlNotProposable,
  urlProposalLine,
} from "../src/copy/registry";
import { morningApi } from "../src/offers/useMorningList";
import { fakeApp, type FakeApp, offer } from "./morning-support";
import { fakeSettings, greenOnboarding, osColourScheme } from "./support";

const ACCENTURE = offer(7, { company: "Accenture", title: "AI Architect", description: null });
const HOST = "accenture.wd103.myworkdayjobs.com";
const URL = `https://${HOST}/en-US/AccentureCareers/job/Paris/AI-Architect_R1`;
const PROPOSAL: UrlProposal = {
  url: URL,
  employer: "Accenture",
  kind: "workday",
  host: HOST,
  tenant: "accenture",
  site: "AccentureCareers",
  board: null,
  reads_now: true,
  reverses: null,
};
const ENTRY: AppEntry = {
  id: "01920000-0000-7000-8000-00000000e086",
  employer: "Accenture",
  kind: "workday",
  board: null,
  host: HOST,
  provenance: "url",
  accepted_at: "2026-10-05T09:00:00.000Z",
  offer_ids: [ACCENTURE.id],
};
const LINE =
  "accenture.wd103.myworkdayjobs.com n'est pas déclaré. Déclarer Accenture (Workday, site AccentureCareers) et lire cette offre ?";
const EMPTY: RegistryProposals = { proposals: [], accepted: [], shadowed: [] };

function ok(data: unknown): Response {
  return new Response(JSON.stringify({ ok: true, data, error: null, meta: {} }), {
    status: 200,
    headers: { "Content-Type": "application/json" },
  });
}

function refused(status: number, code: string, message: string): Response {
  return new Response(JSON.stringify({ ok: false, data: null, error: { code, message }, meta: {} }), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

interface Server {
  state: RegistryProposals;
  /** Whether the acceptance reads the posting. */
  confirms: boolean;
  /** Whether the host's robots.txt lists no sitemap. */
  degraded: boolean;
  /** When set, the proposal's read refuses with it. */
  previewRefusal: { status: number; code: string; message: string } | null;
  /** When set, the acceptance refuses with it. */
  acceptRefusal: { status: number; code: string; message: string } | null;
  /** The decision declaring reverses, as the preview answers it. */
  reverses: "excluded" | "revoked" | null;
}

function withUrlRoutes(app: FakeApp, server: Server): void {
  const inner = app.fetcher;
  app.fetcher = async (input, init) => {
    const method = init?.method ?? "GET";
    if (!input.startsWith("/api/employers/")) return inner(input, init);
    app.log.push(`${method} ${input}`);
    if (typeof init?.body === "string") app.bodies.push(JSON.parse(init.body));
    if (input === "/api/employers/url-proposal/preview") {
      const refusal = server.previewRefusal;
      return refusal === null
        ? ok({ ...PROPOSAL, reverses: server.reverses })
        : refused(refusal.status, refusal.code, refusal.message);
    }
    if (input === "/api/employers/url-proposal/accept") {
      const refusal = server.acceptRefusal;
      if (refusal !== null) return refused(refusal.status, refusal.code, refusal.message);
      server.state = { ...server.state, accepted: [ENTRY] };
      if (server.confirms) {
        app.hydrateRefusal = null;
        app.offers = app.offers.map((row) =>
          row.display_no === 7 ? { ...row, hydration: "driven", description: "Read from Workday." } : row,
        );
      }
      return ok({
        entry_id: ENTRY.id,
        queued: 1,
        confirmed: server.confirms,
        sitemaps: server.degraded ? 0 : 1,
        sitemaps_unknown: false,
        degraded: server.degraded,
        cause: server.degraded ? "no_sitemap_in_robots" : null,
        reverses: server.reverses,
        state: server.state,
      });
    }
    return ok(server.state);
  };
}

function setup({ urlRoutes = true } = {}): { app: FakeApp; server: Server } {
  const app = fakeApp([ACCENTURE]);
  app.hydrateRefusal = {
    status: 422,
    code: "apply_url_undeclared",
    message: `${HOST} is not declared: declare it to read this posting, or paste its text.`,
  };
  const server: Server = {
    state: EMPTY,
    confirms: true,
    degraded: false,
    previewRefusal: null,
    acceptRefusal: null,
    reverses: null,
  };
  withUrlRoutes(app, server);
  osColourScheme(false);
  const morning = morningApi(app.fetcher);
  if (!urlRoutes && morning.registry !== undefined) {
    const { previewUrl: _preview, acceptUrl: _accept, ...rest } = morning.registry;
    morning.registry = rest;
  }
  render(<App onboarding={greenOnboarding()} settings={fakeSettings(null)} morning={morning} />);
  return { app, server };
}

async function pasteUrl(app: FakeApp, url: string = URL): Promise<HTMLElement> {
  const user = userEvent.setup();
  await waitFor(() => expect(app.log).toContain("GET /api/employers/proposals"));
  const list = await screen.findByRole("listbox", { name: "Offers" });
  await waitFor(() => expect(within(list).queryAllByRole("option").length).toBeGreaterThan(0));
  await user.click(within(list).getAllByRole("option")[0] as HTMLElement);
  const main = screen.getByRole("main");
  const form = await within(main).findByRole("region", { name: "Full text" });
  await user.type(within(form).getByRole("textbox", { name: /Apply URL/ }), url);
  await user.click(within(form).getByRole("button", { name: "Store the text" }));
  return form;
}

describe("a pasted URL on an undeclared host", () => {
  it("proposes its employer where the refusal used to be, sending nothing to that host", async () => {
    const { app } = setup();
    const form = await pasteUrl(app);

    const line = await within(form).findByText(LINE);
    expect(line.closest('[lang="fr"]')).not.toBeNull();
    expect(within(form).queryByRole("alert")).toBeNull(); // no bare refusal
    expect(app.log).toContain("POST /api/employers/url-proposal/preview");
    expect(app.bodies).toContainEqual({ offer: 7, url: URL });
    expect(app.log.some((entry) => entry.includes(HOST) && !entry.includes("url-proposal"))).toBe(false);
    expect(within(form).getByRole("textbox", { name: /Apply URL/ })).toHaveValue(URL);
  });

  it("declares and reads in one click, keyboard-reachable: its Brief replaces the paste form", async () => {
    const { app } = setup();
    const form = await pasteUrl(app);
    const declare = await within(form).findByRole("button", { name: DECLARE_AND_READ_URL });
    declare.focus();
    expect(declare).toHaveFocus();

    await userEvent.setup().keyboard("{Enter}");

    await waitFor(() => expect(app.log).toContain("POST /api/employers/url-proposal/accept"));
    expect(app.bodies.at(-1)).toEqual({ offer: 7, url: URL });
    await waitFor(() => expect(app.log).toContain("GET /api/offers/7/brief"));
    const main = screen.getByRole("main");
    await waitFor(() => expect(within(main).queryByRole("region", { name: "Full text" })).toBeNull());
  });

  it("cancels without declaring anything, and the paste form stays", async () => {
    const { app } = setup();
    const form = await pasteUrl(app);

    await userEvent.setup().click(await within(form).findByRole("button", { name: CANCEL_URL_PROPOSAL }));

    expect(within(form).queryByText(LINE)).toBeNull();
    expect(app.log).not.toContain("POST /api/employers/url-proposal/accept");
    expect(within(form).getByRole("textbox", { name: /Full posting/ })).toBeInTheDocument();
  });

  it("says so when the posting could not be read, and keeps the paste form", async () => {
    const { app, server } = setup();
    server.confirms = false;
    const form = await pasteUrl(app);

    await userEvent.setup().click(await within(form).findByRole("button", { name: DECLARE_AND_READ_URL }));

    expect(await screen.findByText(declaredUrlNotRead("Accenture"))).toBeInTheDocument();
    const main = screen.getByRole("main");
    expect(within(main).getByRole("textbox", { name: /Full posting/ })).toBeInTheDocument();
    await waitFor(() =>
      expect(screen.getAllByText(declaredInApp("Accenture", "workday", HOST)).length).toBeGreaterThan(0),
    );
  });

  it("refuses LinkedIn by name and proposes nothing", async () => {
    const { app, server } = setup();
    server.previewRefusal = {
      status: 422,
      code: "url_not_proposable",
      message: "linkedin.com is a job board ProPulse never reads: nothing to declare",
    };
    const form = await pasteUrl(app, "https://www.linkedin.com/jobs/view/1");

    const banner = await within(form).findByRole("alert");
    expect(banner).toHaveTextContent(
      urlNotProposable("linkedin.com is a job board ProPulse never reads: nothing to declare"),
    );
    expect(within(form).queryByRole("button", { name: DECLARE_AND_READ_URL })).toBeNull();
  });
});

describe("what a declaration says, and when it cannot be proposed", () => {
  it("keeps the no-sitemap notice in the pane after the Brief takes over, until dismissed", async () => {
    const { app, server } = setup();
    server.degraded = true;
    const form = await pasteUrl(app);

    await userEvent.setup().click(await within(form).findByRole("button", { name: DECLARE_AND_READ_URL }));

    await waitFor(() => expect(app.log).toContain("GET /api/offers/7/brief"));
    const main = screen.getByRole("main");
    await waitFor(() => expect(within(main).queryByRole("region", { name: "Full text" })).toBeNull());
    const notice = await within(main).findByText(declaredWithoutSitemap("Accenture"));
    expect(notice.closest('[role="status"]')).not.toBeNull();
    await userEvent.setup().click(within(main).getByRole("button", { name: DISMISS_NOTICE }));
    expect(within(main).queryByText(declaredWithoutSitemap("Accenture"))).toBeNull();
  });

  it("says which decision declaring reverses", async () => {
    const { app, server } = setup();
    server.reverses = "excluded";
    const form = await pasteUrl(app);

    expect(
      await within(form).findByText("Déclarer annule « Ne plus chercher cette entreprise »."),
    ).toBeInTheDocument();
  });

  it("counts a retry answered already declared as declared, and reads the state again", async () => {
    const { app, server } = setup();
    server.acceptRefusal = {
      status: 409,
      code: "employer_already_declared",
      message: "Accenture is already declared: nothing was added",
    };
    const form = await pasteUrl(app);
    const reads = app.log.filter((entry) => entry === "GET /api/employers/proposals").length;

    await userEvent.setup().click(await within(form).findByRole("button", { name: DECLARE_AND_READ_URL }));

    expect(await screen.findByText(alreadyDeclared("Accenture"))).toBeInTheDocument();
    await waitFor(() =>
      expect(app.log.filter((entry) => entry === "GET /api/employers/proposals").length).toBeGreaterThan(reads),
    );
  });

  it("reads the state again after a failed declaration and states the failure", async () => {
    const { app, server } = setup();
    server.acceptRefusal = { status: 500, code: "store_unavailable", message: "the store failed" };
    const form = await pasteUrl(app);
    const reads = app.log.filter((entry) => entry === "GET /api/employers/proposals").length;

    await userEvent.setup().click(await within(form).findByRole("button", { name: DECLARE_AND_READ_URL }));

    expect(await within(form).findByRole("alert")).toHaveTextContent("the store failed");
    await waitFor(() =>
      expect(app.log.filter((entry) => entry === "GET /api/employers/proposals").length).toBeGreaterThan(reads),
    );
  });

  it("shows the server's reason when the URL proposal routes are absent, never swallowing it", async () => {
    const { app } = setup({ urlRoutes: false });
    const form = await pasteUrl(app);

    const banner = await within(form).findByRole("alert");
    expect(banner).toHaveTextContent(`${HOST} is not declared`);
    expect(app.log.some((entry) => entry.includes("url-proposal"))).toBe(false);
  });
});

describe("the copy", () => {
  it("is the French of proposal §3.5", () => {
    expect(urlProposalLine(PROPOSAL)).toBe(LINE);
    expect(urlProposalLine({ ...PROPOSAL, kind: "generic", site: null, host: "jobs.example.com" })).toBe(
      "jobs.example.com n'est pas déclaré. Déclarer Accenture (site carrières) et lire cette offre ?",
    );
    expect(declaredInApp("Accenture", "workday", HOST)).toBe(
      `Accenture est déclarée dans l'app (Workday, ${HOST}).`,
    );
    expect(declaredInApp("Mistral AI", "lever")).toBe("Mistral AI est déclarée dans l'app (tableau Lever).");
    expect(proposalTail({ match: { title: "SA", location: null }, provenance: "url" })).toBe(
      ") liste « SA », le lien que vous avez collé.",
    );
  });
});

describe("the URL proposal API client", () => {
  function answering(data: unknown): Fetcher {
    return async () => ok(data);
  }

  it("reads the proposal and the acceptance, checking each answer", async () => {
    expect(await readUrlProposal(7, ` ${URL} `, answering(PROPOSAL))).toEqual(PROPOSAL);
    const accepted = {
      entry_id: ENTRY.id,
      queued: 1,
      confirmed: true,
      sitemaps: 2,
      sitemaps_unknown: false,
      degraded: false,
      cause: null,
      reverses: null,
      state: EMPTY,
    };
    expect(await acceptUrlProposal(7, URL, answering(accepted))).toEqual(accepted);
    const stateless = { ...accepted, sitemaps: null, state: null };
    expect((await acceptUrlProposal(7, URL, answering(stateless))).state).toBeNull();
  });

  it("treats an answer of another shape as unreadable", async () => {
    await expect(readUrlProposal(7, URL, answering({ ...PROPOSAL, kind: "indeed" }))).rejects.toThrow();
    await expect(readUrlProposal(7, URL, answering({ ...PROPOSAL, reads_now: "yes" }))).rejects.toThrow();
    await expect(readUrlProposal(7, URL, answering({ ...PROPOSAL, reverses: "deleted" }))).rejects.toThrow();
    await expect(acceptUrlProposal(7, URL, answering({ entry_id: ENTRY.id }))).rejects.toThrow();
  });
});
