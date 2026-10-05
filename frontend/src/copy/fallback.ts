/**
 * The copy of story 6.6's banners, verbatim: what a read or a pre-fill that did not end `ok`
 * says, in the app's register (direct, no "we", no celebration). Each status has its sentence,
 * in a read form and a pre-fill form where they differ, ending with where the package goes: on
 * the Brief it is pasted (`here`), outside it it is copied from the Brief (`brief`), and before
 * a package exists it waits for the adapted CV (`none`). A `driver_unavailable` adds its remedy
 * from the server's closed code (commands and variables as code), a wall names what was seen,
 * a page that acted lists what it did, and a pre-fill that typed fields before it stopped says
 * so. The server decides which affordances a banner offers (`FallbackBanner`); nothing here
 * does. Only the pre-fill's page-acted sentence is error-banner copy ending with `!`.
 */
import type { DriverStatus, RemedyCode, WallMarker } from "../api/formRead";

/** Every status a banner renders: all but `ok`. */
export type FallbackStatus = Exclude<DriverStatus, "ok">;

/** The action that met the status. */
export type DriverAction = "read" | "prefill";

/** Where the package can be had from where the banner is: here, from the Brief, not yet. */
export type CopyRoute = "here" | "brief" | "none";

/** What a sentence may name: the employer page's host, the board a refusal names, the route. */
export interface SentenceContext {
  host: string;
  refusedAs: string | null;
  route: CopyRoute;
}

type Sentence = (context: SentenceContext) => string;

/** The pre-fill's page may have sent the form: the strongest wording, never a retry. @errorBanner */
export const PAGE_ACTED_SENTENCE =
  "La page a peut-être envoyé le formulaire toute seule ; vérifie sur le site de l'employeur avant de marquer quoi que ce soit !";

/** A read types nothing: the page reacted on its own, and nothing was sent by the app. */
export const PAGE_REACTED_SENTENCE =
  "La page a réagi d'elle-même pendant la lecture : rien n'a été saisi. Ouvre-la dans ton navigateur pour voir où elle en est.";

/** The host a sentence names; the employer's site when the URL gives none. */
export function siteOf(host: string): string {
  return host === "" ? "le site de l'employeur" : host;
}

/** How a sentence ends, by where the package is: after opening the page, or straight to a form. */
const PASTE_TAILS = {
  here: {
    open: "Ouvre la page dans ton navigateur et colle le paquet.",
    form: "Colle le paquet dans le formulaire de l'employeur.",
  },
  brief: {
    open: "Ouvre la page dans ton navigateur et copie le paquet depuis le Brief.",
    form: "Copie le paquet depuis le Brief, puis colle-le dans le formulaire de l'employeur.",
  },
  none: {
    open: "Ouvre la page dans ton navigateur ; le paquet se copie une fois le CV adapté.",
    form: "Le paquet se copie une fois le CV adapté, puis se colle dans le formulaire de l'employeur.",
  },
} as const satisfies Record<CopyRoute, { open: string; form: string }>;

function both(sentence: Sentence): { read: Sentence; prefill: Sentence } {
  return { read: sentence, prefill: sentence };
}

/** The sentence of each status, by action. */
export const FALLBACK_SENTENCES = {
  page_acted: { read: () => PAGE_REACTED_SENTENCE, prefill: () => PAGE_ACTED_SENTENCE },
  login_required: both(
    ({ host, route }) =>
      `Connexion requise sur ${siteOf(host)} : ProPulse ne se connecte jamais à ta place. ${PASTE_TAILS[route].open}`,
  ),
  account_required: both(
    ({ host, route }) =>
      `Création de compte demandée sur ${siteOf(host)} : ProPulse n'en crée jamais. ${PASTE_TAILS[route].open}`,
  ),
  captcha: both(
    ({ host, route }) =>
      `Vérification CAPTCHA sur ${siteOf(host)} : ProPulse n'y répond jamais. ${PASTE_TAILS[route].open}`,
  ),
  job_board_refused: both(
    ({ refusedAs, route }) =>
      `${refusedAs ?? "Ce site d'emploi"} : jamais automatisé. ${PASTE_TAILS[route].form}`,
  ),
  host_refused: both(
    ({ host, route }) =>
      `${siteOf(host)} n'est pas un formulaire employeur connu : rien n'a été ouvert. ${PASTE_TAILS[route].form}`,
  ),
  form_in_frame: {
    read: ({ route }) => `Le formulaire est dans un cadre d'une autre page : non lu. ${PASTE_TAILS[route].open}`,
    prefill: ({ route }) =>
      `Le formulaire est dans un cadre d'une autre page : non rempli. ${PASTE_TAILS[route].open}`,
  },
  no_form: both(({ route }) => `Aucun formulaire trouvé sur la page. ${PASTE_TAILS[route].open}`),
  driver_unavailable: both(() => "Navigateur ProPulse indisponible."),
  driver_busy: both(() => "Une fenêtre ProPulse est déjà ouverte : ferme-la, puis réessaie."),
  window_closed: both(() => "Fenêtre fermée avant la fin."),
  deadline: both(() => "Délai dépassé."),
  navigation_failed: both(() => "Page injoignable."),
  failed: both(() => "Échec inattendu."),
} as const satisfies Record<FallbackStatus, { read: Sentence; prefill: Sentence }>;

/** The status in words, for the banner's visible heading. */
export const STATUS_WORDS = {
  page_acted: "la page a agi d'elle-même",
  login_required: "connexion requise",
  account_required: "création de compte requise",
  captcha: "CAPTCHA affiché",
  job_board_refused: "site d'emploi refusé",
  host_refused: "hôte refusé",
  form_in_frame: "formulaire dans un cadre",
  no_form: "aucun formulaire",
  driver_unavailable: "navigateur indisponible",
  driver_busy: "fenêtre déjà ouverte",
  window_closed: "fenêtre fermée",
  deadline: "délai dépassé",
  navigation_failed: "page injoignable",
  failed: "échec inattendu",
} as const satisfies Record<FallbackStatus, string>;

/** The banner's heading: the action, then the status in words. */
export function bannerName(action: DriverAction, status: FallbackStatus): string {
  const what = action === "read" ? "Lecture du formulaire" : "Pré-remplissage";
  return `${what} : ${STATUS_WORDS[status]}`;
}

/** When a stored stop happened, and from which version: `Le 2026-10-05 · version 2`. */
export function storedStamp(day: string, version: number): string {
  return `Le ${day} · version ${version}`;
}

/** One piece of a remedy: words, or a command or variable shown as code. */
export type RemedyPart = { readonly text: string } | { readonly code: string };

/** What resolves a `driver_unavailable`, by the server's closed code. */
export const REMEDIES = {
  browser_missing: [{ text: "Installe Microsoft Edge ou Google Chrome." }],
  channel_invalid: [
    { text: "Corrige " },
    { code: "PROPULSE_BROWSER_CHANNEL" },
    { text: " : " },
    { code: "msedge" },
    { text: " ou " },
    { code: "chrome" },
    { text: "." },
  ],
  companion_down: [{ text: "Démarre ProPulse avec " }, { code: "uv run python -m companion start" }, { text: "." }],
} as const satisfies Record<RemedyCode, readonly RemedyPart[]>;

/** A remedy as plain text. */
export function remedyText(parts: readonly RemedyPart[]): string {
  return parts.map((part) => ("code" in part ? part.code : part.text)).join("");
}

/** A `driver_unavailable` without a known code: the generic next step. */
export const NO_REMEDY = "Vérifie que ProPulse et son navigateur tournent, puis réessaie.";

/** What the wall check saw, in words. */
export const WALL_WORDS = {
  challenge_frame: "défi CAPTCHA visible",
  challenge_widget: "défi CAPTCHA visible",
  challenge_interstitial: "page de vérification avant le site",
  captcha_on_submit: "CAPTCHA à l'envoi",
  password_field: "mot de passe demandé", // pragma: allowlist secret
  new_password_field: "nouveau mot de passe demandé", // pragma: allowlist secret
  account_control: "bouton de création de compte",
  account_words: "création de compte proposée",
  sign_in_control: "bouton de connexion",
  identifier_first: "identifiant demandé d'abord",
  identity_provider: "page d'un fournisseur de connexion",
  login_path: "adresse de page de connexion",
} as const satisfies Record<WallMarker, string>;

/** The wall markers in words, each once: `Vu sur la page : mot de passe demandé.` */
export function wallLine(markers: readonly WallMarker[]): string | null {
  const words = [...new Set(markers.map((marker) => WALL_WORDS[marker]))];
  return words.length === 0 ? null : `Vu sur la page : ${words.join(", ")}.`;
}

/** The heading of what the page did during a fill, so Bruno knows what to check. */
export const PAGE_ACTIONS_HEADING = "Ce que la page a fait";

/** One thing the page did: its kind, its method and its host, never a body. */
export function pageActionLine(kind: "request" | "navigation" | "popup", method: string | null, host: string): string {
  const where = host === "" ? "une autre page" : host;
  if (kind === "request") return `requête ${method ?? "inconnue"} vers ${where}`;
  if (kind === "navigation") return `navigation vers ${where}`;
  return `fenêtre ouverte vers ${where}`;
}

/** Added when a pre-fill typed fields before it stopped. */
export function typedBeforeStop(count: number): string {
  return count === 1 ? "1 champ déjà saisi : relis-le." : `${count} champs déjà saisis : relis-les.`;
}

/** A failure the browser did not report: what the window holds is unknown. */
export const UNKNOWN_TYPED = "Le navigateur n'a pas dit quels champs il a saisis : vérifie la fenêtre si elle est ouverte.";

/** The banner's affordances. */
export const RETRY_ACTION = "Réessayer";
export const OPEN_PAGE_ACTION = "Ouvrir la page dans mon navigateur";
export const COPY_PACKAGE_ACTION = "Copier le paquet";
export const COPY_PACKAGE_COPIED = "Paquet copié";
export const ACKNOWLEDGE_ACTION = "J'ai vérifié sur le site de l'employeur";
export const ACKNOWLEDGING = "Enregistrement…";

/** An acknowledgement the app could not record. @errorBanner */
export function acknowledgeFailed(reason: string): string {
  return `Vérification non enregistrée : ${reason}`;
}

/** The notice over the empty fields, by what the fill did; every field is listed under it. */
export function partialNotice(count: number): string {
  return count === 1
    ? "Pré-rempli en partie : 1 champ laissé vide. Complète-le sur la page avant d'envoyer."
    : `Pré-rempli en partie : ${count} champs laissés vides. Complète-les sur la page avant d'envoyer.`;
}

export function noneTypedNotice(count: number): string {
  return count === 1
    ? "Aucun champ saisi : 1 champ à remplir sur la page."
    : `Aucun champ saisi : ${count} champs à remplir sur la page.`;
}

export function unknownTypedNotice(count: number): string {
  return count === 1
    ? "1 champ à vérifier dans la fenêtre : le navigateur n'a pas dit ce qu'il a saisi."
    : `${count} champs à vérifier dans la fenêtre : le navigateur n'a pas dit ce qu'il a saisi.`;
}

export function pageActedNotice(count: number): string {
  return count === 1
    ? "Vérifie d'abord sur le site de l'employeur ce que la page a envoyé. 1 champ restait vide :"
    : `Vérifie d'abord sur le site de l'employeur ce que la page a envoyé. ${count} champs restaient vides :`;
}

/** The groups of empty fields, and the reason of a field never reached or not reported. */
export const UNREACHED_GROUP = "Non atteints";
export const UNKNOWN_GROUP = "À vérifier";
export const DECLINED_GROUP = "Refusés par le navigateur";
export const SKIPPED_GROUP = "Laissés vides";
export const UNREACHED_REASON = "pas atteint avant l'arrêt";
export const UNKNOWN_REASON = "à vérifier dans la fenêtre";

/** A pre-fill refused because the list was read again after the freeze. */
export const FORM_CHANGED_AGAIN = "La liste a été relue depuis le gel : réessaie.";
