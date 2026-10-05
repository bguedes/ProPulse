import { type ReactNode, useEffect, useRef, useState } from "react";

import { MAX_POSTING_LENGTH } from "../api/offers";
import { type ClipboardReader, defaultReader } from "../clipboard/readText";
import {
  characterCount,
  HYDRATE_SUBMIT,
  HYDRATE_TEXT_LABEL,
  HYDRATE_URL_HINT,
  HYDRATE_URL_LABEL,
  hydrateReason,
  SECTION_FULL_TEXT,
} from "../copy/offers";
import { GhostButton } from "./GhostButton";
import { InlineErrorBanner } from "./InlineErrorBanner";
import { usePastePosting } from "./PastePosting";
import { TextField } from "./TextField";

interface HydrateFormProps {
  displayNo: number;
  /** A store is in flight: the fields and the button wait. */
  hydrating: boolean;
  error: string | null;
  onHydrate: (text: string, applyUrl: string) => void;
  /** Why the text is asked for, in place of the default (story 8.4b: no other posting matched). */
  reason?: string | null;
  /** Shown where the refusal would be: a pasted URL's employer, proposed (story 8.6b). */
  proposal?: ReactNode;
  /** The clipboard `Coller l'annonce` reads, looked up at the click; a test hands its own. */
  clipboard?: () => ClipboardReader | null;
}

/**
 * The paste form of a snippet-only Offer (story 3.2), in place of its package: why the CV is
 * not adapted yet, the full posting, an optional apply URL, and one ghost button that stores
 * them. Nothing is generated; a failure is a banner whose retry stores the same text again,
 * which stays in the field. With the text blank, the URL alone submits (story 8.4c): the server
 * reads the posting when its host is a careers site it can read, else refuses inline, and the
 * typed URL stays. The retry obeys the button's guard: none while a store is in flight or both
 * fields are blank. The text is capped at the server's limit, and counted.
 * A `reason` given replaces the default one (a rejected found posting left none, story 8.4b).
 * A `proposal` given takes the refusal's place: a URL on an undeclared host proposes declaring
 * its employer (story 8.6b), and the typed URL stays.
 * `Coller l'annonce` (story 9.1, `usePastePosting`) reads the clipboard on that click only and
 * fills a field; nothing is stored until the store button is pressed.
 */
export function HydrateForm({
  displayNo,
  hydrating,
  error,
  onHydrate,
  reason = null,
  proposal = null,
  clipboard = defaultReader,
}: HydrateFormProps) {
  const [text, setText] = useState("");
  const [applyUrl, setApplyUrl] = useState("");
  const section = useRef<HTMLElement>(null);
  const store = useRef<HTMLButtonElement>(null);
  const [storeFocus, setStoreFocus] = useState(0);
  useEffect(() => {
    if (storeFocus > 0) store.current?.focus();
  }, [storeFocus]);
  const pasting = usePastePosting(clipboard, {
    text,
    applyUrl,
    setText,
    setApplyUrl,
    hydrating,
    focusPosting: () => section.current?.querySelector("textarea")?.focus(),
    focusStore: () => setStoreFocus((tick) => tick + 1),
  });
  // The text, or a URL alone: the server reads a link on a careers site it can read (story 8.4c).
  const ready = !hydrating && (text.trim() !== "" || applyUrl.trim() !== "");
  const submit = (): void => {
    if (!ready) return;
    pasting.storeStarted();
    onHydrate(text, applyUrl);
  };
  return (
    <section
      ref={section}
      aria-labelledby="hydrate-title"
      data-part="hydrate"
      className="mt-5 max-w-[var(--spacing-measure)]"
    >
      <h3 id="hydrate-title" className="font-mono text-section-label text-text-annotation uppercase">
        {SECTION_FULL_TEXT}
      </h3>
      <p className="mt-2 font-serif text-body-prose text-text-primary">{reason ?? hydrateReason(displayNo)}</p>
      {proposal}
      {error === null ? null : (
        <div className="mt-3">
          {ready ? (
            <InlineErrorBanner message={error} onRetry={submit} />
          ) : (
            <InlineErrorBanner message={error} />
          )}
        </div>
      )}
      {pasting.control}
      <TextField
        label={HYDRATE_TEXT_LABEL}
        value={text}
        onChange={(value) => {
          setText(value);
          pasting.fieldChanged();
        }}
        multiline
        disabled={hydrating}
        maxLength={MAX_POSTING_LENGTH}
        footnote={characterCount(text.length, MAX_POSTING_LENGTH)}
      />
      <TextField
        label={HYDRATE_URL_LABEL}
        hint={HYDRATE_URL_HINT}
        value={applyUrl}
        onChange={(value) => {
          setApplyUrl(value);
          pasting.fieldChanged();
        }}
        disabled={hydrating}
      />
      <div className="mt-4">
        <GhostButton label={HYDRATE_SUBMIT} onClick={submit} disabled={!ready} buttonRef={store} />
      </div>
    </section>
  );
}
