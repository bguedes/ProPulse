/**
 * The copy of the Brief's pre-fill (stories 6.5, 9.5), verbatim. Direct, senior register: no
 * celebration, no "we", no exclamation. One `Pré-remplir` press reads the form, then fills it;
 * when the read finds questions with no current draft, it drafts them and stops, and the button
 * becomes `Remplir le formulaire`. The outcome is one line and the list of the fields left empty,
 * each with its reason in words; it never says the form was sent, because only Bruno sends it. A
 * status other than `ok` is story 6.6's banner (`fallback.ts`), not a line here.
 */
import type { DeclineReason, PlanSkip, PrefillReadiness } from "../api/prefill";

export const PREFILL = "Pré-remplir";
export const PREFILLING = "Pré-remplissage…";
/** After a drafting stop (story 9.5): the fill against the latest read, after the review. */
export const FILL_FORM = "Remplir le formulaire";

/** The action's accessible name: it reads the form, then fills it, and never submits. */
export const PREFILL_NAME =
  "Pré-remplir : lit le formulaire puis le remplit (ouvre une fenêtre de navigateur, ne soumet jamais le formulaire)";
/** The fill's accessible name: it fills against the latest read, and never submits. */
export const FILL_FORM_NAME =
  "Remplir le formulaire (ouvre une fenêtre de navigateur, ne soumet jamais le formulaire)";

/** The review stop: the new questions were drafted, and the fill waits for Bruno's reading. */
export function reviewNotice(count: number): string {
  const questions = count === 1 ? "nouvelle question rédigée" : "nouvelles questions rédigées";
  return `${count} ${questions} : relis-les avant de remplir.`;
}

/** While the answers-only job drafts the questions the read found (story 9.5). */
export const DRAFTING_LINE =
  "Formulaire lu : de nouvelles questions sont en cours de rédaction. Rien n'a été rempli.";

/** The press's drafting ended without a draft for every question (story 9.5). */
export const DRAFTING_FAILED =
  "La rédaction des nouvelles questions a échoué : réessaie ou rédige-les toi-même.";

/** Why `Relire le formulaire` waits: a press is reading or filling the form. */
export const PRESS_RUNNING = "Pré-remplissage en cours";

/** The mark beside an answer the press's own job drafted, until the fill. */
export const NEW_DRAFT = "nouvelle";

/** Why the action is disabled, by the server's closed reason. */
export const NOT_READY = {
  already_submitted: "Candidature déjà marquée : rien à pré-remplir",
  check_employer_site: "Vérifie d'abord sur le site de l'employeur ce que la page a envoyé",
  form_not_readable: "URL hors des formulaires employeurs",
  not_adapted: "Génère d'abord le dossier.",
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

function fields(count: number): string {
  return count === 1 ? "champ" : "champs";
}

function typedCount(count: number): string {
  return `${count} ${fields(count)} ${count === 1 ? "saisi" : "saisis"}`;
}

function emptyCount(count: number): string {
  return `${count} ${count === 1 ? "laissé vide" : "laissés vides"}`;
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

/** One field left empty: `label : reason`. */
export function emptyField(label: string, reason: string): string {
  return `${label === "" ? "Champ sans libellé" : label} : ${reason}`;
}

/** The heading of the fields a pre-fill typed before it stopped. */
export const TYPED_FIELDS = "Saisis :";

/** A pre-fill the app refused or could not send. @errorBanner */
export function prefillFailed(reason: string): string {
  return `Pré-remplissage sans réponse : ${reason}. Une fenêtre a pu s'ouvrir : vérifie-la ; le résultat enregistré s'affiche dès qu'il est relu.`;
}
