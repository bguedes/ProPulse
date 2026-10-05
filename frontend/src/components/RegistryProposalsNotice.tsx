import type { AppEntry, Proposal } from "../api/employers";
import {
  declaredInApp,
  declareEmployer,
  NOT_THIS_EMPLOYER,
  openBoard,
  PROPOSALS_NOTICE_LABEL,
  proposalLead,
  proposalTail,
  shadowedLine,
  STOP_READING,
  STOP_SEARCHING,
} from "../copy/registry";
import { GhostButton } from "./GhostButton";
import { InlineErrorBanner } from "./InlineErrorBanner";
import { PrimaryButton } from "./PrimaryButton";

interface RegistryProposalsNoticeProps {
  /** The pending proposals, one per employer. */
  proposals: readonly Proposal[];
  /** The entries accepted in the app, each revocable here. */
  accepted: readonly AppEntry[];
  /** The accepted entries a file entry shadows. */
  shadowed: readonly AppEntry[];
  /** The proposal or entry whose decision is in flight: every button is disabled meanwhile. */
  busy: string | null;
  /** Why the last decision failed. */
  error: string | null;
  onDeclare: (id: string) => void;
  onDismiss: (id: string) => void;
  onExclude: (id: string) => void;
  onRevoke: (id: string) => void;
}

/**
 * The morning list's notice of the employers ProPulse found and Bruno has not declared (story
 * 8.6a): one line per employer naming its public board, as a link that opens it in the browser
 * (the app never fetches it), and the posting it matched, with the primary `Déclarer {employer}`
 * (declares only, confirms no match), the ghost `Ce n'est pas elle` (that board, never again)
 * and `Ne plus chercher cette entreprise`. Every employer declared in the app has its line with
 * `Ne plus lire`, so it can always be revoked; one the file shadows says the file wins. A polite
 * status in the careers notice's shape (a 3px ink rule), never an alert and never colour alone;
 * absent when there is nothing to say. The French copy is marked `lang`.
 */
export function RegistryProposalsNotice({
  proposals,
  accepted,
  shadowed,
  busy,
  error,
  onDeclare,
  onDismiss,
  onExclude,
  onRevoke,
}: RegistryProposalsNoticeProps) {
  if (proposals.length + accepted.length + shadowed.length === 0 && error === null) return null;
  const locked = busy !== null;
  return (
    <div
      role="status"
      aria-label={PROPOSALS_NOTICE_LABEL}
      lang="fr"
      data-part="registry-proposals"
      className="border-l-[length:var(--spacing-banner-rule)] border-l-text-primary bg-surface-card px-4 py-3 font-serif text-body-prose text-text-primary"
    >
      <ul className="flex flex-col gap-3">
        {proposals.map((proposal) => (
          <li key={proposal.id} data-part="proposal" className="min-w-0 break-words">
            <p>
              {proposalLead(proposal)}
              {proposal.board_url === null ? (
                proposal.board
              ) : (
                <a
                  href={proposal.board_url}
                  target="_blank"
                  rel="noopener noreferrer"
                  aria-label={openBoard(proposal.board)}
                  data-part="board-link"
                  className="underline"
                >
                  {proposal.board}
                </a>
              )}
              {proposalTail(proposal)}
            </p>
            <div className="mt-2 flex flex-wrap items-center gap-3">
              <PrimaryButton
                label={declareEmployer(proposal.employer)}
                onClick={() => onDeclare(proposal.id)}
                busy={busy === proposal.id}
                disabled={locked}
                part="declare-employer"
              />
              <GhostButton
                label={NOT_THIS_EMPLOYER}
                onClick={() => onDismiss(proposal.id)}
                disabled={locked}
                part="dismiss-proposal"
              />
              <GhostButton
                label={STOP_SEARCHING}
                onClick={() => onExclude(proposal.id)}
                disabled={locked}
                part="exclude-company"
              />
            </div>
          </li>
        ))}
        {accepted.map((entry) => (
          <li key={entry.id} data-part="accepted" className="min-w-0 break-words">
            <p>{declaredInApp(entry.employer, entry.kind, entry.host)}</p>
            <div className="mt-2">
              <GhostButton
                label={STOP_READING}
                name={`${STOP_READING} ${entry.employer}`}
                onClick={() => onRevoke(entry.id)}
                disabled={locked}
                part="revoke-entry"
              />
            </div>
          </li>
        ))}
        {shadowed.map((entry) => (
          <li key={entry.id} data-part="shadowed" className="min-w-0 break-words">
            <p>{shadowedLine(entry.employer)}</p>
            <div className="mt-2">
              <GhostButton
                label={STOP_READING}
                name={`${STOP_READING} ${entry.employer}`}
                onClick={() => onRevoke(entry.id)}
                disabled={locked}
                part="revoke-entry"
              />
            </div>
          </li>
        ))}
      </ul>
      {error === null ? null : (
        <div className="mt-3">
          <InlineErrorBanner message={error} />
        </div>
      )}
    </div>
  );
}
