/** The field's classes (tokens only), exported for the anatomy test. */
export const TEXT_FIELD_CLASSES =
  "block w-full rounded-none border border-rule bg-surface-card px-4 py-3 text-text-primary " +
  "disabled:text-text-annotation";

interface TextFieldProps {
  /** The visible label, which also names the field. */
  label: string;
  value: string;
  onChange: (value: string) => void;
  /** A multi-line field for prose (a pasted posting), else a single line (a URL). */
  multiline?: boolean;
  disabled?: boolean;
  /** Optional help, read after the label. */
  hint?: string;
  /** The most characters the field takes. */
  maxLength?: number;
  /** A line under the field, such as the character count. */
  footnote?: string;
}

/**
 * A labelled text field on the paper-aged card, a 1px ink border, sharp corners: prose in serif
 * over several rows, or a single mono line. Keyboard focus is the global 2px outline; the
 * keyboard layer ignores keys typed here.
 */
export function TextField({
  label,
  value,
  onChange,
  multiline = false,
  disabled = false,
  hint,
  maxLength,
  footnote,
}: TextFieldProps) {
  const type = multiline ? "font-serif text-body-prose" : "font-mono text-masthead-meta";
  const className = `${TEXT_FIELD_CLASSES} ${type}`;
  return (
    <label className="mt-3 block">
      <span className="font-mono text-section-label text-text-annotation uppercase">{label}</span>
      {hint === undefined ? null : (
        <span className="mt-1 block font-serif text-row-meta text-text-secondary italic">{hint}</span>
      )}
      <span className="mt-2 block">
        {multiline ? (
          <textarea
            rows={10}
            value={value}
            maxLength={maxLength}
            disabled={disabled}
            onChange={(event) => onChange(event.target.value)}
            className={className}
          />
        ) : (
          <input
            type="url"
            value={value}
            maxLength={maxLength}
            disabled={disabled}
            spellCheck={false}
            onChange={(event) => onChange(event.target.value)}
            className={className}
          />
        )}
      </span>
      {footnote === undefined ? null : (
        <span data-part="footnote" className="mt-1 block font-mono text-row-meta text-text-annotation">
          {footnote}
        </span>
      )}
    </label>
  );
}
