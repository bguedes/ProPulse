/**
 * The copy of the field panel's source line and of the form read (story 6.4), verbatim. Direct,
 * senior register: no celebration, no "we", no exclamation, no progress theatre. Each outcome is
 * one plain line keyed by the driver's status and the read's note; story 6.6 replaces it with
 * its banners.
 */
import type { DriverStatus, ReadNote } from "../api/formRead";
import type { AtsType, Confidence, UnreadableReason } from "../api/offers";
import { ATS_NAMES } from "./offers";

/** The source line of a list read from the form: `Lu sur le formulaire · host · date`. */
export function observedSource(host: string, date: string): string {
  return ["Lu sur le formulaire", host, date].filter((part) => part !== "").join(" · ");
}

/** The source line of a list anticipated from the ATS type: `Anticipé d'après le modèle X`. */
export function anticipatedSource(ats: AtsType): string {
  return `Anticipé d'après le modèle ${ATS_NAMES[ats]}`;
}

/** An anticipated list standing in for a read list the store could not answer. */
export const FALLBACK_SOURCE =
  "Liste lue illisible pour le moment (stockage) : liste anticipée affichée";

/** How old a read list may be before a new read is advised. */
export const STALE_AFTER_DAYS = 30;
/** Appended to the source line of a list read more than 30 days ago. */
export const READ_AGAIN_ADVISED = "relire conseillé";

/** A field's budget when the form set it, or the default when it did not. */
export function observedBudget(budget: number, fromForm: boolean): string {
  return fromForm
    ? `limite du formulaire : ${budget}`
    : `pas de limite sur le formulaire, ${budget} par défaut`;
}

export const READ_FORM = "Lire le formulaire";
export const READ_FORM_AGAIN = "Relire le formulaire";
export const READING_FORM = "Lecture du formulaire…";

/** The action's accessible name: it says a browser window opens. */
export function readFormName(again: boolean): string {
  const action = again ? READ_FORM_AGAIN : READ_FORM;
  return `${action} (ouvre une fenêtre de navigateur)`;
}

/** Why the action is disabled, by the server's closed reason. */
export function unreadableReason(reason: UnreadableReason, board: string | null): string {
  switch (reason) {
    case "no_apply_url":
      return "Pas d'URL de candidature";
    case "job_board":
      return `${board ?? "Jobboard"} : jamais automatisé`;
    case "not_allowlisted":
      return "Hôte hors liste des formulaires employeurs";
  }
}

/** The list that stays when a read stored nothing, by its source. */
export function keptList(source: Confidence): string {
  return source === "observed" ? "liste lue conservée" : "liste anticipée conservée";
}

/** The line after a read that stored the form's list: `Formulaire lu : 9 champs, 3 questions`. */
export function formReadLine(fields: number, questions: number): string {
  const fieldNoun = fields === 1 ? "champ" : "champs";
  const questionNoun = questions === 1 ? "question" : "questions";
  return `Formulaire lu : ${fields} ${fieldNoun}, ${questions} ${questionNoun}`;
}

/** Appended when the stored list asks other questions than before: the drafts are stale. */
export const QUESTIONS_CHANGED = "les questions ont changé : réponses à régénérer";

/** An `ok` read that stored nothing, by why. */
export const NOT_STORED = {
  not_kept: "Formulaire lu, rien de retenu",
  redirected: "La page a mené à un autre formulaire, rien d'enregistré",
  store_failed: "Formulaire lu, non enregistré",
} as const satisfies Record<Exclude<ReadNote, "questions_changed">, string>;
export const NOT_STORED_PLAIN = "Formulaire lu, rien d'enregistré";

/** What a read that did not end `ok` met, by the driver's status. */
export const READ_OUTCOMES = {
  ok: "Formulaire lu",
  host_refused: "Hôte refusé",
  driver_busy: "Une fenêtre est déjà ouverte, réessayer une fois fermée",
  driver_unavailable: "Navigateur indisponible (companion arrêté ou navigateur absent)",
  navigation_failed: "Page injoignable",
  window_closed: "Fenêtre fermée avant la fin",
  failed: "Lecture échouée",
  deadline: "Délai dépassé",
  page_acted: "La page a agi d'elle-même",
  form_in_frame: "Formulaire dans un cadre, non lu",
  no_form: "Aucun formulaire sur la page",
  job_board_refused: "Jobboard refusé",
  captcha: "CAPTCHA affiché",
  login_required: "Connexion requise",
  account_required: "Création de compte requise",
} as const satisfies Record<DriverStatus, string>;

/** A read the app refused or could not send. @errorBanner */
export function formReadFailed(reason: string): string {
  return `Formulaire non lu : ${reason}`;
}
