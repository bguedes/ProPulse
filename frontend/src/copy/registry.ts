/**
 * The registry proposals' copy (story 8.6a, EXPERIENCE.md "Registry proposals"), in French, the
 * app's voice for this notice, verbatim from the sprint change proposal of 2026-10-04 (§3.5).
 * Every element that renders it is marked `lang="fr"`.
 */
import type { BoardKind } from "../api/employers";

/** The notice's label: the employers ProPulse found and Bruno has not declared. */
export const PROPOSALS_NOTICE_LABEL = "Employeurs à déclarer";

/** Each board kind's name, as Bruno would recognise it. */
export const BOARD_NAMES = {
  greenhouse: "Greenhouse",
  lever: "Lever",
  ashby: "Ashby",
  phenom: "Phenom",
  workday: "Workday",
  successfactors: "SuccessFactors",
  generic: "site carrières",
} as const satisfies Record<BoardKind, string>;

function place(title: string, location: string | null | undefined): string {
  return location ? `${title} · ${location}` : title;
}

/**
 * The morning list's line: `Mistral AI n'est pas encore déclarée. Son tableau Lever
 * (jobs.lever.co/mistral) liste « Solutions Architect » · Paris, vu dans vos alertes.`
 */
export function proposalLine(proposal: {
  employer: string;
  kind: BoardKind;
  board: string;
  match: { title: string; location: string | null };
}): string {
  return `${proposalLead(proposal)}${proposal.board}${proposalTail(proposal)}`;
}

/** The line up to the board, which the notice renders as a link: `… Son tableau Lever (`. */
export function proposalLead(proposal: { employer: string; kind: BoardKind }): string {
  return `${proposal.employer} n'est pas encore déclarée. Son tableau ${BOARD_NAMES[proposal.kind]} (`;
}

/**
 * The line after the board: `) liste « Solutions Architect » · Paris, vu dans vos alertes.`; for
 * a board proposed from an apply URL Bruno pasted (story 8.6b), `…, le lien que vous avez collé.`
 */
export function proposalTail(proposal: {
  match: { title: string; location: string | null };
  provenance?: "probe" | "url";
}): string {
  const where = proposal.match.location ? ` · ${proposal.match.location}` : "";
  const seen = proposal.provenance === "url" ? "le lien que vous avez collé" : "vu dans vos alertes";
  return `) liste « ${proposal.match.title} »${where}, ${seen}.`;
}

/** The board link's accessible name: it opens the board in the browser, never fetched by the app. */
export function openBoard(board: string): string {
  return `Ouvrir le tableau ${board}`;
}

/** The morning list's primary action: declare the employer, and confirm no match. */
export function declareEmployer(employer: string): string {
  return `Déclarer ${employer}`;
}

/** Sets a proposed board aside for good, on the notice and on the Brief alike. */
export const NOT_THIS_EMPLOYER = "Ce n'est pas elle";

/** On the Brief: sets aside this Offer's matched posting only; the board stays proposable. */
export const NOT_THIS_POSTING = "Ce n'est pas cette annonce";

/** Never searches the company again: no board of it is probed or proposed any more. */
export const STOP_SEARCHING = "Ne plus chercher cette entreprise";

/** The Brief's strip: `Trouvée sur le tableau Lever de Mistral AI : Solutions Architect · Paris`. */
export function foundOnBoard(
  kind: BoardKind,
  employer: string,
  title: string,
  location: string | null | undefined,
): string {
  return `Trouvée sur le tableau ${BOARD_NAMES[kind]} de ${employer} : ${place(title, location)}`;
}

/** The Brief's primary action: declare the employer and confirm this Offer's match at once. */
export const DECLARE_AND_READ = "Déclarer et lire cette offre";

/** A file entry shadows an accepted one: the file wins. */
export function shadowedLine(employer: string): string {
  return `${employer} est aussi déclarée dans config/employers.toml : c'est cette déclaration qui est utilisée.`;
}

/**
 * An employer declared in the app, on its Offer's pane: `(tableau Lever)` for a board, `(Workday,
 * accenture.wd103.myworkdayjobs.com)` or `(site carrières, jobs.example.com)` for a host.
 */
export function declaredInApp(employer: string, kind: BoardKind, host?: string | null): string {
  const where = host ? `${BOARD_NAMES[kind]}, ${host}` : `tableau ${BOARD_NAMES[kind]}`;
  return `${employer} est déclarée dans l'app (${where}).`;
}

/**
 * The Brief's proposal after a pasted URL on an undeclared host (story 8.6b, proposal §3.5):
 * `accenture.wd103.myworkdayjobs.com n'est pas déclaré. Déclarer Accenture (Workday, site
 * AccentureCareers) et lire cette offre ?`
 */
export function urlProposalLine(proposal: {
  host: string;
  employer: string;
  kind: BoardKind;
  site: string | null;
}): string {
  const what =
    proposal.kind === "workday" && proposal.site
      ? `Workday, site ${proposal.site}`
      : BOARD_NAMES[proposal.kind];
  return `${proposal.host} n'est pas déclaré. Déclarer ${proposal.employer} (${what}) et lire cette offre ?`;
}

/** The URL proposal's primary action: declare the employer and read the pasted posting. */
export const DECLARE_AND_READ_URL = "Déclarer et lire";

/** The URL proposal's ghost action: nothing is declared, the paste form stays. */
export const CANCEL_URL_PROPOSAL = "Annuler";

/** The URL proposal is being worked out (no request reaches the host). */
export const URL_PROPOSAL_PENDING = "Lecture du lien…";

/**
 * A declaration from a pasted URL whose host's robots.txt lists no sitemap: the posting was
 * read, but its later offers still need a paste.
 */
export function declaredWithoutSitemap(employer: string): string {
  return `${employer} est déclarée, mais son robots.txt ne liste aucun sitemap : ses prochaines offres demanderont encore un collage.`;
}

/** A declaration whose entry is degraded, by cause: no sitemap, robots.txt unread or too slow. */
export function declaredDegraded(employer: string, cause: string | null | undefined): string {
  if (cause === "robots_unavailable") {
    return `${employer} est déclarée, mais son robots.txt n'a pas pu être lu : ses prochaines offres demanderont encore un collage.`;
  }
  if (cause === "robots_crawl_delay_too_long") {
    return `${employer} est déclarée, mais son robots.txt demande d'attendre trop longtemps entre deux lectures : ses prochaines offres demanderont encore un collage.`;
  }
  return declaredWithoutSitemap(employer);
}

/** The posting was read, but the host's robots.txt was not: its sitemaps are unknown. */
export function declaredSitemapsUnknown(employer: string): string {
  return `${employer} est déclarée et l'offre lue, mais son robots.txt n'a pas été lu : ses prochaines offres demanderont peut-être un collage.`;
}

/** A retried declaration the server had already recorded. */
export function alreadyDeclared(employer: string): string {
  return `${employer} était déjà déclarée.`;
}

/** Another decision is in flight: this one waits for it. */
export const DECISION_BUSY = "Une autre décision est en cours : réessayez dans un instant.";

/** Dismisses a declaration's notice. */
export const DISMISS_NOTICE = "Fermer";

/** Declaring an employer Bruno had set aside reverses that decision, and the proposal says so. */
export function reversesLine(reverses: "excluded" | "revoked" | null | undefined): string | null {
  if (reverses === "excluded") return "Déclarer annule « Ne plus chercher cette entreprise ».";
  if (reverses === "revoked") return "Déclarer annule « Ne plus lire ».";
  return null;
}

/** A declaration from a pasted URL whose posting could not be read: paste its text. */
export function declaredUrlNotRead(employer: string): string {
  return `${employer} est déclarée. L'offre n'a pas pu être lue : collez son texte.`;
}

/**
 * A URL that proposes nothing: the server's reason.
 *
 * @errorBanner
 */
export function urlNotProposable(reason: string): string {
  return `Rien à déclarer : ${reason}`;
}

/** Revokes an accepted entry: it is no longer read from the next run on. */
export const STOP_READING = "Ne plus lire";

/** A declaration that only declared: the Offer was not read, resolution will try tonight. */
export function declaredNotRead(employer: string): string {
  return `${employer} est déclarée. L'offre n'a pas pu être lue : elle sera cherchée cette nuit.`;
}

/**
 * A decision that failed: the server's reason.
 *
 * @errorBanner
 */
export function decisionFailed(reason: string): string {
  return `Décision non enregistrée : ${reason}`;
}
