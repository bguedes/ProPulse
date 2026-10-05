/**
 * The Application Brief's copy (story 3.9B), verbatim. Direct, senior register: no celebration,
 * no "we", no exclamation, no progress theatre.
 */
import type { AnswerLanguage } from "../api/answers";
import type { AdaptationSource, ModelMarker } from "../api/brief";
import type { AtsTarget } from "../api/offers";
import { ATS_NAMES, fileLine, LANGUAGE_NAMES, SECTION_ANSWERS, SECTION_FIELDS } from "./offers";

export { SECTION_ANSWERS, SECTION_FIELDS };

/** The file line of the header: `Application Brief · File № 041`. */
export function briefFileLine(displayNo: number): string {
  return `Application Brief · ${fileLine(displayNo)}`;
}

/** The stamp, shown only when the package is complete. */
export const STAMP = "HUMAN · IN · LOOP";

/** The target ATS in the facts row: `ATS: Greenhouse`, or `ATS: unrecognised`. */
export function targetAts(target: AtsTarget): string {
  return `ATS: ${target.recognised ? ATS_NAMES[target.ats] : "unrecognised"}`;
}

/** The adaptation mode in the facts row: the baseline's, or the Ensemble's (story 4.3b). */
export const BASELINE_ADAPTATION = "baseline adaptation";
export const ENSEMBLE_ADAPTATION = "Ensemble adaptation";

/** The facts row's adaptation mode, by the CV's source; the baseline's without a CV. */
export function adaptationMode(source: AdaptationSource | null | undefined): string {
  return source === "ensemble" ? ENSEMBLE_ADAPTATION : BASELINE_ADAPTATION;
}

// ------------------------------------------------------------------ the section names
export const SECTION_FIT = "Fit rationale";
export const SECTION_CV = "Adapted CV · excerpt";

// ------------------------------------------------------------------ the margin annotations
export const MARGIN_MODEL = "model";
export const MARGIN_LISTING = "listing";
export const MARGIN_APPLY = "apply";
export const MODEL_NOT_RECORDED = "model not recorded";

/** `<model> · <provider> · local|hosted`, or `model not recorded` without a ledger row. */
export function modelMarker(marker: ModelMarker | null | undefined): string {
  if (marker === null || marker === undefined) return MODEL_NOT_RECORDED;
  return `${marker.model} · ${marker.provider} · ${marker.locality}`;
}

// ------------------------------------------------------------------ the fit rationale
/** The score line: `Score 94 / 100 · high`. */
export function scoreLine(score: number, band: string): string {
  return `Score ${score} / 100 · ${band}`;
}

export const MATCHED = "Matched";
export const MISSED = "Missed";
export const NOT_SCORED = "Not scored yet: the Scorer has not rated this Offer.";

// ------------------------------------------------------------------ the adapted CV
/** The tab strip of the CV card, naming its source: the baseline's. */
export const CV_TAB = "baseline · adapted";
/** The tab strip of an Ensemble winner's card (story 4.3b). */
export const CV_TAB_ENSEMBLE = "Ensemble · adapted";
/** The tab strip of the candidate Bruno chose over the Judge's pick (story 4.5). */
export const CV_TAB_CHOSEN = "Ensemble · your choice";

/**
 * Bruno's part in an Ensemble CV (story 4.5): `overridden` over the Judge's winner, `unjudged`
 * when the Judge gave no pick, `null` when it is the Judge's own.
 */
export type CvChoice = "overridden" | "unjudged" | null;

/** The CV card's tab strip, by its source and Bruno's part in it. */
export function cvTab(source: AdaptationSource = "baseline", choice: CvChoice = null): string {
  if (source !== "ensemble") return CV_TAB;
  return choice === null ? CV_TAB_ENSEMBLE : CV_TAB_CHOSEN;
}

/**
 * The caption under the card: `Adapted for: <title> at <company> · baseline adaptation, ...`,
 * `... · Ensemble winner, picked by the Judge` for an Ensemble winner, `... · Ensemble
 * candidate, your choice over the Judge's pick` for the one Bruno chose over it, or `... ·
 * Ensemble candidate, your choice` for the one he chose when the Judge gave no pick (story 4.5).
 */
export function adaptedFor(
  title: string,
  company: string,
  source: AdaptationSource = "baseline",
  choice: CvChoice = null,
): string {
  if (source === "ensemble" && choice === "overridden") {
    return `Adapted for: ${title} at ${company} · Ensemble candidate, your choice over the Judge's pick`;
  }
  if (source === "ensemble" && choice === "unjudged") {
    return `Adapted for: ${title} at ${company} · Ensemble candidate, your choice`;
  }
  if (source === "ensemble") return `Adapted for: ${title} at ${company} · Ensemble winner, picked by the Judge`;
  return `Adapted for: ${title} at ${company} · baseline adaptation, no Judge weighting yet`;
}

/** The notice's accessible name, over a baseline the Ensemble fell back to. */
export const ENSEMBLE_FALLBACK_LABEL = "Ensemble fallback";

/**
 * Why the CV is the baseline although the Ensemble ran (story 4.3b): its reason, verbatim from
 * the server (statuses, adapters, gates and error types only). A transient reason (the cost cap,
 * a run in progress, a model unavailable, the store) already ends with "re-run generation with
 * force to try the Ensemble again".
 */
export function ensembleFallback(reason: string): string {
  return `The Ensemble gave no usable winner (${reason}); this is the baseline adaptation.`;
}

/** The tone and keyword flag counts: `2 tone flags · 1 keyword flag`. */
export function cvFlags(tone: number, keywords: number): string {
  const plural = (count: number, noun: string): string =>
    `${count} ${noun}${count === 1 ? "" : "s"}`;
  return `${plural(tone, "tone flag")} · ${plural(keywords, "keyword flag")}`;
}

/** `Structure: 5/6 standard checks`. */
export function structureLine(passed: number, checks: number): string {
  return `Structure: ${passed}/${checks} standard checks`;
}

export const NO_ADAPTATION = "No adapted CV yet: generate the package to write one.";

/** The package page's headings for what an ok CV still carries (`propulse/api/package_page.py`). */
export const TONE_FLAGS_HEADING = "Tone flags";
export const MISSING_KEYWORDS_HEADING = "Missing keywords";
export const STRUCTURE_FAILED = "Failed:";

/** The standard structure checks by code, as the package page names them (`CHECK_LABELS`). */
export const CHECK_LABELS: Readonly<Record<string, string>> = {
  header_name: "a name in the header",
  summary: "a summary",
  experience: "at least one experience entry",
  entry_fields: "every experience entry has a role, an employer and a period",
  entry_bullets: "every experience entry has at least one bullet",
  credentials: "an education or certifications section",
  languages: "a languages section",
};

/** A failed check's label; a code this client does not know reads as given. */
export function checkLabel(code: string): string {
  return Object.hasOwn(CHECK_LABELS, code) ? (CHECK_LABELS[code] ?? code) : code;
}

/**
 * A rejected adaptation: the gates it failed, named. `claims` when the claim gate failed (with
 * its fabrication and drop counts), `language` when it came out in another language.
 * @errorBanner
 */
export function cvRejected(failed: readonly string[]): string {
  if (failed.length === 0) return "Adapted CV rejected: no check was named. The package page says why.";
  return `Adapted CV rejected: ${failed.join("; ")}. The package page quotes them.`;
}

/** The claim gate's part of a rejection: `claim check (2 invented, 1 dropped)`. */
export function claimCheckFailed(findings: number, drops: number): string {
  return `claim check (${findings} invented, ${drops} dropped)`;
}

/** The language gate's part of a rejection: `language check (written in French)`. */
export function languageCheckFailed(detected: AnswerLanguage): string {
  return `language check (written in ${LANGUAGE_NAMES[detected]})`;
}

// ------------------------------------------------------------------ the answers
/** The answers section before any draft or edit. */
export const NO_ANSWERS_YET = "No answers drafted yet: generate the package to draft them.";
/** A copied answer whose text is empty. */
export const NO_TEXT_YET = "(no text yet)";

// ------------------------------------------------------------------ copy, and errors
export const COPY_SECTION = "Copy section";

/** The copy action's accessible name: `Copy section Fit rationale`. */
export function copySectionName(section: string): string {
  return `Copy section ${section}`;
}

/** The first line of a copied section: `--- Fit rationale ---`. */
export function sectionMarker(section: string): string {
  return `--- ${section} ---`;
}

/** @errorBanner */
export function sectionNotCopied(reason: string): string {
  return `Section not copied: ${reason}.`;
}

/** While the first read of the Brief is in flight. */
export const BRIEF_LOADING = "Reading the Application Brief…";

/** @errorBanner */
export function briefNotLoaded(reason: string): string {
  return `Application Brief not loaded: ${reason}.`;
}

// ------------------------------------------------------------------ Copy Package (story 3.10B)
/** The footer's primary action, a glossary term. */
export const COPY_PACKAGE = "Copy Package";
/** The button's label for 2 s after the block reached the clipboard. */
export const COPY_PACKAGE_DONE = "Copied";

/** The footer's package version: `v3`. */
export function packageVersion(version: number): string {
  return `v${version}`;
}

/**
 * The server did not freeze the package (not adapted, the export or the store failed).
 * @errorBanner
 */
export function packageNotCopied(reason: string): string {
  return `Package not copied: ${reason}.`;
}

/**
 * Copy Package or a pre-fill refused `answers_stale` (story 9.2): the remedy is
 * `Régénérer les réponses`, which redoes the answers only. @errorBanner
 */
export const ANSWERS_STALE_REFUSAL =
  "Les réponses ne correspondent plus aux questions du formulaire : régénérez-les, le CV adapté reste tel quel.";

/**
 * The package froze, but the clipboard refused the block.
 * @errorBanner
 */
export function packageFrozenNotCopied(version: number, reason: string): string {
  return `Package ${packageVersion(version)} frozen, but not copied to the clipboard: ${reason}.`;
}

// ------------------------------------------------------------------ Mark as submitted (story 3.11)
/** The footer's ghost action: Bruno records that he submitted the Application himself. */
export const MARK_SUBMITTED = "Mark as submitted";
/** The same button for 3 s after a first press: a second press records it. */
export const CONFIRM_SUBMITTED = "Confirm submitted";

/** The footer once the Application is marked: `Submitted · v2 · 30 September`. */
export function submittedLine(version: number, day: string): string {
  return `Submitted · ${packageVersion(version)} · ${day}`;
}

/**
 * The server did not record the mark (no package frozen yet, the version sent is not the latest
 * frozen one, already submitted, the store failed).
 * @errorBanner
 */
export function applicationNotMarked(reason: string): string {
  return `Application not marked as submitted: ${reason}.`;
}
