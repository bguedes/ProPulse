import { type ReactNode, useEffect, useId, useRef, useState } from "react";

import { reasonOf } from "../api/http";
import type { AtsTarget, ExpectedField, FormReadability } from "../api/offers";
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
import {
  anticipatedSource,
  FALLBACK_SOURCE,
  observedBudget,
  observedSource,
  READ_AGAIN_ADVISED,
  STALE_AFTER_DAYS,
} from "../copy/formRead";
import { chordPending, chordsHeld, isEditable } from "../keyboard/chords";
import { useToast } from "../toast/ToastProvider";
import type { CopyRoute } from "../copy/fallback";
import type { CopyPackage } from "./CopyPackageButton";
import { FormReadAction, type ReadFormApi } from "./FormReadAction";
import type { RegenerateAnswers } from "./RegenerateAnswers";
import { GhostButton } from "./GhostButton";
import { daysSince, parisDate } from "./parisDate";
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

/**
 * The panel's source line (story 6.4): `Lu sur le formulaire · host · date` for a list read from
 * the form, the date in Paris time; `Anticipé d'après le modèle X` for an anticipated one; none for
 * an unrecognised ATS, whose warning stands in for it.
 */
export function sourceLine(target: AtsTarget, now: Date = new Date()): string | null {
  if (target.source === "observed") {
    const at = target.observed_at ?? "";
    const line = observedSource(target.observed_host ?? "", at === "" ? "" : parisDate(at));
    const age = at === "" ? null : daysSince(at, now);
    return age !== null && age > STALE_AFTER_DAYS ? `${line} · ${READ_AGAIN_ADVISED}` : line;
  }
  if (target.fallback === true) return FALLBACK_SOURCE;
  return target.recognised ? anticipatedSource(target.ats) : null;
}

/** An observed text field's budget line: the form's own limit, or the default (story 6.4). */
function budgetLine(field: ExpectedField): string | null {
  if (field.confidence !== "observed" || field.kind === "choice" || field.kind === "file") {
    return null;
  }
  return observedBudget(field.char_budget, field.budget_observed === true);
}

/** What the panel needs to read the form on request (story 6.4). */
export interface FormReading {
  displayNo: number;
  readability: FormReadability;
  api?: ReadFormApi;
  /** Called after a read, for the surface to read its Offer again. */
  onRead?: () => void;
  /** The employer page, which a stop's banner may offer to open (story 6.6). */
  applyUrl?: string;
  /** The Brief's Copy Package, which a stop's banner presses; none outside the Brief. */
  copy?: CopyPackage | null;
  /** Where the package comes from without `copy`: the Brief, or not yet. */
  copyRoute?: Exclude<CopyRoute, "here">;
  /** Starts the answers-only job, offered when a read changed the questions (story 9.2). */
  onRegenerateAnswers?: RegenerateAnswers;
  /** A press of this Offer is running (story 9.5): the read waits for it. */
  pressing?: boolean;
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
          {fieldMeta(field.kind, field.char_budget, field.required === true)}
        </p>
        {budgetLine(field) === null ? null : (
          <p data-part="field-budget" className="font-mono text-row-meta text-text-annotation">
            {budgetLine(field)}
          </p>
        )}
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
  reading = null,
}: {
  target: AtsTarget;
  /** The read action beside the source line; none on a surface that cannot read. */
  reading?: FormReading | null;
  /** An action beside the header (the Brief's `Copy section`). */
  action?: ReactNode;
  /** A banner under the header, inside the region (the Brief's copy failure). */
  banner?: ReactNode;
}) {
  const [open, setOpen] = useState(false);
  const [failure, setFailure] = useState<Failure | null>(null);
  const [read, setRead] = useState<{ from: AtsTarget; list: AtsTarget } | null>(null);
  // A list just read replaces the one shown until the surface hands a newer one.
  const shown = read !== null && read.from === target ? read.list : target;
  const source = sourceLine(shown);
  const header = useRef<HTMLButtonElement>(null);
  const titleId = useId();
  const listId = useId();
  const toast = useToast();
  const uncertain = shown.fields.filter((field) => field.uncertain).length;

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
      {source === null ? null : (
        <p data-part="field-source" className="mt-1 font-mono text-row-meta text-text-primary">
          {source}
        </p>
      )}
      {reading === null ? null : (
        <FormReadAction
          displayNo={reading.displayNo}
          readability={reading.readability}
          observed={shown.source === "observed"}
          onRead={(list) => {
            setRead({ from: target, list });
            reading.onRead?.();
          }}
          {...(reading.api === undefined ? {} : { api: reading.api })}
          {...(reading.applyUrl === undefined ? {} : { applyUrl: reading.applyUrl })}
          {...(reading.copy === undefined ? {} : { copy: reading.copy })}
          {...(reading.copyRoute === undefined ? {} : { copyRoute: reading.copyRoute })}
          {...(reading.pressing === undefined ? {} : { pressing: reading.pressing })}
          {...(reading.onRegenerateAnswers === undefined
            ? {}
            : { onRegenerateAnswers: reading.onRegenerateAnswers })}
        />
      )}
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
        {fieldCount(shown.fields.length, uncertain)}
      </button>
      {shown.recognised ? null : (
        <p
          data-part="ats-warning"
          className="mt-2 border-l-2 border-l-rule pl-3 font-serif text-body-prose text-text-primary"
        >
          {ATS_UNRECOGNISED}
        </p>
      )}
      <div id={listId} hidden={!open} className="mt-2">
        <p className="font-mono text-row-meta text-text-annotation">{atsLine(shown.ats, shown.source === "observed")}</p>
        {failure === null ? null : (
          <div className="mt-2">
            <InlineErrorBanner message={failure.message} onRetry={() => copy(failure.field)} />
          </div>
        )}
        <ul className="mt-1">
          {shown.fields.map((field) => (
            <FieldRow key={field.label} field={field} onCopy={copy} />
          ))}
        </ul>
      </div>
    </section>
  );
}
