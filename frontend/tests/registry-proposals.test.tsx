/**
 * Story 8.6a: a digest company's public board, proposed. The morning list's notice declares in
 * one click (no match confirmed), links the board, sets a board aside, stops searching a company
 * and revokes every accepted entry; an Offer's Brief declares and confirms that Offer's match in
 * the same action, or sets aside only that Offer's posting.
 */
import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import { App } from "../src/App";
import {
  acceptProposal,
  type AppEntry,
  excludeCompany,
  type Proposal,
  readProposals,
  type RegistryProposals,
  rejectProposal,
  rejectProposalMatch,
  revokeEntry,
} from "../src/api/employers";
import type { Fetcher } from "../src/api/http";
import {
  DECLARE_AND_READ,
  declaredInApp,
  declaredNotRead,
  foundOnBoard,
  NOT_THIS_EMPLOYER,
  NOT_THIS_POSTING,
  openBoard,
  PROPOSALS_NOTICE_LABEL,
  proposalLine,
  shadowedLine,
  STOP_READING,
  STOP_SEARCHING,
} from "../src/copy/registry";
import { LIST_REFRESH_MS, morningApi } from "../src/offers/useMorningList";
import { deferred, fakeApp, type FakeApp, offer } from "./morning-support";
import { fakeSettings, greenOnboarding, osColourScheme } from "./support";

const MISTRAL_OFFER = offer(7, { company: "Mistral AI", title: "Solutions Architect", description: null });
const OTHER_OFFER = offer(8, { company: "Litware", description: null });
const MATCH = {
  offer_id: MISTRAL_OFFER.id,
  title: "Solutions Architect",
  location: "Paris",
  url: "https://jobs.lever.co/mistral/1",
  similarity: 1000,
};
const PROPOSAL: Proposal = {
  id: "01920000-0000-7000-8000-00000000a001",
  employer: "Mistral AI",
  kind: "lever",
  board: "jobs.lever.co/mistral",
  board_url: "https://jobs.lever.co/mistral",
  match: MATCH,
  matches: [MATCH],
  proposed_at: "2026-10-05T03:00:00.000Z",
  provenance: "probe",
};
const ENTRY: AppEntry = {
  id: "01920000-0000-7000-8000-00000000e001",
  employer: "Mistral AI",
  kind: "lever",
  board: "jobs.lever.co/mistral",
  host: null,
  provenance: "probe",
  accepted_at: "2026-10-05T07:00:00.000Z",
  offer_ids: [MISTRAL_OFFER.id],
};
const LINE =
  "Mistral AI n'est pas encore déclarée. Son tableau Lever (jobs.lever.co/mistral) liste « Solutions Architect » · Paris, vu dans vos alertes.";

afterEach(() => {
  vi.useRealTimers();
});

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

interface Registry {
  state: RegistryProposals;
  /** Whether an acceptance from the Brief reads the posting. */
  confirms: boolean;
  /** Whether a decision answers `state: null`, as when the server could not read it after. */
  stateless: boolean;
  refusal: { status: number; code: string; message: string } | null;
  /** When set, the next `GET` waits for it before answering. */
  readGate: Promise<void> | null;
}

/** The fake app, with the registry proposals' routes in front of it. */
function withRegistry(app: FakeApp, registry: Registry): void {
  const inner = app.fetcher;
  app.fetcher = async (input, init) => {
    const method = init?.method ?? "GET";
    if (!input.startsWith("/api/employers/")) return inner(input, init);
    app.log.push(`${method} ${input}`);
    if (typeof init?.body === "string") app.bodies.push(JSON.parse(init.body));
    if (method === "GET") {
      const answer = registry.state;
      const gate = registry.readGate;
      registry.readGate = null;
      if (gate !== null) await gate;
      return ok(answer);
    }
    const refusal = registry.refusal;
    if (refusal !== null) return refused(refusal.status, refusal.code, refusal.message);
    const shown = (): RegistryProposals | null => (registry.stateless ? null : registry.state);
    if (input.endsWith("/accept")) {
      const body = JSON.parse(String(init?.body ?? "{}")) as { offer?: number };
      registry.state = { ...registry.state, proposals: [], accepted: [ENTRY] };
      const confirmed = body.offer !== undefined && registry.confirms;
      if (confirmed) {
        app.offers = app.offers.map((row) =>
          row.display_no === body.offer
            ? { ...row, hydration: "driven", description: "Read from the Lever board." }
            : row,
        );
      }
      return ok({ entry_id: ENTRY.id, queued: 1, confirmed, state: shown() });
    }
    if (input.endsWith("/reject") || input.endsWith("/exclude") || input.endsWith("/reject-match")) {
      registry.state = { ...registry.state, proposals: [] };
      return ok({ state: shown() });
    }
    registry.state = { ...registry.state, accepted: [], shadowed: [] };
    return ok({ state: shown() });
  };
}

function setup(state: Partial<RegistryProposals> = {}): { app: FakeApp; registry: Registry } {
  const app = fakeApp([MISTRAL_OFFER, OTHER_OFFER]);
  const registry: Registry = {
    state: { proposals: [PROPOSAL], accepted: [], shadowed: [], ...state },
    confirms: true,
    stateless: false,
    refusal: null,
    readGate: null,
  };
  withRegistry(app, registry);
  osColourScheme(false);
  render(
    <App onboarding={greenOnboarding()} settings={fakeSettings(null)} morning={morningApi(app.fetcher)} />,
  );
  return { app, registry };
}

async function notice(): Promise<HTMLElement> {
  return screen.findByRole("status", { name: PROPOSALS_NOTICE_LABEL });
}

async function pick(app: FakeApp, displayNo: number): Promise<HTMLElement> {
  const list = await screen.findByRole("listbox", { name: "Offers" });
  await waitFor(() => expect(within(list).queryAllByRole("option").length).toBeGreaterThan(0));
  await waitFor(() => expect(app.log).toContain("GET /api/employers/proposals"));
  const index = app.offers.findIndex((row) => row.display_no === displayNo);
  await userEvent.setup().click(within(list).getAllByRole("option")[index] as HTMLElement);
  const main = screen.getByRole("main");
  await within(main).findByRole("heading", { level: 2 });
  return main;
}

function strip(main: HTMLElement): HTMLElement {
  return main.querySelector('[data-part="proposal-strip"]') as HTMLElement;
}

describe("the morning list's proposals notice", () => {
  it("names each proposed employer's board and matched posting, as a polite French status", async () => {
    setup();

    const shown = await notice();

    expect(shown).toHaveAttribute("lang", "fr");
    const lines = [...shown.querySelectorAll('[data-part="proposal"] p')].map((p) => p.textContent);
    expect(lines).toEqual([LINE]);
    expect(proposalLine(PROPOSAL)).toBe(LINE);
    for (const name of ["Déclarer Mistral AI", NOT_THIS_EMPLOYER, STOP_SEARCHING]) {
      expect(within(shown).getByRole("button", { name }).tagName).toBe("BUTTON");
    }
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("links the board for the browser, never fetching it", async () => {
    const { app } = setup();

    const link = within(await notice()).getByRole("link", { name: openBoard("jobs.lever.co/mistral") });

    expect(link).toHaveAttribute("href", "https://jobs.lever.co/mistral");
    expect(link).toHaveAttribute("target", "_blank");
    expect(link).toHaveAttribute("rel", "noopener noreferrer");
    expect(app.log.some((line) => line.includes("lever.co"))).toBe(false);
  });

  it("is reached by keyboard: the board, declare, set aside, stop searching", async () => {
    setup();
    const user = userEvent.setup();
    const shown = await notice();

    within(shown).getByRole("link").focus();
    await user.tab();
    expect(within(shown).getByRole("button", { name: "Déclarer Mistral AI" })).toHaveFocus();
    await user.tab();
    expect(within(shown).getByRole("button", { name: NOT_THIS_EMPLOYER })).toHaveFocus();
    await user.tab();
    expect(within(shown).getByRole("button", { name: STOP_SEARCHING })).toHaveFocus();
  });

  it("is absent when there is nothing to propose or revoke", async () => {
    const { app } = setup({ proposals: [] });

    await waitFor(() => expect(app.log).toContain("GET /api/employers/proposals"));
    expect(screen.queryByRole("status", { name: PROPOSALS_NOTICE_LABEL })).toBeNull();
  });

  it("declares from the list without confirming any match, then offers Ne plus lire", async () => {
    const { app } = setup();

    await userEvent.setup().click(within(await notice()).getByRole("button", { name: "Déclarer Mistral AI" }));

    const shown = await notice();
    await waitFor(() => expect(shown.querySelector('[data-part="proposal"]')).toBeNull());
    expect(shown).toHaveTextContent(declaredInApp("Mistral AI", "lever"));
    expect(within(shown).getByRole("button", { name: `${STOP_READING} Mistral AI` })).toBeEnabled();
    expect(app.bodies.at(-1)).toEqual({});
    expect(app.offers[0]?.hydration).toBe("snippet_only");
  });

  it("revokes an accepted entry from the list", async () => {
    const { app } = setup({ proposals: [], accepted: [ENTRY] });

    await userEvent.setup().click(within(await notice()).getByRole("button", { name: `${STOP_READING} Mistral AI` }));

    await waitFor(() => expect(app.log).toContain(`POST /api/employers/entries/${ENTRY.id}/revoke`));
    await waitFor(() => expect(screen.queryByRole("status", { name: PROPOSALS_NOTICE_LABEL })).toBeNull());
  });

  it.each([
    [NOT_THIS_EMPLOYER, "reject"],
    [STOP_SEARCHING, "exclude"],
  ])("%s posts its decision and the proposal goes", async (label, action) => {
    const { app } = setup();

    await userEvent.setup().click(within(await notice()).getByRole("button", { name: label }));

    await waitFor(() => expect(app.log).toContain(`POST /api/employers/proposals/${PROPOSAL.id}/${action}`));
    await waitFor(() => expect(screen.queryByRole("status", { name: PROPOSALS_NOTICE_LABEL })).toBeNull());
  });

  it("says when a file entry shadows an accepted one, with Ne plus lire", async () => {
    const { app } = setup({ proposals: [], shadowed: [ENTRY] });

    const shown = await notice();
    expect(shown).toHaveTextContent(shadowedLine("Mistral AI"));
    await userEvent.setup().click(within(shown).getByRole("button", { name: `${STOP_READING} Mistral AI` }));

    await waitFor(() => expect(app.log).toContain(`POST /api/employers/entries/${ENTRY.id}/revoke`));
  });

  it("states a refused decision in a banner and keeps the proposal", async () => {
    const { registry } = setup();
    registry.refusal = { status: 409, code: "proposal_not_pending", message: "this proposal is no longer pending" };
    const shown = await notice();

    await userEvent.setup().click(within(shown).getByRole("button", { name: "Déclarer Mistral AI" }));

    expect(await within(shown).findByRole("alert")).toHaveTextContent(
      "Décision non enregistrée : this proposal is no longer pending",
    );
    expect(within(shown).getByRole("button", { name: "Déclarer Mistral AI" })).toBeEnabled();
  });

  it("reads the proposals again when a decision answers without them", async () => {
    const { app, registry } = setup();
    registry.stateless = true;
    const reads = () => app.log.filter((line) => line === "GET /api/employers/proposals").length;
    const before = reads();

    await userEvent.setup().click(within(await notice()).getByRole("button", { name: NOT_THIS_EMPLOYER }));

    await waitFor(() => expect(reads()).toBe(before + 1));
    await waitFor(() => expect(screen.queryByRole("status", { name: PROPOSALS_NOTICE_LABEL })).toBeNull());
  });

  it("never lets a read that started before a decision overwrite its answer", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const { app, registry } = setup();
    const shown = await notice();
    const gate = deferred<void>();
    registry.readGate = gate.promise; // the interval's read answers with the old state, late
    await act(async () => {
      vi.advanceTimersByTime(LIST_REFRESH_MS + 10);
    });
    await waitFor(() =>
      expect(app.log.filter((line) => line === "GET /api/employers/proposals").length).toBe(2),
    ); // the interval's read is in flight, held at the gate

    await userEvent.setup({ advanceTimers: vi.advanceTimersByTime }).click(
      within(shown).getByRole("button", { name: NOT_THIS_EMPLOYER }),
    );
    await waitFor(() => expect(app.log).toContain(`POST /api/employers/proposals/${PROPOSAL.id}/reject`));
    await waitFor(() => expect(document.querySelector('[data-part="proposal"]')).toBeNull());
    await act(async () => {
      gate.resolve();
      await gate.promise;
    });

    await act(async () => {
      await Promise.resolve();
    });
    expect(document.querySelector('[data-part="proposal"]')).toBeNull(); // the stale read dropped
  });
});

describe("the Brief's proposal strip", () => {
  it("shows the posting found on the board above the paste form, which stays", async () => {
    const { app } = setup();

    const main = await pick(app, 7);

    const area = strip(main);
    expect(area).toHaveAttribute("lang", "fr");
    expect(area).toHaveTextContent(foundOnBoard("lever", "Mistral AI", "Solutions Architect", "Paris"));
    for (const name of [DECLARE_AND_READ, NOT_THIS_POSTING, NOT_THIS_EMPLOYER]) {
      expect(within(area).getByRole("button", { name })).toBeInTheDocument();
    }
    expect(within(main).getByRole("region", { name: "Full text" })).toBeInTheDocument();
  });

  it("is absent for an Offer the board did not match", async () => {
    const { app } = setup();

    expect(strip(await pick(app, 8))).toBeNull();
  });

  it("declares and confirms this Offer's match in one click: its Brief replaces the paste form", async () => {
    const { app } = setup();
    const main = await pick(app, 7);

    await userEvent.setup().click(within(strip(main)).getByRole("button", { name: DECLARE_AND_READ }));

    await waitFor(() => expect(app.log).toContain(`POST /api/employers/proposals/${PROPOSAL.id}/accept`));
    expect(app.bodies.at(-1)).toEqual({ offer: 7 });
    await waitFor(() => expect(app.log).toContain("GET /api/offers/7/brief"));
    await waitFor(() => expect(within(main).queryByRole("region", { name: "Full text" })).toBeNull());
  });

  it("sets aside only this Offer's posting, through the match route", async () => {
    const { app } = setup();
    const main = await pick(app, 7);

    await userEvent.setup().click(within(strip(main)).getByRole("button", { name: NOT_THIS_POSTING }));

    await waitFor(() =>
      expect(app.log).toContain(`POST /api/employers/proposals/${PROPOSAL.id}/reject-match`),
    );
    expect(app.bodies.at(-1)).toEqual({ offer: 7 });
    expect(app.log).not.toContain(`POST /api/employers/proposals/${PROPOSAL.id}/reject`);
  });

  it("says so when the posting could not be read, and keeps the paste form", async () => {
    const { app, registry } = setup();
    registry.confirms = false;
    const main = await pick(app, 7);

    await userEvent.setup().click(within(strip(main)).getByRole("button", { name: DECLARE_AND_READ }));

    expect(await within(main).findByText(declaredNotRead("Mistral AI"))).toBeInTheDocument();
    expect(within(main).getByRole("region", { name: "Full text" })).toBeInTheDocument();
    expect(within(strip(main)).getByText(declaredInApp("Mistral AI", "lever"))).toBeInTheDocument();
  });

  it("offers Ne plus lire on an Offer whose employer is declared in the app", async () => {
    const { app } = setup({ proposals: [], accepted: [ENTRY] });
    const main = await pick(app, 7);

    await userEvent.setup().click(within(strip(main)).getByRole("button", { name: STOP_READING }));

    await waitFor(() => expect(app.log).toContain(`POST /api/employers/entries/${ENTRY.id}/revoke`));
    await waitFor(() => expect(strip(main)).toBeNull());
  });
});

describe("the registry API client", () => {
  function answering(data: unknown): Fetcher {
    return () => Promise.resolve(ok(data));
  }

  it("reads and decides, checking each answer", async () => {
    const state: RegistryProposals = { proposals: [PROPOSAL], accepted: [], shadowed: [ENTRY] };
    const sent: Array<[string, RequestInit | undefined]> = [];
    const recording: Fetcher = (input, init) => {
      sent.push([input, init]);
      if (input.endsWith("/accept")) {
        return Promise.resolve(ok({ entry_id: ENTRY.id, queued: 1, confirmed: false, state }));
      }
      return Promise.resolve(ok(input === "/api/employers/proposals" ? state : { state }));
    };

    expect(await readProposals(recording)).toEqual(state);
    expect((await acceptProposal(PROPOSAL.id, null, recording)).state).toEqual(state);
    await acceptProposal(PROPOSAL.id, 7, recording);
    expect(await rejectProposal(PROPOSAL.id, recording)).toEqual(state);
    expect(await rejectProposalMatch(PROPOSAL.id, 7, recording)).toEqual(state);
    expect(await excludeCompany(PROPOSAL.id, recording)).toEqual(state);
    expect(await revokeEntry(ENTRY.id, recording)).toEqual(state);

    expect(sent.map(([path]) => path)).toEqual([
      "/api/employers/proposals",
      `/api/employers/proposals/${PROPOSAL.id}/accept`,
      `/api/employers/proposals/${PROPOSAL.id}/accept`,
      `/api/employers/proposals/${PROPOSAL.id}/reject`,
      `/api/employers/proposals/${PROPOSAL.id}/reject-match`,
      `/api/employers/proposals/${PROPOSAL.id}/exclude`,
      `/api/employers/entries/${ENTRY.id}/revoke`,
    ]);
    expect(sent[1]?.[1]?.body).toBe("{}");
    expect(sent[2]?.[1]?.body).toBe('{"offer":7}');
    expect(sent[4]?.[1]?.body).toBe('{"offer":7}');
    expect(new Headers(sent[1]?.[1]?.headers).get("X-ProPulse-Client")).toBe("app");
  });

  it("answers null when the server committed but could not read the proposals", async () => {
    expect(await revokeEntry(ENTRY.id, answering({ state: null }))).toBeNull();
    const accepted = await acceptProposal(
      PROPOSAL.id,
      null,
      answering({ entry_id: ENTRY.id, queued: 0, confirmed: false, state: null }),
    );
    expect(accepted.state).toBeNull();
  });

  it.each([
    ["an unknown board kind", { proposals: [{ ...PROPOSAL, kind: "smartrecruiters" }], accepted: [], shadowed: [] }],
    ["an unknown provenance", { proposals: [], accepted: [{ ...ENTRY, provenance: "guess" }], shadowed: [] }],
    ["a missing list", { proposals: [] }],
    ["a match without its URL", { proposals: [{ ...PROPOSAL, match: { title: "x" } }], accepted: [], shadowed: [] }],
    ["a board link that is not text", { proposals: [{ ...PROPOSAL, board_url: 3 }], accepted: [], shadowed: [] }],
  ])("treats %s as unreadable", async (_, data) => {
    await expect(readProposals(answering(data))).rejects.toThrow();
  });

  it("treats a decision without its outcome as unreadable", async () => {
    await expect(acceptProposal(PROPOSAL.id, null, answering({ entry_id: ENTRY.id }))).rejects.toThrow();
    await expect(rejectProposal(PROPOSAL.id, answering([]))).rejects.toThrow();
  });
});
