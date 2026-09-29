import { type ReactNode, useId, useState } from "react";

import { reasonOf } from "../api/http";
import { copyText } from "../clipboard/copyText";
import { COPY_SECTION, copySectionName, sectionMarker, sectionNotCopied } from "../copy/brief";
import { useToast } from "../toast/ToastProvider";
import { GhostButton } from "./GhostButton";
import { InlineErrorBanner } from "./InlineErrorBanner";

/** What `Copy section` writes: `--- <Section name> ---`, a newline, then the section's text. */
export function sectionClipboardText(name: string, text: string): string {
  return `${sectionMarker(name)}\n${text}`;
}

/** The two columns of every Brief row: the 140px ruled margin, a 1px vermillion rule, the prose. */
export function BriefRow({ margin, children }: { margin: ReactNode; children: ReactNode }) {
  return (
    <div data-part="brief-row" className="grid grid-cols-[var(--spacing-margin)_1fr]">
      <div data-part="brief-margin" className="px-3 pt-5">
        {margin}
      </div>
      <div data-part="brief-prose" className="min-w-0 border-l border-l-accent-signal px-6 pb-2">
        {children}
      </div>
    </div>
  );
}

interface BriefSectionProps {
  /** The section's header, which also labels its region and opens its copied text. */
  name: string;
  /** The margin annotations beside it: its model marker, for a model-produced section. */
  margin?: ReactNode;
  /** The section's rendered text, as plain lines, for `Copy section`. */
  text: () => string;
  /**
   * The section's body. A function receives the copy action and its failure banner instead, for
   * a component that already renders its own labelled region and header (the answers grid, the
   * field panel), which places both inside its region.
   */
  children: ReactNode | ((action: ReactNode, banner: ReactNode) => ReactNode);
}

/**
 * One section of the Application Brief: its margin annotations, and in the prose column a
 * region labelled by its header, the header carrying a `Copy section` ghost button, always
 * visible (never revealed on hover). The copy writes `--- <name> ---` and the section's text
 * through the clipboard, then shows the `Copied to clipboard` toast; a refused write is an
 * error banner in the section that tries again.
 */
export function BriefSection({ name, margin = null, text, children }: BriefSectionProps) {
  const titleId = useId();
  const toast = useToast();
  const [failure, setFailure] = useState<string | null>(null);

  const copy = (): void => {
    copyText(sectionClipboardText(name, text())).then(
      () => {
        setFailure(null);
        toast.show("Copied to clipboard");
      },
      (err: unknown) => setFailure(sectionNotCopied(reasonOf(err))),
    );
  };

  const action = <GhostButton label={COPY_SECTION} name={copySectionName(name)} onClick={copy} />;
  const banner =
    failure === null ? null : (
      <div className="mt-3 max-w-[var(--spacing-measure)]">
        <InlineErrorBanner message={failure} onRetry={copy} />
      </div>
    );

  if (typeof children === "function") {
    return <BriefRow margin={margin}>{children(action, banner)}</BriefRow>;
  }
  return (
    <BriefRow margin={margin}>
      <section
        aria-labelledby={titleId}
        data-part="brief-section"
        className="mt-5 max-w-[var(--spacing-measure)]"
      >
        <div className="flex items-baseline justify-between gap-4">
          <h3 id={titleId} className="font-mono text-section-label text-text-annotation uppercase">
            {name}
          </h3>
          {action}
        </div>
        {banner}
        <div className="mt-2">{children}</div>
      </section>
    </BriefRow>
  );
}
