/**
 * The app-side microcopy denylist (EXPERIENCE.md, Voice and Tone): the rules every string the
 * app speaks to Bruno must pass. It governs the app's own copy only; the recruiter-facing tone
 * gate (FR-5, story 3.6) is a separate contract, and nothing here is shared with it.
 *
 * A test scans every string literal and template text in `src/copy/*.ts` against these rules.
 * Error-banner copy (a declaration whose doc comment carries `@errorBanner`) may end with a
 * single `!`; no other copy may carry one.
 */

/** The doc-comment tag that marks a declaration as error-banner copy. */
export const ERROR_BANNER_TAG = "@errorBanner";

/** The PRD glossary, verbatim. A multi-word term never appears in another casing. */
export const GLOSSARY = [
  "Offer",
  "Application",
  "Application Package",
  "Application Brief",
  "Ensemble",
  "Judge",
  "Copy Package",
  "Watcher",
  "Scorer",
  "ATS",
] as const;

/** Celebration, which the app never performs. */
export const CELEBRATION = ["congrats", "congratulations", "way to go", "nice!"] as const;

/** Progress theatre, which the app never performs. */
export const PROGRESS_THEATRE = ["hang tight", "almost there", "working my magic"] as const;

/** Hype vocabulary, carried over from the FR-5 recruiter-facing denylist. */
export const HYPE_WORDS = ["passionate", "rockstar", "dynamic", "results-driven", "synergy"] as const;

export interface CopyRule {
  id: string;
  /** Whether `text` breaks the rule; `errorBanner` is true for error-banner copy. */
  breaks: (text: string, errorBanner: boolean) => boolean;
}

/** `we`, `our`, `ours` or `us` as a word; `US` in capitals is the country, not a pronoun. */
const PRONOUN = /\b(?:we|our|ours|us)\b/gi;

function hasPronoun(text: string): boolean {
  return [...text.matchAll(PRONOUN)].some((match) => match[0] !== "US");
}

/** `!` is allowed only once, ending error-banner copy. */
function badExclamation(text: string, errorBanner: boolean): boolean {
  const count = [...text].filter((char) => char === "!").length;
  if (count === 0) return false;
  return !(errorBanner && count === 1 && text.trimEnd().endsWith("!"));
}

function escaped(term: string): string {
  return term.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
}

function containsPhrase(text: string, phrase: string): boolean {
  return new RegExp(`(?:^|[^\\p{L}])${escaped(phrase)}(?:$|[^\\p{L}])`, "iu").test(text);
}

/** A multi-word glossary term in any casing but its own. */
function miscasedTerm(text: string): boolean {
  return GLOSSARY.filter((term) => term.includes(" ")).some((term) =>
    [...text.matchAll(new RegExp(escaped(term), "gi"))].some((match) => match[0] !== term),
  );
}

export const COPY_RULES: readonly CopyRule[] = [
  { id: "first-person-plural", breaks: (text) => hasPronoun(text) },
  { id: "lets", breaks: (text) => /\blet['’]s\b/i.test(text) },
  { id: "emoji", breaks: (text) => /\p{Extended_Pictographic}/u.test(text) },
  { id: "exclamation", breaks: badExclamation },
  {
    id: "celebration",
    breaks: (text) => CELEBRATION.some((phrase) => containsPhrase(text, phrase)),
  },
  {
    id: "progress-theatre",
    breaks: (text) => PROGRESS_THEATRE.some((phrase) => containsPhrase(text, phrase)),
  },
  { id: "hype", breaks: (text) => HYPE_WORDS.some((word) => containsPhrase(text, word)) },
  { id: "glossary-casing", breaks: (text) => miscasedTerm(text) },
];

/** The ids of the rules `text` breaks; empty when it passes. */
export function copyViolations(text: string, errorBanner = false): string[] {
  return COPY_RULES.filter((rule) => rule.breaks(text, errorBanner)).map((rule) => rule.id);
}
