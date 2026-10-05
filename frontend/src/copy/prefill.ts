/**
 * The copy of the Brief's pre-fill (story 6.5), verbatim. Direct, senior register: no
 * celebration, no "we", no exclamation. The outcome is one line and the list of the fields left
 * empty, each with its reason in words; it never says the form was sent, because only Bruno sends
 * it. Story 6.6 replaces the stop lines with its banners and a retry.
 */
import type { DriverStatus } from "../api/formRead";
import type { DeclineReason, PlanSkip, PrefillReadiness } from "../api/prefill";

export const PREFILL = "Pré-remplir le formulaire";
export const PREFILLING = "Pré-remplissage…";

/** The action's accessible name: it opens a browser window and never submits. */
export const PREFILL_NAME =
  "Pré-remplir le formulaire (ouvre une fenêtre de navigateur, ne soumet jamais le formulaire)";

/** Why the action is disabled, by the server's closed reason. */
export const NOT_READY = {
  already_submitted: "Candidature déjà marquée : rien à pré-remplir",
  form_not_read: "Lis d'abord le formulaire",
  form_not_readable: "URL hors des formulaires employeurs",
  not_adapted: "Adapte d'abord le CV",
  generation_running: "Génération en cours",
} as const satisfies Record<Exclude<PrefillReadiness, "ready">, string>;

/** Why the plan left a field empty, in words. */
export const SKIP_REASONS = {
  not_observed: "liste non lue sur le formulaire",
  not_mapped: "champ non reconnu",
  no_value: "pas de valeur",
  over_budget: "trop long pour le champ",
  multiline_value: "plusieurs lignes pour un champ d'une ligne",
  unlabelled: "champ sans libellé",
  not_a_cv_file: "fichier autre que le CV",
  kind_mismatch: "format refusé par le champ",
  file_type_not_accepted: "le champ n'accepte ni le .docx ni le .pdf",
  file_changed: "fichier modifié depuis le gel du paquet",
  plan_full: "trop de champs pour un seul pré-remplissage",
} as const satisfies Record<PlanSkip, string>;

/** Why the driver left a field alone, in words. */
export const DECLINE_REASONS = {
  missing: "champ introuvable sur la page",
  custom_widget: "contrôle non standard",
  action_control: "bouton d'action",
  credential: "champ d'identifiant",
  not_fillable: "champ non modifiable",
  not_plain_choice: "choix non standard",
  page_script_attached: "script de page attaché",
  in_shadow_root: "champ dans un composant isolé",
  control_changed: "champ changé depuis la lecture",
  invalid_value: "valeur refusée par le champ",
  fill_failed: "saisie échouée",
} as const satisfies Record<DeclineReason, string>;

/** What a pre-fill that did not end `ok` met, by the driver's status. */
export const PREFILL_STOPS = {
  ok: "Formulaire pré-rempli",
  host_refused: "Hôte refusé",
  driver_busy: "Une fenêtre est déjà ouverte, réessayer une fois fermée",
  driver_unavailable: "Navigateur indisponible (companion arrêté ou navigateur absent)",
  navigation_failed: "Page injoignable",
  window_closed: "Fenêtre fermée avant la fin",
  failed: "Pré-remplissage échoué",
  deadline: "Délai dépassé",
  page_acted: "La page a agi d'elle-même : vérifie le site de l'employeur",
  form_in_frame: "Formulaire dans un cadre, non rempli",
  no_form: "Aucun formulaire sur la page",
  job_board_refused: "Jobboard refusé",
  captcha: "CAPTCHA affiché",
  login_required: "Connexion requise",
  account_required: "Création de compte requise",
} as const satisfies Record<DriverStatus, string>;

function fields(count: number): string {
  return count === 1 ? "champ" : "champs";
}

function typedCount(count: number): string {
  return `${count} ${fields(count)} ${count === 1 ? "saisi" : "saisis"}`;
}

function emptyCount(count: number): string {
  return `${count} ${count === 1 ? "laissé vide" : "laissés vides"}`;
}

function unreachedCount(count: number): string {
  return `${count} ${count === 1 ? "non atteint" : "non atteints"}`;
}

/** The line after an `ok` pre-fill: what was typed, what stayed empty, and who sends it. */
export function prefilledLine(version: number, typed: number, empty: number): string {
  return (
    `Formulaire pré-rempli (version ${version}) : ${typedCount(typed)}, ${emptyCount(empty)}. ` +
    "Relis-le, puis envoie-le toi-même."
  );
}

/** The line when nothing could be typed: the driver was not called. */
export function nothingToTypeLine(version: number, empty: number): string {
  return `Rien à pré-remplir (version ${version}) : ${empty} ${fields(empty)} ${empty === 1 ? "laissé vide" : "laissés vides"}. Copy Package reste disponible.`;
}

/** The line after a pre-fill that stopped, by its status: what it still typed, and the rest. */
export function stoppedLine(
  version: number,
  status: Exclude<DriverStatus, "ok">,
  typed: number,
  empty: number,
  unreached: number,
): string {
  if (status === "failed" && typed === 0) {
    // A failure (a timeout among them) says nothing of what the window holds: never "0 saisi".
    return `${PREFILL_STOPS.failed} (version ${version}) : ${UNKNOWN_FIELDS}. Copy Package reste disponible.`;
  }
  const counts = [typedCount(typed), emptyCount(empty), ...(unreached > 0 ? [unreachedCount(unreached)] : [])];
  return `${PREFILL_STOPS[status]} (version ${version}) : ${counts.join(", ")}. Copy Package reste disponible.`;
}

/** What a failed pre-fill says of the fields: the browser did not report them. */
export const UNKNOWN_FIELDS =
  "le navigateur n'a pas dit quels champs il a saisis, vérifie la fenêtre si elle est ouverte";

/** One field left empty: `label : reason`. */
export function emptyField(label: string, reason: string): string {
  return `${label === "" ? "Champ sans libellé" : label} : ${reason}`;
}

/** The headings of the lists under the line. */
export const EMPTY_FIELDS = "Laissés vides :";
export const TYPED_FIELDS = "Saisis :";
export const UNREACHED_FIELDS = "Non atteints :";

/** A pre-fill the app refused or could not send. @errorBanner */
export function prefillFailed(reason: string): string {
  return `Pré-remplissage sans réponse : ${reason}. Une fenêtre a pu s'ouvrir : vérifie-la ; le résultat enregistré s'affiche dès qu'il est relu.`;
}
