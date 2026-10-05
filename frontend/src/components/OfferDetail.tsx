import { type ReactNode, useEffect, useRef } from "react";

import { type AnswersApi, SERVER_ANSWERS } from "../api/answers";
import { type GenerationApi, SERVER_GENERATION } from "../api/jobs";
import { isHydrated, type OfferDetail as Offer } from "../api/offers";
import {
  DREAM_BUTTON_NAME,
  DREAM_OFF,
  DREAM_ON,
  fileLine,
  HYDRATION_LABELS,
  INSUFFICIENT_TEXT_NEXT_STEP,
  INSUFFICIENT_TEXT_TAG,
  noOtherMatch,
  NONE_LISTED,
  offerHiddenLine,
  relevance,
  RELEVANCE_THIN_LABEL,
  SECTION_APPLY_URL,
  SECTION_LISTING,
  SECTION_MATCHED,
  SECTION_MISSED,
  SECTION_RATIONALE,
  SECTION_SNIPPET,
  SEP,
  sourceLabel,
} from "../copy/offers";
import { FieldAnticipationPanel } from "./FieldAnticipationPanel";
import { GenerationPanel } from "./GenerationPanel";
import { HydrateForm } from "./HydrateForm";
import { InlineErrorBanner } from "./InlineErrorBanner";
import { OpenAnswersGrid } from "./OpenAnswersGrid";
import { PostingMatchStrip } from "./PostingMatchStrip";
import { ProposalStrip } from "./ProposalStrip";
import { UrlProposalStrip } from "./UrlProposalStrip";
import { UrlText } from "./UrlText";
import type { RegistryProposalsState } from "../offers/useRegistryProposals";

interface OfferDetailProps {
  offer: Offer | null;
  error: string | null;
  dreamError: string | null;
  onToggleDream: () => void;
  /** Read the Offer again, after a failed read. */
  onReload: () => void;
  /** A paste is being stored for the selected Offer. */
  hydrating: boolean;
  hydrateError: string | null;
  /** Store the pasted full text, and the apply URL when given (story 3.2). */
  onHydrate: (text: string, applyUrl: string) => void;
  /** Moves after a stored paste: the heading takes focus, as the form it replaced is gone. */
  hydratedTick?: number;
  /** Starts and follows a hydrated Offer's generation (story 3.7B). */
  generation?: GenerationApi;
  /** Reads the Offer again quietly, keeping the pane, once a generation ends (story 3.8B). */
  onGenerated?: () => void;
  /** Why the quiet re-read failed: a banner in the pane whose retry reads it again. */
  refreshError?: string | null;
  /** Saves and clears Bruno's answers (story 3.8B). */
  answers?: AnswersApi;
  /** Leaves for the package page; a test hands its own. */
  navigate?: (path: string) => void;
  /** A confirmation or a rejection of the found posting is in flight (story 8.4b). */
  matching?: boolean;
  /** Why the last confirmation or rejection failed. */
  matchError?: string | null;
  /** The host whose found postings were all set aside: the paste form says so. */
  noMatchHost?: string | null;
  /** Confirm the found posting: the Offer takes its text and apply URL. */
  onConfirmMatch?: () => void;
  /** Set the found posting aside: the next one is proposed, or the paste form stays alone. */
  onRejectMatch?: () => void;
  /** The registry proposals (story 8.6a): this Offer's proposal strip, above the paste form. */
  registry?: RegistryProposalsState | undefined;
  /** The URL pasted alone on an undeclared host (story 8.6b): its employer is proposed. */
  undeclaredUrl?: string | null;
  /** Sets the undeclared URL aside: "Annuler". */
  onClearUndeclared?: () => void;
  /** The posting of a URL just declared was read: the Offer is read again. */
  onUrlDeclared?: () => void;
}

function ignore(): void {
  // No found posting is answered without its handler.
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
 * the rationale, the matched and missed keywords, the snippet, and the listing URL, a link that
 * opens a new tab when it is an http(s) URL (story 9.1; the browser follows it, ProPulse fetches
 * nothing): nothing else here opens a browser, and nothing starts a generation. A snippet-only Offer
 * shows the paste form (story 3.2) in place of its package, with the reason stated; a hydrated
 * one shows its apply URL, when given, as a link likewise, then the fields its form is expected to
 * ask for (story 3.3), collapsed until opened or `F`, then its generation panel (story 3.7B),
 * which starts a job only on its own button, then its drafted answers (story 3.8B), edited in
 * place. A failed read is an error banner that
 * reads it again; a failed dream save, one that toggles it again. A `fetched` Offer (story 8.4b)
 * opens its header with the found posting's confirmation strip and a disabled generation whose
 * reason is stated, and keeps the paste form; once a rejection leaves none, the paste form says
 * no other posting matched. An Offer with too little text to score (quick fix QF-2) names it in
 * its relevance fact, the French tag marked `lang="fr"`, and one line below the facts gives the
 * next step; a `fetched` one shows its confirmation instead. A URL pasted alone on an undeclared
 * host proposes declaring its employer where the refusal used to be (story 8.6b).
 */
export function OfferDetail({
  offer,
  error,
  dreamError,
  onToggleDream,
  onReload,
  hydrating,
  hydrateError,
  onHydrate,
  hydratedTick = 0,
  generation = SERVER_GENERATION,
  onGenerated,
  refreshError = null,
  answers = SERVER_ANSWERS,
  navigate,
  matching = false,
  matchError = null,
  noMatchHost = null,
  onConfirmMatch = ignore,
  onRejectMatch = ignore,
  registry,
  undeclaredUrl = null,
  onClearUndeclared = ignore,
  onUrlDeclared = ignore,
}: OfferDetailProps) {
  const heading = useRef<HTMLHeadingElement>(null);
  useEffect(() => {
    if (hydratedTick > 0) heading.current?.focus();
  }, [hydratedTick]);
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
  const hydrated = isHydrated(offer.hydration);
  const match = offer.hydration === "fetched" ? (offer.posting_match ?? null) : null;
  // A posting to confirm is the next step: the thin-text tag gives way to it.
  const thin = offer.insufficient_text && offer.hydration !== "fetched";
  return (
    <article aria-labelledby="offer-title" className="px-6 pt-5 pb-6">
      <header className="mb-4 border-b border-rule pb-3">
        {match === null ? null : (
          <PostingMatchStrip
            match={match}
            busy={matching}
            error={matchError}
            onConfirm={onConfirmMatch}
            onReject={onRejectMatch}
          />
        )}
        <p className="font-mono text-row-meta text-text-annotation">{fileLine(offer.display_no)}</p>
        <h2
          id="offer-title"
          ref={heading}
          tabIndex={-1}
          className="mt-1 font-serif text-dossier-title text-text-primary"
        >
          {offer.title}
        </h2>
        <p className="mt-1 font-serif text-body-prose text-text-secondary italic">
          {sub.join(` ${SEP} `)}
        </p>
        <div
          data-part="facts"
          className="mt-3 flex flex-wrap items-baseline gap-5 font-mono text-masthead-meta text-text-secondary"
        >
          {thin ? (
            <span data-part="insufficient-text">
              {RELEVANCE_THIN_LABEL}{" "}
              <span lang="fr" className="whitespace-nowrap">
                {INSUFFICIENT_TEXT_TAG}
              </span>
            </span>
          ) : (
            <span>{relevance(offer.score, offer.paused)}</span>
          )}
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
        {offer.is_hidden ? (
          <p data-part="hidden" className="mt-2 font-mono text-row-meta text-text-annotation">
            {offerHiddenLine(offer.display_no)}
          </p>
        ) : null}
        {thin ? (
          <p
            lang="fr"
            data-part="next-step"
            className="mt-2 font-mono text-row-meta text-text-annotation"
          >
            {INSUFFICIENT_TEXT_NEXT_STEP}
          </p>
        ) : null}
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
        <p data-part="listing-url" className="font-mono text-masthead-meta break-all">
          <UrlText url={offer.listing_url} />
        </p>
      </Section>
      {offer.apply_url ? (
        <Section label={SECTION_APPLY_URL}>
          <p data-part="apply-url" className="font-mono text-masthead-meta break-all">
            <UrlText url={offer.apply_url} />
          </p>
        </Section>
      ) : null}
      {!hydrated ? null : (
        <>
          <FieldAnticipationPanel
            key={offer.display_no}
            target={offer.field_list}
            reading={{
              displayNo: offer.display_no,
              readability: offer.form_readability,
              applyUrl: offer.apply_url ?? "",
              copyRoute: "brief",
              ...(onGenerated === undefined ? {} : { onRead: onGenerated }),
            }}
          />
          <GenerationPanel
            key={`generation-${offer.display_no}`}
            displayNo={offer.display_no}
            job={offer.job}
            api={generation}
            readiness={offer.generation_readiness}
            {...(onGenerated === undefined ? {} : { onGenerated })}
            {...(navigate === undefined ? {} : { navigate })}
          />
          {refreshError === null ? null : (
            <div className="mt-5 max-w-[var(--spacing-measure)]">
              <InlineErrorBanner message={refreshError} {...(onGenerated === undefined ? {} : { onRetry: onGenerated })} />
            </div>
          )}
          <OpenAnswersGrid
            key={`answers-${offer.display_no}`}
            displayNo={offer.display_no}
            answers={offer.answers}
            targetLanguage={offer.target_language}
            api={answers}
          />
        </>
      )}
      {hydrated || registry === undefined ? null : (
        <OfferProposal offer={offer} registry={registry} />
      )}
      {hydrated ? null : (
        <HydrateForm
          key={offer.display_no}
          displayNo={offer.display_no}
          hydrating={hydrating}
          error={hydrateError}
          onHydrate={onHydrate}
          reason={match === null && noMatchHost !== null ? noOtherMatch(noMatchHost) : null}
          proposal={
            undeclaredUrl === null || registry?.urls == null ? null : (
              <UrlProposalStrip
                displayNo={offer.display_no}
                url={undeclaredUrl}
                urls={registry.urls}
                onDeclared={() => {
                  onClearUndeclared();
                  onUrlDeclared();
                }}
                onCancel={onClearUndeclared}
              />
            )
          }
        />
      )}
    </article>
  );
}

/** This Offer's registry proposal and app entry, picked from the state, as a strip. */
function OfferProposal({ offer, registry }: { offer: Offer; registry: RegistryProposalsState }) {
  const proposal = registry.proposals.find((p) => p.matches.some((m) => m.offer_id === offer.id));
  const match = proposal?.matches.find((m) => m.offer_id === offer.id);
  const entry = registry.accepted.find((e) => e.offer_ids.includes(offer.id)) ?? null;
  const notice = registry.notice?.displayNo === offer.display_no ? registry.notice.text : null;
  const mine = proposal !== undefined || entry !== null;
  return (
    <ProposalStrip
      proposal={proposal === undefined || match === undefined ? null : { proposal, match }}
      entry={entry}
      busy={registry.busy !== null}
      error={mine ? registry.error : null}
      notice={notice}
      onDeclareAndRead={(id) => registry.declareAndRead(id, offer.display_no)}
      onDismissMatch={(id) => registry.dismissMatch(id, offer.display_no)}
      onDismiss={registry.dismiss}
      onRevoke={registry.revoke}
    />
  );
}
