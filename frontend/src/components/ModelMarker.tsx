import type { ModelMarker as Marker } from "../api/brief";
import { MARGIN_MODEL, modelMarker } from "../copy/brief";
import { UrlText } from "./UrlText";

/**
 * One margin annotation (DESIGN.md `margin-annotation`): a small-caps mono label over serif
 * italic text, or, for a URL, mono selectable text that is a link opening a new tab when it is
 * an `http` or `https` URL (story 9.1).
 */
export function MarginNote({
  label,
  text,
  mono = false,
  part,
}: {
  label: string;
  text: string;
  /** A URL: mono, wrapped anywhere, a link when it is an http(s) URL, else selectable text. */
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
            ? "font-mono text-row-meta break-all text-text-secondary"
            : "font-serif text-body-narrative text-text-annotation italic"
        }
      >
        {mono ? <UrlText url={text} /> : text}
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
