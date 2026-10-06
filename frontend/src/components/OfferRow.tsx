import { forwardRef } from "react";

import type { OfferSummary, ScoreBand } from "../api/offers";
import {
  AGING_TAG,
  AUTO_CONFIRMED_TAG,
  AUTO_REVIEW_TAGS,
  DREAM_TAG,
  fileNumber,
  INSUFFICIENT_TEXT_TAG,
  PAUSED_CAPTION,
  PAUSED_MARK,
  rowName,
  SCORE_CAPTION,
  SEP,
  sourceLabel,
  TO_CONFIRM_TAG,
  UNSCORED_MARK,
} from "../copy/offers";

/** The score's colour, from the server's band only (AD-17): no threshold here. */
export const BAND_CLASSES = {
  high: "text-score-high",
  mid: "text-score-mid",
  low: "text-score-low",
} as const satisfies Record<ScoreBand, string>;

interface OfferRowProps {
  offer: OfferSummary;
  selected: boolean;
  active: boolean;
  onPick: () => void;
}

function metaParts(offer: OfferSummary): string[] {
  return [
    offer.location ?? null,
    sourceLabel(offer.source),
    offer.is_dream ? DREAM_TAG : null,
    offer.is_aging ? AGING_TAG : null,
  ].filter((part): part is string => part !== null && part !== "");
}

/**
 * One case file in the rail: the serial tab (file number over age), the company, the role, the
 * meta line, and the score in its band's colour. States are drawn by `app.css`: hover,
 * selected (`aria-selected`, a 3px accent marker drawn by `::before`), aging (`data-aging`);
 * keyboard focus is the global outline. The row holds no control of its own. A `fetched` Offer
 * (story 8.4b) carries a mono pill, `to confirm`, at the end of its meta line: text, never colour
 * alone, and named in the row's accessible name; it goes once the posting is confirmed. An Offer
 * with too little text to score (quick fix QF-2) shows the tag `texte insuffisant` in its score
 * cell instead of a numeral, the paused mark or `—`: bordered mono text on one line, right-aligned
 * like the numerals, marked `lang="fr"`, never colour alone, and its accessible name says it; a
 * stale Score is ignored here too. A `fetched` one shows `to confirm` instead of the tag. An
 * Offer whose clear match confirmed itself automatically (story 9.3) reads like a confirmed one, with
 * a small `confirmée automatiquement` tag at the end of its meta line, marked `lang="fr"` and
 * named in its accessible name. An Offer an automatic job generated (story 9.4) carries the
 * server's tag at the end of its meta line, `prête à relire` or `génération échouée`: text, never
 * colour alone, marked `lang="fr"` and named in its accessible name.
 */
export const OfferRow = forwardRef<HTMLDivElement, OfferRowProps>(function OfferRow(
  { offer, selected, active, onPick },
  ref,
) {
  const toConfirm = offer.hydration === "fetched";
  const autoConfirmed = offer.auto_confirmed === true;
  const autoReview = offer.auto_review ?? null;
  // A posting to confirm is shown as such: the thin-text tag gives way to `to confirm`.
  const thin = offer.insufficient_text && !toConfirm;
  const score = thin ? null : (offer.score ?? null);
  const band = thin ? null : (offer.score_band ?? null);
  // A scored Offer, or one too thin to score, is never shown as paused.
  const paused = score === null && !thin ? (offer.paused ?? null) : null;
  const parts = metaParts(offer);
  return (
    <div
      ref={ref}
      role="option"
      id={`offer-${offer.display_no}`}
      aria-selected={selected}
      aria-label={rowName({
        displayNo: offer.display_no,
        company: offer.company,
        title: offer.title,
        ageLabel: offer.age_label,
        score,
        paused,
        isDream: offer.is_dream,
        isAging: offer.is_aging,
        toConfirm,
        insufficientText: thin,
        autoConfirmed,
        autoReview,
      })}
      tabIndex={active ? 0 : -1}
      data-aging={offer.is_aging ? "" : undefined}
      data-dream={offer.is_dream ? "" : undefined}
      onClick={onPick}
      className="offer-row grid cursor-pointer grid-cols-[var(--spacing-tab)_1fr_auto] border-b border-rule-faint py-row-y pr-5 pl-2"
    >
      <div
        data-part="tab"
        className={`pt-1 pr-2 text-right font-mono text-data-tag ${
          offer.is_dream ? "text-accent-signal" : "text-text-annotation"
        }`}
      >
        <span className="block">{fileNumber(offer.display_no)}</span>
        <span className="block">{offer.age_label}</span>
      </div>
      <div className="min-w-0">
        <div className="font-serif text-card-title text-text-primary">{offer.company}</div>
        <div className="font-serif text-card-employer text-text-secondary italic">
          {offer.title}
        </div>
        <div data-part="meta" className="mt-1 font-mono text-row-meta text-text-annotation">
          {parts.map((part, index) => (
            <span key={`${index}-${part}`}>
              {index > 0 ? <span className="text-text-muted"> {SEP} </span> : null}
              {part}
            </span>
          ))}
          {toConfirm ? (
            <span
              data-part="to-confirm"
              className="ml-2 inline-block border border-rule px-1 font-mono text-row-meta text-text-primary"
            >
              {TO_CONFIRM_TAG}
            </span>
          ) : null}
          {autoConfirmed ? (
            <span
              data-part="auto-confirmed"
              lang="fr"
              className="ml-2 inline-block border border-rule px-1 font-mono text-row-meta text-text-annotation"
            >
              {AUTO_CONFIRMED_TAG}
            </span>
          ) : null}
          {autoReview === null ? null : (
            <span
              data-part="auto-review"
              data-auto-review={autoReview}
              lang="fr"
              className="ml-2 inline-block border border-rule px-1 font-mono text-row-meta text-text-primary"
            >
              {AUTO_REVIEW_TAGS[autoReview]}
            </span>
          )}
        </div>
      </div>
      <div
        data-part="score"
        data-band={band ?? undefined}
        data-paused={paused === null ? undefined : paused.reason}
        data-insufficient-text={thin ? "" : undefined}
        className={`text-right font-serif text-score-numeric ${
          band === null ? "text-text-annotation" : BAND_CLASSES[band]
        }`}
      >
        {thin ? (
          <span
            data-part="insufficient-text"
            lang="fr"
            className="inline-block border border-rule px-1 font-mono text-row-meta whitespace-nowrap text-text-primary"
          >
            {INSUFFICIENT_TEXT_TAG}
          </span>
        ) : (
          <>
            {score !== null ? score : paused !== null ? PAUSED_MARK : UNSCORED_MARK}
            <span className="mt-1 block font-mono text-score-caption text-text-annotation">
              {paused === null ? SCORE_CAPTION : PAUSED_CAPTION}
            </span>
          </>
        )}
      </div>
    </div>
  );
});
