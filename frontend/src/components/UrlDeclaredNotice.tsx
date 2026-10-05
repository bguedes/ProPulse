import { DISMISS_NOTICE } from "../copy/registry";
import { GhostButton } from "./GhostButton";

interface UrlDeclaredNoticeProps {
  /** What the declaration of a pasted URL's employer says (story 8.6b). */
  text: string;
  onDismiss: () => void;
}

/**
 * What declaring a pasted URL's employer came to, when it is worth saying: the posting could not
 * be read, the host's robots.txt lists no sitemap or could not be read, or it was declared
 * already. Shown at the top of the Offer's pane, over its Brief or its detail, and kept until
 * `Fermer`, so the Brief taking over never hides it. A polite status in the careers notice's
 * shape, never colour alone, the French copy marked `lang`.
 */
export function UrlDeclaredNotice({ text, onDismiss }: UrlDeclaredNoticeProps) {
  return (
    <div
      role="status"
      lang="fr"
      data-part="url-declared"
      className="mx-6 mt-5 flex flex-wrap items-center gap-3 border-l-[length:var(--spacing-banner-rule)] border-l-text-primary bg-surface-card px-4 py-3 font-serif text-body-prose text-text-primary"
    >
      <p className="min-w-0 flex-1 break-words">{text}</p>
      <GhostButton label={DISMISS_NOTICE} onClick={onDismiss} part="dismiss-url-declared" />
    </div>
  );
}
