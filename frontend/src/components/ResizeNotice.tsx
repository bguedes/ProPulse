import { RESIZE_MESSAGE } from "../copy/shell";

/**
 * The only thing shown below 1280×800. Always in the document; the `viewport-notice` media
 * queries in `app.css` alone decide whether it, or the shell, is displayed.
 */
export function ResizeNotice() {
  return (
    <p className="viewport-notice bg-surface-base p-6 font-serif text-body-prose text-text-primary">
      {RESIZE_MESSAGE}
    </p>
  );
}
