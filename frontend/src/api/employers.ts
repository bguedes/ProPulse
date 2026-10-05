/**
 * The registry proposals (story 8.6a, ADR-0010 amended 2026-10-04): `GET /api/employers/proposals`
 * (the pending proposals, the entries accepted in the app and those the file shadows),
 * `POST /api/employers/proposals/{id}/accept` (from the morning list, `{}`: declares only; from
 * an Offer's Brief, `{"offer": n}`: declares and confirms that Offer's match),
 * `POST /api/employers/proposals/{id}/reject` (the board set aside), `.../reject-match` (one
 * Offer's match set aside, the board kept), `.../exclude` (the company never searched again) and
 * `POST /api/employers/entries/{id}/revoke`. A decision answers the proposals as now shown, or
 * `null` when the server committed it but could not read them: the caller then reads them again.
 *
 * A pasted apply URL (story 8.6b): `POST /api/employers/url-proposal/preview` with
 * `{"offer": n, "url": U}` names the entry the URL proposes, derived from the URL alone
 * (nothing is sent to its host; a POST keeps the URL out of access logs), and
 * `POST /api/employers/url-proposal/accept` ("Déclarer et lire") declares it and reads the
 * pasted posting at once.
 *
 * Every type comes from `schema.ts`. An answer is checked field by field before it is used: a
 * board kind or a provenance this client does not know makes the answer unreadable. Nothing here
 * fetches a board: the server only reads what the overnight probe stored.
 */
import { type Fetcher, isRecord, readInit, requestData, unreadable, writeInit } from "./http";
import type { components, paths } from "./schema";

type Schemas = components["schemas"];

export type RegistryProposals = Schemas["RegistryProposalsDTO"];
export type Proposal = Schemas["ProposalDTO"];
export type AppEntry = Schemas["AppEntryDTO"];
export type MatchedPosting = Schemas["MatchedPostingDTO"];
export type Accepted = Schemas["AcceptedDTO"];
export type BoardKind = Proposal["kind"];
export type UrlProposal = Schemas["UrlProposalDTO"];
export type UrlAccepted = Schemas["UrlAcceptedDTO"];

export const PROPOSALS_PATH = "/api/employers/proposals" satisfies keyof paths;
const ACCEPT_PATH = "/api/employers/proposals/{proposal_id}/accept" satisfies keyof paths;
const REJECT_PATH = "/api/employers/proposals/{proposal_id}/reject" satisfies keyof paths;
const REJECT_MATCH_PATH = "/api/employers/proposals/{proposal_id}/reject-match" satisfies keyof paths;
const EXCLUDE_PATH = "/api/employers/proposals/{proposal_id}/exclude" satisfies keyof paths;
const REVOKE_PATH = "/api/employers/entries/{entry_id}/revoke" satisfies keyof paths;
export const URL_PROPOSAL_PATH = "/api/employers/url-proposal/preview" satisfies keyof paths;
const URL_ACCEPT_PATH = "/api/employers/url-proposal/accept" satisfies keyof paths;

/** Every board kind, exhaustively: a kind added to the schema fails here. */
const KIND_SET = {
  greenhouse: true,
  lever: true,
  ashby: true,
  phenom: true,
  workday: true,
  successfactors: true,
  generic: true,
} as const satisfies Record<BoardKind, true>;
const REVERSES_SET = { excluded: true, revoked: true } as const;
const PROVENANCE_SET = { probe: true, url: true } as const satisfies Record<
  AppEntry["provenance"],
  true
>;

export const NO_PROPOSALS: RegistryProposals = { proposals: [], accepted: [], shadowed: [] };

function member(set: object, value: unknown): boolean {
  return typeof value === "string" && Object.hasOwn(set, value);
}

function isMatch(value: unknown): value is MatchedPosting {
  return (
    isRecord(value) &&
    typeof value["offer_id"] === "string" &&
    typeof value["title"] === "string" &&
    (value["location"] === null || typeof value["location"] === "string") &&
    typeof value["url"] === "string" &&
    typeof value["similarity"] === "number"
  );
}

function isProposal(value: unknown): value is Proposal {
  return (
    isRecord(value) &&
    typeof value["id"] === "string" &&
    typeof value["employer"] === "string" &&
    member(KIND_SET, value["kind"]) &&
    typeof value["board"] === "string" &&
    (value["board_url"] === null || typeof value["board_url"] === "string") &&
    isMatch(value["match"]) &&
    Array.isArray(value["matches"]) &&
    value["matches"].every(isMatch) &&
    typeof value["proposed_at"] === "string" &&
    member(PROVENANCE_SET, value["provenance"])
  );
}

function isEntry(value: unknown): value is AppEntry {
  return (
    isRecord(value) &&
    typeof value["id"] === "string" &&
    typeof value["employer"] === "string" &&
    member(KIND_SET, value["kind"]) &&
    (value["board"] === null || typeof value["board"] === "string") &&
    (value["host"] === null || typeof value["host"] === "string") &&
    member(PROVENANCE_SET, value["provenance"]) &&
    typeof value["accepted_at"] === "string" &&
    Array.isArray(value["offer_ids"]) &&
    value["offer_ids"].every((id) => typeof id === "string")
  );
}

function asProposals(data: unknown): RegistryProposals {
  if (
    !isRecord(data) ||
    !Array.isArray(data["proposals"]) ||
    !data["proposals"].every(isProposal) ||
    !Array.isArray(data["accepted"]) ||
    !data["accepted"].every(isEntry) ||
    !Array.isArray(data["shadowed"]) ||
    !data["shadowed"].every(isEntry)
  ) {
    throw unreadable();
  }
  return data as RegistryProposals;
}

/** The proposals a decision answered: `null` when the server could not read them after it. */
function asDecided(data: unknown): RegistryProposals | null {
  if (!isRecord(data)) throw unreadable();
  return data["state"] === null ? null : asProposals(data["state"]);
}

function withId(template: string, name: string, id: string): string {
  return template.replace(`{${name}}`, encodeURIComponent(id));
}

/** The pending proposals, the entries accepted in the app and those the file shadows. */
export async function readProposals(fetcher: Fetcher = fetch): Promise<RegistryProposals> {
  return asProposals(await requestData(fetcher, PROPOSALS_PATH, readInit()));
}

/**
 * Declare the proposed entry `id`. `offer` is the number of the Offer whose Brief it was
 * accepted from, whose match it then confirms; `null` from the morning list.
 */
export async function acceptProposal(
  id: string,
  offer: number | null,
  fetcher: Fetcher = fetch,
): Promise<Accepted> {
  const body = offer === null ? {} : { offer };
  const data = await requestData(
    fetcher,
    withId(ACCEPT_PATH, "proposal_id", id),
    writeInit("POST", body),
  );
  if (
    !isRecord(data) ||
    typeof data["entry_id"] !== "string" ||
    typeof data["queued"] !== "number" ||
    typeof data["confirmed"] !== "boolean"
  ) {
    throw unreadable();
  }
  return { ...(data as Accepted), state: asDecided(data) };
}

/** Set the proposed board `id` aside for good ("Ce n'est pas elle"). */
export async function rejectProposal(
  id: string,
  fetcher: Fetcher = fetch,
): Promise<RegistryProposals | null> {
  return asDecided(
    await requestData(fetcher, withId(REJECT_PATH, "proposal_id", id), writeInit("POST")),
  );
}

/** Set aside the posting proposal `id` matched for Offer `offer` only; the board stays. */
export async function rejectProposalMatch(
  id: string,
  offer: number,
  fetcher: Fetcher = fetch,
): Promise<RegistryProposals | null> {
  return asDecided(
    await requestData(
      fetcher,
      withId(REJECT_MATCH_PATH, "proposal_id", id),
      writeInit("POST", { offer }),
    ),
  );
}

/** Never search the company of proposal `id` again ("Ne plus chercher cette entreprise"). */
export async function excludeCompany(
  id: string,
  fetcher: Fetcher = fetch,
): Promise<RegistryProposals | null> {
  return asDecided(
    await requestData(fetcher, withId(EXCLUDE_PATH, "proposal_id", id), writeInit("POST")),
  );
}

/** Stop reading the entry `id` from the next run on ("Ne plus lire"). */
export async function revokeEntry(
  id: string,
  fetcher: Fetcher = fetch,
): Promise<RegistryProposals | null> {
  return asDecided(
    await requestData(fetcher, withId(REVOKE_PATH, "entry_id", id), writeInit("POST")),
  );
}

function isNullableString(value: unknown): boolean {
  return value === null || typeof value === "string";
}

function asUrlProposal(data: unknown): UrlProposal {
  if (
    !isRecord(data) ||
    typeof data["url"] !== "string" ||
    typeof data["employer"] !== "string" ||
    !member(KIND_SET, data["kind"]) ||
    typeof data["host"] !== "string" ||
    !isNullableString(data["tenant"]) ||
    !isNullableString(data["site"]) ||
    !isNullableString(data["board"]) ||
    typeof data["reads_now"] !== "boolean" ||
    !(data["reverses"] === null || member(REVERSES_SET, data["reverses"]))
  ) {
    throw unreadable();
  }
  return data as UrlProposal;
}

/**
 * The entry the apply URL `url`, pasted for Offer `offer`, proposes (story 8.6b). The server
 * derives it from the URL alone: nothing is sent to that URL's host.
 */
export async function readUrlProposal(
  offer: number,
  url: string,
  fetcher: Fetcher = fetch,
): Promise<UrlProposal> {
  return asUrlProposal(
    await requestData(fetcher, URL_PROPOSAL_PATH, writeInit("POST", { offer, url: url.trim() })),
  );
}

/** "Déclarer et lire": declare the entry `url` proposes, and read Offer `offer`'s posting at once. */
export async function acceptUrlProposal(
  offer: number,
  url: string,
  fetcher: Fetcher = fetch,
): Promise<UrlAccepted> {
  const data = await requestData(
    fetcher,
    URL_ACCEPT_PATH,
    writeInit("POST", { offer, url: url.trim() }),
  );
  if (
    !isRecord(data) ||
    typeof data["entry_id"] !== "string" ||
    typeof data["queued"] !== "number" ||
    typeof data["confirmed"] !== "boolean" ||
    (data["sitemaps"] !== null && typeof data["sitemaps"] !== "number") ||
    typeof data["sitemaps_unknown"] !== "boolean" ||
    typeof data["degraded"] !== "boolean" ||
    !isNullableString(data["cause"]) ||
    !(data["reverses"] === null || member(REVERSES_SET, data["reverses"]))
  ) {
    throw unreadable();
  }
  return { ...(data as UrlAccepted), state: asDecided(data) };
}

/** The registry proposals' requests, over one fetcher. */
export interface RegistryApi {
  read: () => Promise<RegistryProposals>;
  accept: (id: string, offer: number | null) => Promise<Accepted>;
  reject: (id: string) => Promise<RegistryProposals | null>;
  rejectMatch: (id: string, offer: number) => Promise<RegistryProposals | null>;
  exclude: (id: string) => Promise<RegistryProposals | null>;
  revoke: (id: string) => Promise<RegistryProposals | null>;
  /** The entry a pasted apply URL proposes (story 8.6b); a test that leaves it out has none. */
  previewUrl?: (offer: number, url: string) => Promise<UrlProposal>;
  /** "Déclarer et lire" (story 8.6b). */
  acceptUrl?: (offer: number, url: string) => Promise<UrlAccepted>;
}

export function registryApi(fetcher: Fetcher): RegistryApi {
  return {
    read: () => readProposals(fetcher),
    accept: (id, offer) => acceptProposal(id, offer, fetcher),
    reject: (id) => rejectProposal(id, fetcher),
    rejectMatch: (id, offer) => rejectProposalMatch(id, offer, fetcher),
    exclude: (id) => excludeCompany(id, fetcher),
    revoke: (id) => revokeEntry(id, fetcher),
    previewUrl: (offer, url) => readUrlProposal(offer, url, fetcher),
    acceptUrl: (offer, url) => acceptUrlProposal(offer, url, fetcher),
  };
}
