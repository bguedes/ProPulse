/**
 * The one way the app reads the clipboard: `navigator.clipboard.readText`, called only from the
 * click of `Coller l'annonce` (story 9.1), never on load, focus or selection. The text is put in
 * a form for Bruno to store; nothing here stores it.
 */

/** The part of the Clipboard API the read uses; injectable for tests. */
export interface ClipboardReader {
  readText: () => Promise<string>;
}

function browserReader(): ClipboardReader | null {
  // `navigator.clipboard` is typed as always present, but is missing on an insecure origin.
  const clipboard = (navigator as { clipboard?: Partial<ClipboardReader> }).clipboard;
  return typeof clipboard?.readText === "function" ? (clipboard as ClipboardReader) : null;
}

/** The browser's clipboard reader, looked up at the click; `null` when there is none. */
export function defaultReader(): ClipboardReader | null {
  return browserReader();
}

/**
 * The clipboard's text, or `null` when it cannot be read: no clipboard, a refused permission,
 * an empty clipboard, or nothing but whitespace.
 */
export async function readClipboardText(reader: ClipboardReader | null): Promise<string | null> {
  if (reader === null) return null;
  try {
    const text = await reader.readText();
    return typeof text === "string" && text.trim() !== "" ? text : null;
  } catch {
    return null; // refused, or not text: the caller says so in one plain line
  }
}

/** Whether `text` is one `http` or `https` URL alone on its line: it goes to the apply URL. */
export function isSingleUrl(text: string): boolean {
  const line = text.trim();
  return !/\s/.test(line) && /^https?:\/\/[^/?#]+/i.test(line);
}
