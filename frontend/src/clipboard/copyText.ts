/**
 * The one way the app writes to the clipboard: `navigator.clipboard.writeText`. The server
 * builds every value; this only writes the text it is given (AD-15: the browser writes, the
 * server assembles).
 */

/** The part of the Clipboard API the app uses; injectable for tests. */
export interface TextClipboard {
  writeText: (text: string) => Promise<void>;
}

/** Why a copy failed when the browser offers no clipboard (an insecure origin, an old engine). */
export const NO_CLIPBOARD = "the browser offers no clipboard here";

function browserClipboard(): TextClipboard | null {
  // `navigator.clipboard` is typed as always present, but is missing on an insecure origin.
  const clipboard = (navigator as { clipboard?: TextClipboard }).clipboard;
  return clipboard ?? null;
}

/**
 * Write `text` to the clipboard.
 *
 * @throws Error naming `NO_CLIPBOARD` when there is no clipboard; the browser's own error when
 *   it refuses the write (no permission, the document not focused).
 */
export async function copyText(
  text: string,
  clipboard: TextClipboard | null = browserClipboard(),
): Promise<void> {
  if (clipboard === null) throw new Error(NO_CLIPBOARD);
  await clipboard.writeText(text);
}
