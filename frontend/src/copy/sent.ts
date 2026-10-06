/**
 * The copy of `Tu l'as envoyée ?` (story 9.6), verbatim, in the app's "tu" register. The question
 * appears once the pre-filled window Bruno was handed is closed; only his `Oui` marks the
 * Application as submitted. After a fill the page acted on, the question has its own wording: the
 * page may have sent the form itself, so he checks the employer's site first.
 */
export const SENT_QUESTION = "Tu l'as envoyée ?";
/** After `page_acted` (Bruno's 9.5 decision: "tu", not the AC's "vous"). */
export const SENT_QUESTION_PAGE_ACTED =
  "La page a peut-être envoyé le formulaire elle-même. Vérifie sur le site de l'employeur : tu l'as envoyée ?";
export const SENT_YES = "Oui";
export const SENT_NOT_YET = "Pas encore";
/** The question's accessible group name. */
export const SENT_GROUP = "Candidature envoyée ?";

export function sentNotRecorded(reason: string): string {
  return `Réponse non enregistrée : ${reason}.`;
}

/** A newer package version was frozen since that fill: the mark route would refuse its version. */
export const SENT_STALE =
  "Une version plus récente du dossier a été figée depuis ce remplissage : marque l'envoi depuis le bouton « Mark as submitted ».";
/** The only answer to the stale wording; it dismisses the question (recorded as `Pas encore`). */
export const SENT_UNDERSTOOD = "Compris";
/** The question's one return, on the next opening. */
export const SENT_LAST_TIME = "Dernière fois que je te le demande pour ce remplissage.";
/** After `page_acted`, `Oui` marks only once the site check is recorded. */
export const SITE_CHECK_NOT_RECORDED =
  "La vérification du site de l'employeur n'a pas été enregistrée : rien n'a été marqué.";
