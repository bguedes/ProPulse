import type { PostingMatch } from "../api/offers";
import {
  CONFIRM_MATCH,
  confirmToGenerate,
  GENERATE_PACKAGE,
  matchFound,
  REJECT_MATCH,
} from "../copy/offers";
import { GhostButton } from "./GhostButton";
import { InlineErrorBanner } from "./InlineErrorBanner";
import { PrimaryButton } from "./PrimaryButton";

interface PostingMatchStripProps {
  match: PostingMatch;
  /** A confirmation or a rejection is in flight: both buttons are disabled meanwhile. */
  busy: boolean;
  /** Why the last confirmation or rejection failed; `null` otherwise. */
  error: string | null;
  onConfirm: () => void;
  onReject: () => void;
}

/** The id of the disabled generation's reason, which `aria-describedby` points at. */
export const GENERATE_REASON_ID = "generate-reason";

function ignore(): void {
  // Generation waits for the confirmation: the button is disabled and does nothing.
}

/**
 * The confirmation strip of a `fetched` Offer (story 8.4b), at the top of its header: where the
 * posting was found, its title and its location (dropped when unknown), then a primary
 * `That's the one` and a ghost `Not this one`, both native buttons, both disabled while an
 * answer (a confirmation, or a rejection that may read the next posting) is in flight. Below it, `Generate package`
 * is disabled with its reason stated inline and linked through `aria-describedby`, never a
 * silent grey. A failed answer is a banner; both buttons stay to answer again.
 */
export function PostingMatchStrip({ match, busy, error, onConfirm, onReject }: PostingMatchStripProps) {
  return (
    <div data-part="posting-match" className="mb-4 border-b border-rule pb-3">
      <p data-part="posting-match-line" className="font-serif text-body-prose text-text-primary">
        {matchFound(match.host, match.title, match.location)}
      </p>
      <div className="mt-3 flex flex-wrap items-center gap-3">
        <PrimaryButton
          label={CONFIRM_MATCH}
          onClick={onConfirm}
          busy={busy}
          disabled={busy}
          part="confirm-match"
        />
        <GhostButton label={REJECT_MATCH} onClick={onReject} disabled={busy} />
      </div>
      {error === null ? null : (
        <div className="mt-3">
          <InlineErrorBanner message={error} />
        </div>
      )}
      <div data-part="generation-waits" className="mt-4">
        <GhostButton label={GENERATE_PACKAGE} onClick={ignore} disabled describedBy={GENERATE_REASON_ID} />
        <p id={GENERATE_REASON_ID} className="mt-2 font-serif text-body-prose text-text-secondary">
          {confirmToGenerate(match.host)}
        </p>
      </div>
    </div>
  );
}
