import type { ModelMarker as Marker } from "../api/brief";
import { MARGIN_MODEL, modelMarker } from "../copy/brief";

/**
 * One margin annotation (DESIGN.md `margin-annotation`): a small-caps mono label over serif
 * italic text, or mono selectable text for a URL.
 */
export function MarginNote({
  label,
  text,
  mono = false,
  part,
}: {
  label: string;
  text: string;
  /** A URL: mono, wrapped anywhere, selected whole on a click. */
  mono?: boolean;
  part?: string;
}) {
  return (
    <div data-part={part} className="mb-3">
      <p className="font-mono text-data-tag text-text-annotation [font-variant-caps:all-small-caps]">
        {label}
      </p>
      <p
        className={
          mono
            ? "font-mono text-row-meta break-all text-text-secondary select-all"
            : "font-serif text-body-narrative text-text-annotation italic"
        }
      >
        {text}
      </p>
    </div>
  );
}

/**
 * The provider and model that produced a section, in its margin: `<model> · <provider> ·
 * local|hosted`, or `model not recorded` when the ledger holds no row for it.
 */
export function ModelMarker({ marker }: { marker: Marker | null | undefined }) {
  return <MarginNote label={MARGIN_MODEL} text={modelMarker(marker)} part="model-marker" />;
}
