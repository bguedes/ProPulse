import { type ReactNode, useEffect, useId, useRef, useState } from "react";

import { reasonOf } from "../api/http";
import type { AtsTarget, ExpectedField } from "../api/offers";
import { copyText } from "../clipboard/copyText";
import {
  ATS_UNRECOGNISED,
  atsLine,
  COPY_FIELD,
  copyFieldName,
  FIELD_NO_VALUE,
  FIELD_UNCERTAIN,
  fieldCount,
  fieldMeta,
  fieldNotCopied,
  SECTION_FIELDS,
} from "../copy/offers";
import { chordPending, chordsHeld, isEditable } from "../keyboard/chords";
import { useToast } from "../toast/ToastProvider";
import { GhostButton } from "./GhostButton";
import { InlineErrorBanner } from "./InlineErrorBanner";

/** The key that opens the panel and focuses its header, in either case. */
const OPEN_KEY = "f";

/** What a field's copy action writes: `label: value`, or the label alone without a value. */
export function fieldClipboardText(field: ExpectedField): string {
  return field.value === "" ? field.label : `${field.label}: ${field.value}`;
}

/** An uncertain field's label gains a trailing `?`, unless it already ends with one. */
export function shownLabel(field: ExpectedField): string {
  return field.uncertain && !field.label.endsWith("?") ? `${field.label}?` : field.label;
}

interface Failure {
  message: string;
  field: ExpectedField;
}

function FieldRow({
  field,
  onCopy,
}: {
  field: ExpectedField;
  onCopy: (field: ExpectedField) => void;
}) {
  const describedBy = useId();
  return (
    <li
      data-part="expected-field"
      className="flex items-baseline justify-between gap-4 border-b border-rule-faint py-2"
    >
      <div className="min-w-0">
        <p
          data-part="field-label"
          className={`font-serif text-body-prose text-text-primary ${field.uncertain ? "italic" : ""}`}
        >
          {shownLabel(field)}
        </p>
        <p className="font-mono text-row-meta text-text-annotation">
          {fieldMeta(field.kind, field.char_budget)}
        </p>
        <p className="font-mono text-masthead-meta break-all text-text-secondary">
          {field.value === "" ? FIELD_NO_VALUE : field.value}
        </p>
        {field.uncertain ? (
          <p id={describedBy} className="font-mono text-row-meta text-text-annotation">
            {FIELD_UNCERTAIN}
          </p>
        ) : null}
      </div>
      <GhostButton
        label={COPY_FIELD}
        name={copyFieldName(field.label)}
        describedBy={field.uncertain ? describedBy : undefined}
        onClick={() => onCopy(field)}
      />
    </li>
  );
}

/**
 * The fields the employer's form is expected to ask for (story 3.3), in the detail pane of a
 * hydrated Offer. Collapsed by default; its header reads `N detected · M uncertain`, and `F`
 * (outside any text entry, with no modifier, and not as the second key of a chord) opens it and
 * focuses the header. An unrecognised ATS shows its warning above the list, which blocks
 * nothing. An uncertain field is italic with a trailing `?`; its confidence is a visible line
 * that also describes its copy action, so it is heard on keyboard focus. Each field's copy
 * action writes `label: value` (the label alone without a value) and shows the `Copied to
 * clipboard` toast; a refused write is an error banner that tries again. Every value is the
 * server's; nothing here derives one.
 */
export function FieldAnticipationPanel({
  target,
  action = null,
  banner = null,
}: {
  target: AtsTarget;
  /** An action beside the header (the Brief's `Copy section`). */
  action?: ReactNode;
  /** A banner under the header, inside the region (the Brief's copy failure). */
  banner?: ReactNode;
}) {
  const [open, setOpen] = useState(false);
  const [failure, setFailure] = useState<Failure | null>(null);
  const header = useRef<HTMLButtonElement>(null);
  const titleId = useId();
  const listId = useId();
  const toast = useToast();
  const uncertain = target.fields.filter((field) => field.uncertain).length;

  useEffect(() => {
    // Capture phase: runs before the chord listener settles a pending first key.
    const onKeyDown = (event: KeyboardEvent): void => {
      if (event.key.toLowerCase() !== OPEN_KEY || event.isComposing) return;
      if (event.defaultPrevented || event.ctrlKey || event.altKey || event.metaKey) return;
      if (chordPending() || chordsHeld() || isEditable(event.target)) return;
      event.preventDefault();
      setOpen(true);
      header.current?.focus();
    };
    document.addEventListener("keydown", onKeyDown, true);
    return () => document.removeEventListener("keydown", onKeyDown, true);
  }, []);

  const copy = (field: ExpectedField): void => {
    copyText(fieldClipboardText(field)).then(
      () => {
        setFailure(null);
        toast.show("Copied to clipboard");
      },
      (err: unknown) => setFailure({ message: fieldNotCopied(reasonOf(err)), field }),
    );
  };

  return (
    <section
      aria-labelledby={titleId}
      data-part="field-panel"
      className="mt-5 max-w-[var(--spacing-measure)]"
    >
      <div className="flex items-baseline justify-between gap-4">
        <h3 id={titleId} className="font-mono text-section-label text-text-annotation uppercase">
          {SECTION_FIELDS}
        </h3>
        {action}
      </div>
      {banner}
      <button
        ref={header}
        type="button"
        aria-expanded={open}
        aria-controls={listId}
        onClick={() => setOpen((current) => !current)}
        className="mt-2 cursor-pointer rounded-none border-0 bg-transparent p-0 font-mono text-masthead-meta text-text-primary"
      >
        <span aria-hidden="true">{open ? "▾ " : "▸ "}</span>
        {fieldCount(target.fields.length, uncertain)}
      </button>
      {target.recognised ? null : (
        <p
          data-part="ats-warning"
          className="mt-2 border-l-2 border-l-rule pl-3 font-serif text-body-prose text-text-primary"
        >
          {ATS_UNRECOGNISED}
        </p>
      )}
      <div id={listId} hidden={!open} className="mt-2">
        <p className="font-mono text-row-meta text-text-annotation">{atsLine(target.ats)}</p>
        {failure === null ? null : (
          <div className="mt-2">
            <InlineErrorBanner message={failure.message} onRetry={() => copy(failure.field)} />
          </div>
        )}
        <ul className="mt-1">
          {target.fields.map((field) => (
            <FieldRow key={field.label} field={field} onCopy={copy} />
          ))}
        </ul>
      </div>
    </section>
  );
}
