import type { ReactNode } from "react";

import type { OfferDetail as Offer } from "../api/offers";
import {
  DREAM_BUTTON_NAME,
  DREAM_OFF,
  DREAM_ON,
  fileLine,
  HYDRATION_LABELS,
  NONE_LISTED,
  relevance,
  SECTION_LISTING,
  SECTION_MATCHED,
  SECTION_MISSED,
  SECTION_RATIONALE,
  SECTION_SNIPPET,
  SEP,
  sourceLabel,
} from "../copy/offers";
import { InlineErrorBanner } from "./InlineErrorBanner";

interface OfferDetailProps {
  offer: Offer | null;
  error: string | null;
  dreamError: string | null;
  onToggleDream: () => void;
  /** Read the Offer again, after a failed read. */
  onReload: () => void;
}

function Section({ label, children }: { label: string; children: ReactNode }) {
  return (
    <section className="mt-5 max-w-[var(--spacing-measure)]">
      <h3 className="font-mono text-section-label text-text-annotation uppercase">{label}</h3>
      <div className="mt-2 font-serif text-body-prose text-text-primary">{children}</div>
    </section>
  );
}

function keywords(list: readonly string[] | null | undefined): string {
  return list === null || list === undefined || list.length === 0 ? NONE_LISTED : list.join(", ");
}

/**
 * The selected Offer in the main pane (2.6 subset of the dossier): the file line, the title,
 * the company and location, a facts row (relevance, source, hydration, the dream button), then
 * the rationale, the matched and missed keywords, the snippet, and the listing URL as plain
 * selectable text: nothing here opens a browser or starts a generation. A failed read is an
 * error banner that reads it again; a failed dream save, one that toggles it again.
 */
export function OfferDetail({
  offer,
  error,
  dreamError,
  onToggleDream,
  onReload,
}: OfferDetailProps) {
  if (offer === null) {
    return error === null ? null : (
      <div className="px-6 pt-5">
        <InlineErrorBanner message={error} onRetry={onReload} />
      </div>
    );
  }
  const sub = [offer.company, offer.location ?? null].filter(
    (part): part is string => part !== null && part !== "",
  );
  const scored = offer.score !== null && offer.score !== undefined;
  return (
    <article aria-labelledby="offer-title" className="px-6 pt-5 pb-6">
      <header className="mb-4 border-b border-rule pb-3">
        <p className="font-mono text-row-meta text-text-annotation">{fileLine(offer.display_no)}</p>
        <h2 id="offer-title" className="mt-1 font-serif text-dossier-title text-text-primary">
          {offer.title}
        </h2>
        <p className="mt-1 font-serif text-body-prose text-text-secondary italic">
          {sub.join(` ${SEP} `)}
        </p>
        <div
          data-part="facts"
          className="mt-3 flex flex-wrap items-baseline gap-5 font-mono text-masthead-meta text-text-secondary"
        >
          <span>{relevance(offer.score, offer.paused)}</span>
          <span>{sourceLabel(offer.source)}</span>
          <span>{HYDRATION_LABELS[offer.hydration]}</span>
          <button
            type="button"
            aria-pressed={offer.is_dream}
            aria-label={DREAM_BUTTON_NAME}
            onClick={onToggleDream}
            className={`cursor-pointer rounded-none border border-rule bg-transparent px-2 py-1 font-mono text-row-meta ${
              offer.is_dream ? "text-accent-signal" : "text-text-primary"
            }`}
          >
            {offer.is_dream ? DREAM_ON : DREAM_OFF}
          </button>
        </div>
        {dreamError === null ? null : (
          <div className="mt-3">
            <InlineErrorBanner message={dreamError} onRetry={onToggleDream} />
          </div>
        )}
      </header>
      {scored && offer.rationale ? (
        <Section label={SECTION_RATIONALE}>
          <p>{offer.rationale}</p>
        </Section>
      ) : null}
      {scored ? (
        <>
          <Section label={SECTION_MATCHED}>
            <p>{keywords(offer.matched)}</p>
          </Section>
          <Section label={SECTION_MISSED}>
            <p>{keywords(offer.missed)}</p>
          </Section>
        </>
      ) : null}
      <Section label={SECTION_SNIPPET}>
        <p>{offer.snippet}</p>
      </Section>
      <Section label={SECTION_LISTING}>
        <p data-part="listing-url" className="font-mono text-masthead-meta break-all select-all">
          {offer.listing_url}
        </p>
      </Section>
    </article>
  );
}
