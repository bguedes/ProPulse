import { forwardRef } from "react";

import type { OfferSummary, ScoreBand } from "../api/offers";
import {
  AGING_TAG,
  DREAM_TAG,
  fileNumber,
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
 * alone, and named in the row's accessible name; it goes once the posting is confirmed.
 */
export const OfferRow = forwardRef<HTMLDivElement, OfferRowProps>(function OfferRow(
  { offer, selected, active, onPick },
  ref,
) {
  const score = offer.score ?? null;
  const band = offer.score_band ?? null;
  // A scored Offer is never shown as paused, whatever the payload says.
  const paused = score === null ? (offer.paused ?? null) : null;
  const parts = metaParts(offer);
  const toConfirm = offer.hydration === "fetched";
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
        </div>
      </div>
      <div
        data-part="score"
        data-band={band ?? undefined}
        data-paused={paused === null ? undefined : paused.reason}
        className={`text-right font-serif text-score-numeric ${
          band === null ? "text-text-annotation" : BAND_CLASSES[band]
        }`}
      >
        {score !== null ? score : paused !== null ? PAUSED_MARK : UNSCORED_MARK}
        <span className="mt-1 block font-mono text-score-caption text-text-annotation">
          {paused === null ? SCORE_CAPTION : PAUSED_CAPTION}
        </span>
      </div>
    </div>
  );
});
