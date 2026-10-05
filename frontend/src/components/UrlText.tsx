import { useEffect, useRef, useState } from "react";

import { copyText } from "../clipboard/copyText";
import { COPY_URL, copyUrlName, URL_COPIED, URL_NOT_COPIED } from "../copy/offers";
import { linkable } from "./DriverOutcomeBanner";

/** How long the one-word confirmation stays. */
export const COPIED_MS = 2_000;

/**
 * A listing or apply URL as it is shown (story 9.1): a link that opens a new tab, its visible
 * text the URL, when it is an `http` or `https` URL with a host, with a small `copier` button
 * beside it that copies the URL and says so in one word; any other value as plain text,
 * selected whole on a click. The browser follows the link itself: the server fetches nothing,
 * and ProPulse drives nothing.
 */
export function UrlText({
  url,
  copy = copyText,
}: {
  url: string;
  /** Writes the URL to the clipboard; a test hands its own. */
  copy?: (text: string) => Promise<void>;
}) {
  const [said, setSaid] = useState<string | null>(null);
  const timer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  useEffect(() => () => clearTimeout(timer.current), []);
  if (!linkable(url)) return <span className="select-all">{url}</span>;
  const press = (): void => {
    const say = (word: string): void => {
      setSaid(word);
      clearTimeout(timer.current);
      timer.current = setTimeout(() => setSaid(null), COPIED_MS);
    };
    copy(url).then(
      () => say(URL_COPIED),
      () => say(URL_NOT_COPIED),
    );
  };
  return (
    <>
      <a href={url} target="_blank" rel="noopener noreferrer" className="text-text-primary underline">
        {url}
      </a>{" "}
      <button
        type="button"
        lang="fr"
        aria-label={copyUrlName(url)}
        onClick={press}
        data-part="copy-url"
        className="cursor-pointer border-0 bg-transparent p-0 font-mono text-row-meta text-text-annotation underline"
      >
        {COPY_URL}
      </button>{" "}
      {said === null ? null : (
        <span lang="fr" role="status" data-part="url-copied" className="text-text-annotation">
          {said}
        </span>
      )}
    </>
  );
}
