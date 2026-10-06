/**
 * The morning list's copy, verbatim. Direct, senior register: no celebration, no "we", no
 * exclamation, no progress theatre.
 */
import type { AnswerLanguage, InventedClaim, ToneViolation } from "../api/answers";
import type {
  AtsType,
  AutoPause,
  AutoReview,
  FieldKind,
  GenerationReadiness,
  Hydration,
  Paused,
  PauseReason,
} from "../api/offers";
import type { CareersSource } from "../api/watcher";

export const RAIL_TITLE = "Watched offers";

/** The notice of Offers hidden as lines of a digest's layout (quick fix QF-1). */
export const CHROME_HIDDEN_LABEL = "Hidden digest lines";
export function chromeHiddenLine(count: number): string {
  const noun = count === 1 ? "line" : "lines";
  return (
    `${count} ${noun} of a job-alert digest's layout hidden, not offers. ` +
    "List them with `offer list --hidden`; show a real one again with `offer unhide N`."
  );
}
/** The detail's line on a hidden Offer, served by its deep link (quick fix QF-1). */
export function offerHiddenLine(displayNo: number): string {
  return (
    "Hidden: its title and company read like lines of a digest's layout. " +
    `Show it again with \`offer unhide ${displayNo}\`.`
  );
}
export const LISTBOX_LABEL = "Offers";
export const SEP = "·";

export function railCount(count: number): string {
  return `${count} · sorted by score`;
}

/** `№ 041`: the display number, zero-padded to three digits. */
export function fileNumber(displayNo: number): string {
  return `№ ${String(displayNo).padStart(3, "0")}`;
}

export const SCORE_CAPTION = "rel.";
export const UNSCORED_MARK = "—";
/** The score cell of an Offer the Scorer set aside: a double bar, a text glyph, not an emoji. */
export const PAUSED_MARK = "‖";
/** The caption under the paused mark, in place of `rel.`, so the mark never reads as `—`. */
export const PAUSED_CAPTION = "paused";
export const DREAM_TAG = "dream file";
export const AGING_TAG = "aging";
/** The rail's pill on an Offer whose posting was found and awaits confirmation (story 8.4b). */
export const TO_CONFIRM_TAG = "to confirm";
/** The rail's tag on an Offer whose clear match confirmed itself automatically (story 9.3). */
export const AUTO_CONFIRMED_TAG = "confirmée automatiquement";
/**
 * The rail's tag on an Offer whose CV and answers were generated overnight and wait for the
 * user's reading (story 9.4); every tag goes once the package is copied or pre-filled, the
 * Application marked submitted or the text changed, a ready one also once the drafts go stale.
 */
export const READY_TO_REVIEW_TAG = "prête à relire";
/** A flagged adaptation, or answers that could not be drafted: to read with care. */
export const READY_TO_CHECK_TAG = "prête à relire · à vérifier";
/** Answers stored, but the claim check could not read some of them. */
export const READY_UNCHECKED_TAG = "prête à relire · réponses non vérifiées";
/** Every attempt failed a blocking gate: no version was kept. */
export const NO_VERSION_KEPT_TAG = "génération sans version retenue";
/** No usable CV adaptation came out of the overnight generation. */
export const GENERATION_FAILED_TAG = "génération échouée";
/** The rail's tag of each server-derived overnight state (story 9.4). */
export const AUTO_REVIEW_TAGS = {
  ready_to_review: READY_TO_REVIEW_TAG,
  ready_to_check: READY_TO_CHECK_TAG,
  ready_unchecked_answers: READY_UNCHECKED_TAG,
  no_version_kept: NO_VERSION_KEPT_TAG,
  generation_failed: GENERATION_FAILED_TAG,
} as const satisfies Record<AutoReview, string>;
/** Each model role a generation calls, in French words, for the pause notice (story 9.4). */
export const ROLE_LABELS_FR: Readonly<Record<string, string>> = {
  CV_ADAPTER: "l'adaptation du CV",
  CLAIM_EXTRACTOR: "la vérification des affirmations",
  ANSWER_DRAFTER: "la rédaction des réponses",
  ENSEMBLE_ATS: "l'adaptateur ATS de l'Ensemble",
  ENSEMBLE_RECRUITER: "l'adaptateur recruteur de l'Ensemble",
  ENSEMBLE_BALANCED: "l'adaptateur équilibré de l'Ensemble",
  JUDGE: "le Judge de l'Ensemble",
};
/** A role in French words; an unknown one reads as the server named it. */
export function roleLabelFr(role: string): string {
  return ROLE_LABELS_FR[role] ?? role;
}
/** The notice saying once why overnight generation is paused (story 9.4). */
export const AUTO_PAUSE_LABEL = "Génération automatique en pause";
/** How to resume after a hosted-role pause. */
export const AUTO_PAUSE_RESUME =
  "Pour reprendre, route ce rôle vers un modèle local dans models.toml, ou PROPULSE_AUTO_GENERATE_HOSTED=1.";
export function autoPauseLine(pause: AutoPause): string {
  if (pause.reason === "hosted_role") {
    return (
      `Génération automatique en pause : ${roleLabelFr(pause.role)} utilise un modèle hébergé. ` +
      AUTO_PAUSE_RESUME
    );
  }
  return (
    "Génération automatique en pause : le plafond de coût du mois est atteint. Elle reprend le " +
    "mois prochain, ou dès que le plafond dépasse la dépense. Vous pouvez toujours générer un " +
    "dossier vous-même."
  );
}
/**
 * The score cell of an Offer with too little text to score (quick fix QF-2): a text tag in place
 * of the numeral, never colour alone, whatever Score an older run stored.
 */
export const INSUFFICIENT_TEXT_TAG = "texte insuffisant";
/** The relevance fact's label before the French tag, which carries its own `lang`. */
export const RELEVANCE_THIN_LABEL = "Relevance:";
/** The detail pane's next step under the tag: hydrate the Offer, by its text or its URL. */
export const INSUFFICIENT_TEXT_NEXT_STEP = "Colle l'annonce ou son URL";

/** How a source reads on screen; an unknown source reads as stored. */
export function sourceLabel(source: string): string {
  if (source === "linkedin") return "LinkedIn";
  return source;
}

export const HYDRATION_LABELS = {
  snippet_only: "snippet only",
  fetched: "posting found, to confirm",
  driven: "full text, driven",
  pasted: "full text, pasted",
} as const satisfies Record<Hydration, string>;

/** Why the Scorer set an Offer aside, from the server's reason. */
export const PAUSE_REASONS = {
  cost_cap: (day: string) => `cost cap reached, retried on ${day}, or raise the cap and restart`,
  max_failures: (day: string) => `scoring failed 3 times, retried on ${day}`,
  precondition: (day: string) => `waiting for criteria or CV, retried when they change or on ${day}`,
} as const satisfies Record<PauseReason, (day: string) => string>;

const MONTHS = [
  "January",
  "February",
  "March",
  "April",
  "May",
  "June",
  "July",
  "August",
  "September",
  "October",
  "November",
  "December",
] as const;

/**
 * `2026-10-01` → `1 October`, or `1 January 2027` when its year is not `today`'s local year; read
 * as a calendar date, no time zone involved.
 */
export function calendarDay(isoDate: string, today: Date = new Date()): string {
  const [year = "", month = "1", day = "1"] = isoDate.split("-");
  const name = `${Number(day)} ${MONTHS[Number(month) - 1] ?? month}`;
  return Number(year) === today.getFullYear() ? name : `${name} ${Number(year)}`;
}

/** Why an Offer is paused and when it is tried again: `scoring failed 3 times, retried on 1 October`. */
export function pauseReason(paused: Paused, today: Date = new Date()): string {
  return PAUSE_REASONS[paused.reason](calendarDay(paused.retry_on, today));
}

/**
 * The spoken score of a row: `Score 94 out of 100`, `not scored yet`, `texte insuffisant` for an
 * Offer with too little text to score, or, for an Offer the Scorer set aside,
 * `paused, <why>, <when>`.
 */
export function spokenScore(
  score: number | null | undefined,
  paused?: Paused | null,
  insufficientText?: boolean,
): string {
  if (insufficientText === true) return INSUFFICIENT_TEXT_TAG;
  if (score !== null && score !== undefined) return `Score ${score} out of 100`;
  return paused ? `paused, ${pauseReason(paused)}` : "not scored yet";
}

/**
 * A row's accessible name: `File № 041, <company>, <role>, seen <age>, Score N out of 100`,
 * then its tags (dream file, aging, to confirm), which the row otherwise shows only visually.
 */
export function rowName(parts: {
  displayNo: number;
  company: string;
  title: string;
  ageLabel: string;
  score: number | null | undefined;
  paused?: Paused | null;
  isDream: boolean;
  isAging: boolean;
  toConfirm?: boolean;
  insufficientText?: boolean;
  autoConfirmed?: boolean;
  autoReview?: AutoReview | null;
}): string {
  const tags = [
    parts.isDream ? DREAM_TAG : null,
    parts.isAging ? AGING_TAG : null,
    parts.toConfirm === true ? TO_CONFIRM_TAG : null,
    parts.autoConfirmed === true ? AUTO_CONFIRMED_TAG : null,
    parts.autoReview ? AUTO_REVIEW_TAGS[parts.autoReview] : null,
  ].filter((tag): tag is string => tag !== null);
  return [
    fileLine(parts.displayNo),
    parts.company,
    parts.title,
    `seen ${parts.ageLabel}`,
    spokenScore(parts.score, parts.paused, parts.insufficientText),
    ...tags,
  ].join(", ");
}

// ------------------------------------------------------------------------------ the detail
export function fileLine(displayNo: number): string {
  return `File ${fileNumber(displayNo)}`;
}

export function relevance(score: number | null | undefined, paused?: Paused | null): string {
  if (score !== null && score !== undefined) return `Relevance ${score} / 100`;
  return paused ? `Relevance paused: ${pauseReason(paused)}` : "Relevance not scored yet";
}

/** The dream button: a white or black small star, text glyphs, never an emoji. */
export const DREAM_OFF = "⭒ Dream file";
export const DREAM_ON = "⭑ Dream file";
/** The button's accessible name; `aria-pressed` states whether the Offer is filed. */
export const DREAM_BUTTON_NAME = "Dream file";
export const SECTION_RATIONALE = "Fit rationale";
export const SECTION_MATCHED = "Matched";
export const SECTION_MISSED = "Missed";
export const SECTION_SNIPPET = "Snippet";
export const SECTION_LISTING = "Listing URL";
export const SECTION_APPLY_URL = "Apply URL";
/** The small button beside a listing or apply link (story 9.1), and its one-word answers. */
export const COPY_URL = "copier";
export const URL_COPIED = "copié";
export const URL_NOT_COPIED = "échec";

/** The copy button's accessible name: `Copier https://…`. */
export function copyUrlName(url: string): string {
  return `Copier ${url}`;
}
export const NONE_LISTED = "none";

// ------------------------------------------------------------------ hydration (story 3.2)
export const SECTION_FULL_TEXT = "Full text";

/**
 * Why a snippet-only Offer shows the paste form instead of its package: the adapt refusal
 * (`OfferNotHydrated`), with the same runnable command.
 */
export function hydrateReason(displayNo: number): string {
  return (
    `Offer #${displayNo} has only a snippet: paste its full text below, or run ` +
    `uv run python -m companion offer hydrate ${displayNo}, before adapting.`
  );
}

/**
 * The paste form's reason once a rejection left no found posting (story 8.4b), in place of
 * `hydrateReason`.
 */
export function noOtherMatch(host: string): string {
  return `No other posting matched on ${host}. Paste the posting text and apply URL.`;
}

// ------------------------------------------------------ the found posting (story 8.4b)
/** The strip's line: `Found on careers.thalesgroup.com: Architecte IA · Paris`; no location, no segment. */
export function matchFound(host: string, title: string, location: string | null | undefined): string {
  const place = location === null || location === undefined || location.trim() === "" ? "" : ` ${SEP} ${location}`;
  return `Found on ${host}: ${title}${place}`;
}

export const CONFIRM_MATCH = "That's the one";
export const REJECT_MATCH = "Not this one";

// ------------------------------------------- the posting that confirmed itself (story 9.3)
/**
 * The Brief's line: `Annonce lue sur boards.greenhouse.io : Architecte IA · Paris — confirmée
 * automatiquement`; no location, no segment.
 */
export function autoMatchLine(host: string, title: string, location: string | null | undefined): string {
  const place = location === null || location === undefined || location.trim() === "" ? "" : ` ${SEP} ${location}`;
  return `Annonce lue sur ${host} : ${title}${place} — confirmée automatiquement`;
}

/** Sets the posting confirmed automatically aside: the existing rejection, then the next one. */
export const REJECT_AUTO_MATCH = "Ce n'est pas elle";

/** Asked before `Ce n'est pas elle` sets aside a posting whose package was already generated. */
export const AUTO_MATCH_DISCARD_PACKAGE = "Le dossier préparé pour cette annonce sera écarté. Continuer ?";
export const AUTO_MATCH_DISCARD_CONTINUE = "Continuer";
export const AUTO_MATCH_DISCARD_CANCEL = "Annuler";

/** @errorBanner */
export function autoMatchNotRejected(reason: string): string {
  return `Annonce non écartée : ${reason}.`;
}

/** Why the button is gone once the Application is marked submitted. */
export const AUTO_MATCH_KEPT = "Candidature marquée envoyée : l'annonce est conservée.";

/** Why generation waits on a found posting, read with the disabled button. */
export function confirmToGenerate(host: string): string {
  return `Confirm the posting found on ${host} to generate.`;
}

/** The polite status line once a found posting is confirmed. */
export const MATCH_CONFIRMED = "Posting confirmed, queued for scoring.";

/** @errorBanner */
export function matchNotConfirmed(reason: string): string {
  return `Posting not confirmed: ${reason}.`;
}

/** @errorBanner */
export function matchNotRejected(reason: string): string {
  return `Posting not set aside: ${reason}.`;
}

/** The paste's length against its limit: `1 204 / 100 000 characters`. */
export function characterCount(count: number, limit: number): string {
  const grouped = (value: number): string => String(value).replace(/\B(?=(\d{3})+(?!\d))/g, " ");
  return `${grouped(count)} / ${grouped(limit)} characters`;
}

/** The polite status line once a paste is stored. */
export const HYDRATE_STORED = "Text stored, queued for scoring.";

export const HYDRATE_TEXT_LABEL = "Full posting";
export const HYDRATE_URL_LABEL = "Apply URL, optional";
export const HYDRATE_URL_HINT =
  "Stored as given. A link on a careers site ProPulse reads is enough: leave the posting blank and it is read for you.";
export const HYDRATE_SUBMIT = "Store the text";
/** Reads the clipboard into the form, on that click only (story 9.1); nothing is stored. */
export const PASTE_POSTING = "Coller l'annonce";
/** The inline line when the clipboard cannot be read: refused, empty, or not text. */
export const CLIPBOARD_UNREADABLE = "Le presse-papiers n'a pas pu être lu : collez avec Ctrl+V.";
/** The polite line once the clipboard filled the posting field. */
export const POSTING_PASTED = "Annonce collée.";
/** The polite line once the clipboard filled the apply URL field. */
export const URL_PASTED = "URL collée dans Apply URL.";
/** Asked before a paste replaces what is already typed. */
export const REPLACE_TYPED = "Remplacer le texte saisi ?";
export const REPLACE_YES = "Oui";
export const REPLACE_NO = "Non";

/** How a job board reads in the paste notice: `LinkedIn` for `linkedin.com`. */
function boardName(board: string): string {
  return board === "linkedin.com" || board === "lnkd.in" ? "LinkedIn" : board;
}

/** A lone job-board link pasted: never an apply URL; the posting's text is what is needed. */
export function boardLinkPasted(board: string): string {
  return `Lien ${boardName(board)} : ouvre l'annonce, copie son texte, puis Coller l'annonce.`;
}

/** A clipboard text over the limit: refused whole, never cut. */
export function pasteTooLong(limit: number): string {
  const grouped = String(limit).replace(/\B(?=(\d{3})+(?!\d))/g, " ");
  return `Le texte copié dépasse ${grouped} caractères : copiez seulement l'annonce.`;
}

/** @errorBanner */
export function hydrateNotSaved(reason: string): string {
  return `Text not stored: ${reason.replace(/\.$/, "")}.`;
}

// ------------------------------------------------------------ the field list (story 3.3)
export const SECTION_FIELDS = "Fields the recruiter form expects";

/** The panel's header: `8 detected · 2 uncertain`. */
export function fieldCount(detected: number, uncertain: number): string {
  return `${detected} detected · ${uncertain} uncertain`;
}

/** Shown above the list when the apply URL's host matches no ATS; it blocks nothing. */
export const ATS_UNRECOGNISED = "Target ATS not recognised — field list may be incomplete";

/** Each ATS's name, in its own casing. */
export const ATS_NAMES = {
  greenhouse: "Greenhouse",
  lever: "Lever",
  workday: "Workday",
  smartrecruiters: "SmartRecruiters",
  ashby: "Ashby",
  personio: "Personio",
  join: "JOIN",
  unknown: "unknown",
} as const satisfies Record<AtsType, string>;

/**
 * Where the list comes from: `ATS: Greenhouse · anticipated, not read from the form`, or, for a
 * list read from the form itself (story 6.4), `ATS: Greenhouse · read from the form`.
 */
export function atsLine(ats: AtsType, observed = false): string {
  return observed
    ? `ATS: ${ATS_NAMES[ats]} · read from the form`
    : `ATS: ${ATS_NAMES[ats]} · anticipated, not read from the form`;
}

export const FIELD_KINDS = {
  identity: "identity",
  contact: "contact",
  link: "link",
  file: "file",
  open_question: "open question",
  choice: "choice",
  fact: "fact",
} as const satisfies Record<FieldKind, string>;

/** An observed field the form marks required (story 6.4). */
export const FIELD_REQUIRED = "requis";

/**
 * A field's kind and budget: `open question · up to 500 characters`, then `· requis` for a field
 * the form marks required (story 6.4).
 */
export function fieldMeta(kind: FieldKind, budget: number, required = false): string {
  const meta = `${FIELD_KINDS[kind]} · up to ${budget} characters`;
  return required ? `${meta} · ${FIELD_REQUIRED}` : meta;
}

/** The confidence of an uncertain field, read on keyboard focus of its copy action. */
export const FIELD_UNCERTAIN =
  "Uncertain: anticipated from the ATS type, and not every form of it asks for this field.";
export const FIELD_NO_VALUE = "no value yet";
export const COPY_FIELD = "Copy";

/** The copy action's accessible name: `Copy First name`. */
export function copyFieldName(label: string): string {
  return `Copy ${label}`;
}

/** @errorBanner */
export function fieldNotCopied(reason: string): string {
  return `Field not copied: ${reason}.`;
}

// ------------------------------------------------------- the generation panel (story 3.7B)
export const SECTION_PACKAGE = "Package";
export const GENERATE_PACKAGE = "Generate package";
export const GENERATE_AGAIN = "Generate again";
/** Story 9.2: redo only the answers, never the CV. */
export const REGENERATE_ANSWERS = "Régénérer les réponses";
/** Above `Régénérer les réponses` when the answers are stale; `Generate again` stays below it. */
export const ANSWERS_STALE_NOTICE =
  "Les questions ont changé : seules les réponses nouvelles ou modifiées seront rédigées, le CV adapté reste tel quel.";
/** Under `Generate again` when it is the second action: it redoes the CV too. */
export const GENERATE_AGAIN_SECONDARY = "Générer à nouveau refait aussi le CV adapté.";
/** While a `Régénérer les réponses` pressed outside the panel is being started. */
export const REGENERATE_REQUESTED = "Régénération des réponses demandée…";
/** A `Régénérer les réponses` pressed while a start or a job is already under way. */
export const REGENERATE_BUSY = "Une génération est déjà en cours : elle est suivie dans le panneau du dossier.";
/** A start that joined a full job in flight, when the answers alone were asked. */
export const JOINED_FULL = "Une génération complète est déjà en cours : le CV sera refait.";
/** A start that joined an answers-only job in flight, when a full one was asked. */
export const JOINED_ANSWERS = "Une régénération des réponses est déjà en cours : le CV ne sera pas refait.";
/**
 * The Brief's line when the start joined an overnight job in flight and asked something else
 * (forced, or another scope): the job is now the user's, and the request runs right after (9.4).
 */
export const QUEUED_AFTER = "Ta demande passera juste après la génération en cours.";

/** What an answers-only job did: `2 réponses rédigées, 5 conservées`. */
export function regeneratedAnswers(drafted: number, kept: number): string {
  const written = drafted === 1 ? "1 réponse rédigée" : `${drafted} réponses rédigées`;
  const held = kept === 1 ? "1 conservée" : `${kept} conservées`;
  return `${written}, ${held}`;
}
/** French month names, for the day a parked Score is tried again (story 9.1). */
const MOIS = [
  "janvier",
  "février",
  "mars",
  "avril",
  "mai",
  "juin",
  "juillet",
  "août",
  "septembre",
  "octobre",
  "novembre",
  "décembre",
] as const;

/** `1er novembre` from `2026-11-01`. */
export function jourFr(isoDate: string): string {
  const [, month = "1", day = "1"] = isoDate.split("-");
  const n = Number(day);
  return `${n === 1 ? "1er" : String(n)} ${MOIS[Number(month) - 1] ?? month}`;
}

/** Why a parked Score holds the generation back, in French, by the Scorer's reason (story 9.1). */
const SCORE_PARKED = {
  cost_cap: "Score en attente : plafond de coût du mois atteint",
  max_failures: "Score en attente : les modèles n'ont pas répondu après 3 essais",
  precondition:
    "Score en attente : pas de critères de score ; définissez-les avec `uv run python -m companion criteria set`",
} as const satisfies Record<PauseReason, string>;
/** While the Score is pending: the button waits, and says why. */
export const SCORE_PENDING = "Score en cours…";
export const SCORE_FAILED = "Le score a échoué ; il sera retenté au prochain passage.";
export const NO_CV_TO_GENERATE = "Aucun CV importé : importez-le d'abord.";
export const NOT_HYDRATED_TO_GENERATE = "Il manque le texte complet de l'annonce.";
export const NEEDS_POSTING_TO_GENERATE = "Colle l'annonce ou son URL pour générer.";
/** Scores the Offer now (`POST /api/offers/{ref}/score`), after a failure or a park. */
export const SCORE_NOW = "Noter maintenant";
export const SCORE_NOW_BUSY = "Score demandé…";

/** A hidden Offer's reason, with the command that shows it again. */
export function hiddenToGenerate(displayNo: number): string {
  return `Offre masquée : affichez-la avec \`uv run python -m companion offer unhide ${displayNo}\`.`;
}

/** @errorBanner */
export function scoreNotRun(reason: string): string {
  return `Score non lancé : ${reason.replace(/\.$/, "")}.`;
}

/**
 * Why `Generate package` waits, from the server's readiness; `null` when it may be pressed.
 * A parked Score names its reason and, when known, the day it is tried again.
 */
export function generationWaits(
  readiness: GenerationReadiness | null | undefined,
  displayNo: number,
): string | null {
  if (readiness === null || readiness === undefined) return null;
  switch (readiness.state) {
    case "ready":
      return null;
    case "scoring":
      return SCORE_PENDING;
    case "scoring_failed":
      return SCORE_FAILED;
    case "score_parked": {
      const reason = SCORE_PARKED[readiness.reason ?? "precondition"];
      const retry = readiness.retry_on ?? null;
      return retry === null ? `${reason}.` : `${reason} ; nouvel essai le ${jourFr(retry)}.`;
    }
    case "no_cv":
      return NO_CV_TO_GENERATE;
    case "not_hydrated":
      return NOT_HYDRATED_TO_GENERATE;
    case "needs_posting":
      return NEEDS_POSTING_TO_GENERATE;
    case "hidden":
      return hiddenToGenerate(displayNo);
  }
}

/** Whether the readiness offers `Noter maintenant`: a failed or a parked Score. */
export function canScoreNow(readiness: GenerationReadiness | null | undefined): boolean {
  return readiness?.state === "scoring_failed" || readiness?.state === "score_parked";
}

export const OPEN_PACKAGE = "Open the package";
/** The retry of a job whose stream or snapshot could not be read. */
export const FOLLOW_AGAIN = "Follow again";
/** Before the first event arrives. */
export const GENERATION_QUEUED = "Generation queued.";
/** A job already running when the pane opened, before its first event replays. */
export const GENERATION_RUNNING = "Generation running.";
/** The live line once the package is generated. */
export const PACKAGE_READY = "Package ready.";
/** A start joined a job already running, which is not forced. */
export const FORCE_IGNORED = "A generation was already running: it is followed as it is, not forced.";

/** The flags an ok CV still carries, each when non-zero: `2 tone flags`. */
export function toneFlags(count: number): string {
  return `${count} tone flag${count === 1 ? "" : "s"}`;
}

export function keywordFlags(count: number): string {
  return `${count} keyword flag${count === 1 ? "" : "s"}`;
}

/** The answers drafted to the open questions (story 3.8): `2 drafted answers`. */
export function draftedAnswers(count: number): string {
  return `${count} drafted answer${count === 1 ? "" : "s"}`;
}

/** The drafted answers that carry a tone or language flag: `1 flagged answer`. */
export function flaggedAnswers(count: number): string {
  return `${count} flagged answer${count === 1 ? "" : "s"}`;
}

/** The answers were drafted and stored, but the claim check did not read them. */
export function answersUnchecked(reason: string): string {
  return `Answers drafted, not checked for invented claims: ${reason}.`;
}

/** The drafting held back (the cost cap, for instance) while the CV is adapted. */
export function answersDegraded(reason: string): string {
  return `Answers not drafted, held back: ${reason}.`;
}

/** The drafting failed while the CV is adapted. */
export function answersFailed(reason: string): string {
  return `Answers not drafted: ${reason}.`;
}

/** @errorBanner */
export function generationNotStarted(reason: string): string {
  return `Generation not started: ${reason}.`;
}

/**
 * A job that ended degraded, the cost cap for instance.
 * @errorBanner
 */
export function generationDegraded(reason: string): string {
  return `Generation degraded: ${reason}.`;
}

/** @errorBanner */
export function generationFailed(reason: string): string {
  return `Generation failed: ${reason}.`;
}

/** @errorBanner */
export function generationNotFollowed(reason: string): string {
  return `Generation not followed: ${reason}.`;
}

/** The reason of a job that ended without one, or of a stream that closed. */
export const NO_REASON_GIVEN = "no reason given";
export const STREAM_CLOSED_REASON = "the event stream closed before the job ended";
export const STREAM_RETRIES_REASON = "the event stream keeps failing to reconnect";

/**
 * A finished job whose package link is not a package page of the app.
 * @errorBanner
 */
export const PACKAGE_NOT_LINKED =
  "Package not linked: the app answered a link that is not a package page.";

// ---------------------------------------------------------- the answers grid (story 3.8B)
export const SECTION_ANSWERS = "Open-ended answers";
/** The grid of an Offer whose form is expected to ask no open question. */
export const NO_OPEN_QUESTION = "The form is not expected to ask any open question.";
/** The sub-heading of the edits kept for fields the form no longer asks. */
export const NO_LONGER_ASKED = "No longer asked";
export const DELETE_MY_TEXT = "Delete my text";
/** Appended to the label of an answer Bruno edited. */
export const EDITED_BY_HAND = " · edited by hand";
/** A blank text is never sent: the draft stands. */
export const BLANK_NOT_SAVED = "An empty answer is not saved; the draft stays";
/** A blank text is never sent: the text stored earlier stands. */
export const BLANK_NOT_SAVED_EDIT = "An empty answer is not saved; the text stored earlier stays";
/** The polite status of a cell's save. */
export const ANSWER_SAVING = "Saving…";
export const ANSWER_SAVED = "Saved";
/** The package link's label while the answers are being saved before it opens. */
export const OPEN_PACKAGE_WAITING = "Saving the answers, then opening the package…";

/** A paste cut to the longest answer the app stores. */
export function answerCut(limit: number): string {
  return `Text cut to ${limit} characters, the most an answer holds.`;
}
export const ANSWER_STALE = "Rédigée pour une autre langue ou d'autres questions : régénérez les réponses.";
/** Story 9.2: Bruno's edit answers a question that changed since he wrote it; his text is kept. */
export const QUESTION_CHANGED = "question modifiée : relisez votre texte";
/** Leads an invented claim, quoted after it, by the reason the check gave. */
export const CLAIM_REASON_LEADS = {
  no_source: "Not in your CV: ",
  unknown_source: "Not in your CV: ",
  name_differs: "Not in your CV: ",
  numbers_differ: "Differs from your CV: ",
  not_extracted: "Not read by the check: ",
} as const satisfies Record<InventedClaim["reason"], string>;
/** A shown draft the claim check did not read (a draft from before it, or a failed check). */
export const CLAIM_NOT_CHECKED = "Not checked for invented claims";

/** The quoted sentence of an invented claim: `"I ran AWS platforms."`. */
export function quotedClaim(text: string): string {
  return `"${text}"`;
}
export const DRAFT_CHANGED = "The draft was generated again after this text was edited.";
export const USE_NEW_DRAFT = "Use the new draft";
export const REPLACE_CONFIRM = "Replace my text with the new draft?";
export const REPLACE = "Replace";
export const KEEP_MINE = "Keep mine";

/** An answer's length against its budget: `1204 / 2000`. */
export function answerLength(count: number, budget: number): string {
  return `${count} / ${budget}`;
}

/** `Over by 100 characters (limit 2000)`. */
export function overBudget(over: number, limit: number): string {
  return `Over by ${over} character${over === 1 ? "" : "s"} (limit ${limit})`;
}

/** How each tone rule reads in front of the phrase that breaks it. */
export const TONE_RULES = {
  banned_phrase: "banned phrase",
  sentence_length: "sentence length",
  em_dash: "em dash",
} as const satisfies Record<ToneViolation["rule"], string>;

/** One tone violation: `banned phrase: passionate`. */
export function toneViolation(violation: ToneViolation): string {
  return `${TONE_RULES[violation.rule]}: ${violation.phrase}`;
}

export const LANGUAGE_NAMES = {
  en: "English",
  fr: "French",
} as const satisfies Record<AnswerLanguage, string>;

/** `Written in English, not French`. */
export function languageMismatch(written: AnswerLanguage, target: AnswerLanguage): string {
  return `Written in ${LANGUAGE_NAMES[written]}, not ${LANGUAGE_NAMES[target]}`;
}

/** The accessible name of a retired answer's delete action: `Delete my text for Why us`. */
export function deleteAnswerName(label: string): string {
  return `Delete my text for ${label}`;
}

/** @errorBanner */
export function answerNotSaved(reason: string): string {
  return `Answer not saved: ${reason}.`;
}

/** @errorBanner */
export function answerNotCleared(reason: string): string {
  return `Answer not cleared: ${reason}.`;
}

/**
 * A quiet re-read of the Offer (after a generation) that failed; the pane keeps what it shows.
 * @errorBanner
 */
export function offerNotRefreshed(reason: string): string {
  return `Offer not read again: ${reason}.`;
}

/** @errorBanner */
export function answerNotCopied(reason: string): string {
  return `Answer not copied: ${reason}.`;
}

// ------------------------------------------------------------------------ errors and state
/** @errorBanner */
export function offersNotLoaded(reason: string): string {
  return `Offers not loaded: ${reason}.`;
}

/** @errorBanner */
export function offerNotLoaded(reason: string): string {
  return `Offer not loaded: ${reason}.`;
}

/** @errorBanner */
export function dreamNotSaved(reason: string): string {
  return `Dream file not saved: ${reason}.`;
}

export const RUN_WATCHER = "RUN WATCHER";
export const RUN_WATCHER_NAME = "Run the Watcher now";

/** @errorBanner */
export function watcherNotRun(reason: string): string {
  return `Watcher not run: ${reason}.`;
}

/**
 * A run that finished but not `ok`: its remedy.
 * @errorBanner
 */
export function watcherRemedy(remedy: string): string {
  return `Watcher: ${remedy}.`;
}

/**
 * A run that finished but not `ok`, and named no remedy.
 * @errorBanner
 */
export function watcherEnded(status: string): string {
  return `Watcher: the run ended ${status}; check the app's output.`;
}

/** The polite status line of a manual run. */
export const WATCHER_RUNNING = "Watcher running…";
export const WATCHER_FINISHED = "Watcher finished.";

export const EMPTY_QUEUE = "No fresh Offers this morning. Watcher runs at 6am and 6pm.";

export function lastRun(when: string | null): string {
  return `Last run: ${when ?? "never"}`;
}

/** The careers notice's label: a site whose reader no longer reads it (story 8.5). */
export const CAREERS_NOTICE_LABEL = "Careers sites changed";

/** Each careers source in plain words (story 8.5). */
export const CAREERS_SOURCE_WORDS = {
  sitemap: "sitemap",
  board: "job board API",
  cxs: "Workday search",
  detail: "posting pages",
} as const satisfies Record<CareersSource, string>;

/** Each named cause in plain words; a cause not listed reads as `an unexpected answer`. */
export const CAREERS_CAUSE_WORDS: Readonly<Record<string, string>> = {
  no_posting_urls: "no posting links found",
  wrong_shape: "answer in an unexpected shape",
  no_parsed_postings: "postings listed, none readable",
  posting_unparseable: "posting pages no longer readable",
  invalid_xml: "sitemap no longer valid XML",
  not_a_sitemap: "no longer a sitemap",
  invalid_json: "answer no longer valid JSON",
  no_sitemap_in_robots: "no sitemap listed in its robots.txt",
  robots_unavailable: "its robots.txt could not be read",
  robots_crawl_delay_too_long: "its robots.txt asks for too long a crawl delay",
};
const UNKNOWN_CAUSE = "an unexpected answer";

/**
 * One employer's careers source found changed, since the day its streak began, and what it
 * means for its Offers: the Workday search falls back to the sitemap; any other source needs
 * a paste.
 */
export function careersChanged(
  entry: { employer: string; source: CareersSource; cause: string; since: string },
  today: Date = new Date(),
): string {
  const cause = CAREERS_CAUSE_WORDS[entry.cause] ?? UNKNOWN_CAUSE;
  const day = calendarDay(entry.since.slice(0, 10), today);
  const head = `Careers site changed: ${entry.employer}, ${CAREERS_SOURCE_WORDS[entry.source]} (${cause}) since ${day}.`;
  return entry.source === "cxs"
    ? `${head} Offers still resolve through the sitemap, with fewer postings.`
    : `${head} Its offers need a paste until the reader is fixed.`;
}
