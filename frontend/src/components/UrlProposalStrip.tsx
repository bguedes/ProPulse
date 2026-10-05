import { useEffect, useState } from "react";

import type { UrlProposal } from "../api/employers";
import { reasonOf } from "../api/http";
import {
  CANCEL_URL_PROPOSAL,
  DECLARE_AND_READ_URL,
  decisionFailed,
  reversesLine,
  URL_PROPOSAL_PENDING,
  urlNotProposable,
  urlProposalLine,
} from "../copy/registry";
import type { UrlProposals } from "../offers/useRegistryProposals";
import { GhostButton } from "./GhostButton";
import { InlineErrorBanner } from "./InlineErrorBanner";
import { PrimaryButton } from "./PrimaryButton";

interface UrlProposalStripProps {
  /** The Offer the URL was pasted for. */
  displayNo: number;
  /** The apply URL, pasted alone, whose host is not declared. */
  url: string;
  /** Reads the proposal and declares it. */
  urls: UrlProposals;
  /**
   * The entry is declared: the Offer is read again. What the declaration says (not read, no
   * sitemap) is the registry's notice, which stays in the pane until dismissed.
   */
  onDeclared: () => void;
  /** "Annuler": nothing is declared, the paste form stays. */
  onCancel: () => void;
}

type Shown =
  | { phase: "reading" }
  | { phase: "proposed"; proposal: UrlProposal }
  | { phase: "refused"; reason: string };

/**
 * Where the paste refusal used to be (story 8.6b): a URL pasted alone on a host no entry
 * declares proposes its employer, derived from the URL by the server without any request to
 * that host. `{host} n'est pas déclaré. Déclarer {employer} ({kind}) et lire cette offre ?` with
 * the primary `Déclarer et lire` (declares the entry, reads the posting at once) and the ghost
 * `Annuler`. When declaring would reverse "Ne plus chercher" or "Ne plus lire", one more line
 * says so. A URL that proposes nothing (LinkedIn, a job board, a private host, a company already
 * declared) shows the server's reason. Native buttons, never colour alone, the French copy
 * marked `lang`.
 */
export function UrlProposalStrip({ displayNo, url, urls, onDeclared, onCancel }: UrlProposalStripProps) {
  const [shown, setShown] = useState<Shown>({ phase: "reading" });
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let current = true;
    setShown({ phase: "reading" });
    setError(null);
    urls.preview(displayNo, url).then(
      (proposal) => {
        if (current) setShown({ phase: "proposed", proposal });
      },
      (err: unknown) => {
        if (current) setShown({ phase: "refused", reason: reasonOf(err) });
      },
    );
    return () => {
      current = false;
    };
  }, [displayNo, url, urls]);

  const declare = (proposal: UrlProposal): void => {
    if (busy) return;
    setBusy(true);
    setError(null);
    urls
      .accept(displayNo, url, proposal.employer)
      .then(
        () => onDeclared(),
        (err: unknown) => setError(decisionFailed(reasonOf(err))),
      )
      .finally(() => setBusy(false));
  };

  const reverses = shown.phase === "proposed" ? reversesLine(shown.proposal.reverses) : null;
  return (
    <div lang="fr" data-part="url-proposal" className="mt-3">
      {shown.phase === "reading" ? (
        <p className="font-mono text-row-meta text-text-annotation">{URL_PROPOSAL_PENDING}</p>
      ) : null}
      {shown.phase === "refused" ? <InlineErrorBanner message={urlNotProposable(shown.reason)} /> : null}
      {shown.phase === "proposed" ? (
        <>
          <p data-part="url-proposal-line" className="font-serif text-body-prose text-text-primary">
            {urlProposalLine(shown.proposal)}
          </p>
          {reverses === null ? null : (
            <p data-part="url-proposal-reverses" className="mt-1 font-serif text-body-prose text-text-secondary">
              {reverses}
            </p>
          )}
          <div className="mt-3 flex flex-wrap items-center gap-3">
            <PrimaryButton
              label={DECLARE_AND_READ_URL}
              onClick={() => declare(shown.proposal)}
              busy={busy}
              disabled={busy}
              part="declare-and-read-url"
            />
            <GhostButton
              label={CANCEL_URL_PROPOSAL}
              onClick={onCancel}
              disabled={busy}
              part="cancel-url-proposal"
            />
          </div>
        </>
      ) : null}
      {error === null ? null : (
        <div className="mt-3">
          <InlineErrorBanner message={error} />
        </div>
      )}
    </div>
  );
}
