import type { AppEntry, MatchedPosting, Proposal } from "../api/employers";
import {
  DECLARE_AND_READ,
  declaredInApp,
  foundOnBoard,
  NOT_THIS_EMPLOYER,
  NOT_THIS_POSTING,
  STOP_READING,
} from "../copy/registry";
import { GhostButton } from "./GhostButton";
import { InlineErrorBanner } from "./InlineErrorBanner";
import { PrimaryButton } from "./PrimaryButton";

interface ProposalStripProps {
  /** The pending proposal whose evidence is this Offer's posting, with that posting. */
  proposal: { proposal: Proposal; match: MatchedPosting } | null;
  /** The entry declared in the app for this Offer's company, when there is one. */
  entry: AppEntry | null;
  /** A decision is in flight: every button is disabled meanwhile. */
  busy: boolean;
  /** Why the last decision failed. */
  error: string | null;
  /** A declaration that could not read this Offer's posting. */
  notice: string | null;
  onDeclareAndRead: (id: string) => void;
  /** Sets aside this Offer's matched posting only; the board stays proposable. */
  onDismissMatch: (id: string) => void;
  onDismiss: (id: string) => void;
  onRevoke: (id: string) => void;
}

/**
 * The Brief's hydration area, above the paste form (story 8.6a): when this Offer's company has a
 * pending proposal whose evidence is this Offer's posting, `Trouvée sur le tableau {ATS} de
 * {employer} : {title} · {location}` with the primary `Déclarer et lire cette offre` (declares
 * the employer and confirms this Offer's match in one action, decision 3 = A), the ghost `Ce
 * n'est pas cette annonce` (this Offer's posting set aside, the board kept) and `Ce n'est pas
 * elle` (the board set aside for good). When the company is declared in the app, one line says so with `Ne plus
 * lire`. Native buttons, text never colour alone, the French copy marked `lang`. The paste form
 * stays below, whatever happens here.
 */
export function ProposalStrip({
  proposal,
  entry,
  busy,
  error,
  notice,
  onDeclareAndRead,
  onDismissMatch,
  onDismiss,
  onRevoke,
}: ProposalStripProps) {
  if (proposal === null && entry === null && notice === null) return null;
  return (
    <div lang="fr" data-part="proposal-strip" className="mt-5 max-w-[var(--spacing-measure)] border-b border-rule pb-3">
      {proposal === null ? null : (
        <>
          <p data-part="proposal-line" className="font-serif text-body-prose text-text-primary">
            {foundOnBoard(
              proposal.proposal.kind,
              proposal.proposal.employer,
              proposal.match.title,
              proposal.match.location,
            )}
          </p>
          <div className="mt-3 flex flex-wrap items-center gap-3">
            <PrimaryButton
              label={DECLARE_AND_READ}
              onClick={() => onDeclareAndRead(proposal.proposal.id)}
              busy={busy}
              disabled={busy}
              part="declare-and-read"
            />
            <GhostButton
              label={NOT_THIS_POSTING}
              onClick={() => onDismissMatch(proposal.proposal.id)}
              disabled={busy}
              part="dismiss-match"
            />
            <GhostButton
              label={NOT_THIS_EMPLOYER}
              onClick={() => onDismiss(proposal.proposal.id)}
              disabled={busy}
              part="dismiss-proposal"
            />
          </div>
        </>
      )}
      {entry === null ? null : (
        <div className="mt-3 flex flex-wrap items-center gap-3">
          <p data-part="declared-in-app" className="font-serif text-body-prose text-text-secondary">
            {declaredInApp(entry.employer, entry.kind, entry.host)}
          </p>
          <GhostButton
            label={STOP_READING}
            onClick={() => onRevoke(entry.id)}
            disabled={busy}
            part="revoke-entry"
          />
        </div>
      )}
      {notice === null ? null : (
        <p data-part="declared-not-read" className="mt-3 font-serif text-body-prose text-text-secondary">
          {notice}
        </p>
      )}
      {error === null ? null : (
        <div className="mt-3">
          <InlineErrorBanner message={error} />
        </div>
      )}
    </div>
  );
}
