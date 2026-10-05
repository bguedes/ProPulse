import { type ReactNode, useEffect, useRef, useState } from "react";

import { MAX_POSTING_LENGTH } from "../api/offers";
import { jobBoardOfUrl } from "../clipboard/jobBoards";
import { type ClipboardReader, isSingleUrl, readClipboardText } from "../clipboard/readText";
import {
  boardLinkPasted,
  CLIPBOARD_UNREADABLE,
  PASTE_POSTING,
  pasteTooLong,
  POSTING_PASTED,
  REPLACE_NO,
  REPLACE_TYPED,
  REPLACE_YES,
  URL_PASTED,
} from "../copy/offers";
import { GhostButton } from "./GhostButton";

/** Where a paste goes once accepted. */
interface Fill {
  field: "text" | "url";
  value: string;
}

/** The one polite line under the button: a notice to act on, or a done line. */
interface Line {
  text: string;
  /** A notice clears when a field changes; a done line stays until the next paste. */
  notice: boolean;
}

export interface PasteFields {
  text: string;
  applyUrl: string;
  setText: (value: string) => void;
  setApplyUrl: (value: string) => void;
  /** A store is in flight: the button waits. */
  hydrating: boolean;
  /** Focus the posting field, for a Ctrl+V after a refused read. */
  focusPosting: () => void;
  /** Focus the store button once the pasted value is in its field. */
  focusStore: () => void;
}

export interface PastePosting {
  control: ReactNode;
  /** A field changed by hand: a notice no longer applies. */
  fieldChanged: () => void;
  /** The store started: a clipboard answer still in flight is dropped. */
  storeStarted: () => void;
}

/** Where `pasted` goes, or the notice that keeps both fields as they are. */
function placeOf(pasted: string): Fill | Line {
  if (isSingleUrl(pasted)) {
    const board = jobBoardOfUrl(pasted);
    if (board !== null) return { text: boardLinkPasted(board), notice: true };
    return { field: "url", value: pasted.trim() };
  }
  if (pasted.length > MAX_POSTING_LENGTH) return { text: pasteTooLong(MAX_POSTING_LENGTH), notice: true };
  return { field: "text", value: pasted };
}

/**
 * `Coller l'annonce` (story 9.1): reads the clipboard on that click only, never on load, focus
 * or selection, and stores nothing. A posting fills the posting field, one http(s) URL alone
 * the apply URL field; a lone job-board link (the server's denylist, mirrored) fills neither and
 * says what to copy instead; a text over the limit is refused whole, never cut. Over a field
 * already typed in, it asks `Remplacer le texte saisi ?` first. One polite line says what
 * happened, and the store button takes the focus; a clipboard that cannot be read says so and
 * focuses the posting field. An answer that arrives after the store started, or after the form
 * left, is dropped.
 */
export function usePastePosting(
  clipboard: () => ClipboardReader | null,
  fields: PasteFields,
): PastePosting {
  const [reading, setReading] = useState(false);
  const [line, setLine] = useState<Line | null>(null);
  const [pending, setPending] = useState<Fill | null>(null);
  // Moves on each paste, each store and the unmount: an answer for an older value is dropped.
  const attempt = useRef(0);
  useEffect(
    () => () => {
      attempt.current += 1;
    },
    [],
  );

  const apply = (fill: Fill): void => {
    if (fill.field === "url") fields.setApplyUrl(fill.value);
    else fields.setText(fill.value);
    setPending(null);
    setLine({ text: fill.field === "url" ? URL_PASTED : POSTING_PASTED, notice: false });
    fields.focusStore();
  };

  const settle = (pasted: string | null): void => {
    if (pasted === null) {
      setLine({ text: CLIPBOARD_UNREADABLE, notice: true });
      fields.focusPosting();
      return;
    }
    const place = placeOf(pasted);
    if (!("field" in place)) {
      setLine(place);
      return;
    }
    const current = place.field === "url" ? fields.applyUrl : fields.text;
    if (current.trim() !== "" && current !== place.value) {
      setLine(null);
      setPending(place);
      return;
    }
    apply(place);
  };

  const paste = (): void => {
    attempt.current += 1;
    const mine = attempt.current;
    setReading(true);
    setPending(null);
    void readClipboardText(clipboard()).then((pasted) => {
      if (attempt.current !== mine) return; // the store started, or the form left
      setReading(false);
      settle(pasted);
    });
  };

  const control = (
    <div className="mt-3">
      <GhostButton
        label={PASTE_POSTING}
        onClick={paste}
        disabled={fields.hydrating || reading}
        part="paste-posting"
      />
      {pending === null ? null : (
        <div data-part="paste-confirm" lang="fr" className="mt-2 flex flex-wrap items-baseline gap-3">
          <p className="font-serif text-body-prose text-text-primary">{REPLACE_TYPED}</p>
          <GhostButton label={REPLACE_YES} onClick={() => apply(pending)} />
          <GhostButton label={REPLACE_NO} onClick={() => setPending(null)} />
        </div>
      )}
      <p
        lang="fr"
        aria-live="polite"
        data-part="paste-line"
        className={line === null ? "sr-only" : "mt-2 font-serif text-body-prose text-text-secondary"}
      >
        {line?.text ?? ""}
      </p>
    </div>
  );

  return {
    control,
    fieldChanged: () => setLine((shown) => (shown?.notice === true ? null : shown)),
    storeStarted: () => {
      attempt.current += 1;
      setReading(false);
      setPending(null);
    },
  };
}
