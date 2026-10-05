import { useState } from "react";

import type { AutoMatch } from "../api/offers";
import {
  AUTO_MATCH_DISCARD_CANCEL,
  AUTO_MATCH_DISCARD_CONTINUE,
  AUTO_MATCH_DISCARD_PACKAGE,
  AUTO_MATCH_KEPT,
  autoMatchLine,
  REJECT_AUTO_MATCH,
} from "../copy/offers";
import { GhostButton } from "./GhostButton";
import { InlineErrorBanner } from "./InlineErrorBanner";
import { UrlText } from "./UrlText";

interface AutoMatchStripProps {
  match: AutoMatch;
  /** A rejection is in flight: the buttons are disabled meanwhile. */
  busy: boolean;
  /** Why the last rejection failed; `null` otherwise. */
  error: string | null;
  onReject: () => void;
  /** A package was generated from this posting: setting it aside asks first. */
  hasPackage?: boolean;
}

/**
 * The posting that confirmed itself automatically (story 9.3), in the Brief's hydration area:
 * where it was read, its title and its location (dropped when unknown), `— confirmée
 * automatiquement`, then its URL as a link that opens a new tab (the browser follows it;
 * ProPulse fetches nothing), then a ghost `Ce n'est pas elle`, a native button reached by Tab,
 * disabled while the rejection is in flight. When a package was already generated from it, the
 * first press asks `Le dossier préparé pour cette annonce sera écarté. Continuer ?` with
 * `Continuer` and `Annuler`, inline; without one, one press is enough. Once the Application is
 * marked submitted, the button is replaced by why the posting is kept. A failed rejection is a
 * banner, in French; the button stays to answer again.
 */
export function AutoMatchStrip({ match, busy, error, onReject, hasPackage = false }: AutoMatchStripProps) {
  const [asking, setAsking] = useState(false);
  const press = (): void => {
    if (hasPackage) {
      setAsking(true);
      return;
    }
    onReject();
  };
  const confirm = (): void => {
    setAsking(false);
    onReject();
  };
  return (
    <div data-part="auto-match" lang="fr" className="mt-3 border-t border-rule pt-3">
      <p data-part="auto-match-line" className="font-serif text-body-prose text-text-primary">
        {autoMatchLine(match.host, match.title, match.location)}
      </p>
      <p data-part="auto-match-url" className="mt-1 font-mono text-masthead-meta break-all">
        <UrlText url={match.url} />
      </p>
      <div className="mt-3 flex flex-wrap items-center gap-3">
        {!match.rejectable ? (
          <p data-part="auto-match-kept" className="font-mono text-row-meta text-text-annotation">
            {AUTO_MATCH_KEPT}
          </p>
        ) : asking ? (
          <div role="group" aria-label={REJECT_AUTO_MATCH} data-part="auto-match-ask" className="flex flex-wrap items-center gap-3">
            <p className="font-serif text-body-prose text-text-primary">{AUTO_MATCH_DISCARD_PACKAGE}</p>
            <GhostButton label={AUTO_MATCH_DISCARD_CONTINUE} onClick={confirm} disabled={busy} part="auto-match-continue" />
            <GhostButton label={AUTO_MATCH_DISCARD_CANCEL} onClick={() => setAsking(false)} disabled={busy} />
          </div>
        ) : (
          <GhostButton label={REJECT_AUTO_MATCH} onClick={press} disabled={busy} part="reject-auto-match" />
        )}
      </div>
      {error === null ? null : (
        <div className="mt-3">
          <InlineErrorBanner message={error} />
        </div>
      )}
    </div>
  );
}
