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

/** The line after the board: `) liste « Solutions Architect » · Paris, vu dans vos alertes.` */
export function proposalTail(proposal: { match: { title: string; location: string | null } }): string {
  const where = proposal.match.location ? ` · ${proposal.match.location}` : "";
  return `) liste « ${proposal.match.title} »${where}, vu dans vos alertes.`;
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

/** An employer declared in the app, on its Offer's pane. */
export function declaredInApp(employer: string, kind: BoardKind): string {
  return `${employer} est déclarée dans l'app (tableau ${BOARD_NAMES[kind]}).`;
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
