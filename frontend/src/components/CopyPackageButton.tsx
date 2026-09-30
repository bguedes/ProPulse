import { useCallback, useEffect, useRef, useState } from "react";

import { flushAll } from "../answers/flush";
import { reasonOf } from "../api/http";
import type { PackageApi, PackageFrozen } from "../api/package";
import { copyText } from "../clipboard/copyText";
import { COPY_PACKAGE, COPY_PACKAGE_DONE, packageFrozenNotCopied, packageNotCopied } from "../copy/brief";
import { chordPending, chordsHeld, isEditable } from "../keyboard/chords";
import { useToast } from "../toast/ToastProvider";

/** The key that presses Copy Package, in either case and with no modifier; not a chord. */
const COPY_KEY = "c";

/** How long the button reads `Copied` after a successful copy, in milliseconds. */
export const COPIED_MS = 2000;

/** The button's classes: vermillion fill, paper text, ink on hover, square corners. */
const BASE =
  "cursor-pointer rounded-none border px-4 py-3 font-mono text-data-tag text-surface-base uppercase " +
  "hover:border-text-primary hover:bg-text-primary focus-visible:outline-offset-2";
export const COPY_PACKAGE_CLASSES = `${BASE} border-accent-signal bg-accent-signal`;
export const COPIED_CLASSES = `${BASE} border-text-primary bg-text-primary`;

export interface CopyPackage {
  /** Flush the pending edits, freeze the package, write its block; ignored while in flight. */
  press: () => void;
  /**
   * The banner's retry: after a clipboard failure, write the block already frozen again (no
   * flush, no `POST`); otherwise the same as `press`.
   */
  retry: () => void;
  /** A copy is in flight. */
  busy: boolean;
  /** The last copy succeeded less than `COPIED_MS` ago. */
  copied: boolean;
  /** Why the last copy failed, as the banner says it; `null` after a success. */
  error: string | null;
  /** The version the last reply froze; `null` before any reply. */
  version: number | null;
}

/**
 * Copy Package's sequence (story 3.10B): `flushAll()` (which never rejects), then the freeze
 * (`api.copy`, a `POST` through `requestData`), then the clipboard write of the returned block.
 * Only once the clipboard holds the block does the button read `Copied` for `COPIED_MS` and the
 * typed toast name the CV's host path. A press clears the previous `error`; a refusal or a
 * clipboard failure is the new one and ends any `Copied` state (the version still updates when
 * only the clipboard failed). After a clipboard failure the frozen reply is kept, so `retry`
 * writes that block again instead of freezing another version; a `press` always runs the whole
 * sequence. The Application's status never changes.
 */
export function useCopyPackage(displayNo: number, api: PackageApi): CopyPackage {
  const toast = useToast();
  const inFlight = useRef(false);
  const live = useRef(true);
  const serial = useRef(0);
  /** The frozen reply whose block the clipboard refused; `null` otherwise. */
  const unwritten = useRef<PackageFrozen | null>(null);
  const [busy, setBusy] = useState(false);
  const [copiedSerial, setCopiedSerial] = useState<number | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [version, setVersion] = useState<number | null>(null);

  useEffect(() => {
    live.current = true;
    return () => {
      live.current = false;
    };
  }, []);

  useEffect(() => {
    if (copiedSerial === null) return undefined;
    const timer = window.setTimeout(() => setCopiedSerial(null), COPIED_MS);
    return () => window.clearTimeout(timer);
  }, [copiedSerial]);

  const failed = useCallback((message: string): void => {
    if (!live.current) return;
    setError(message);
    setCopiedSerial(null);
  }, []);

  const write = useCallback(
    async (frozen: PackageFrozen): Promise<void> => {
      try {
        await copyText(frozen.block);
      } catch (err) {
        unwritten.current = frozen;
        failed(packageFrozenNotCopied(frozen.package_version, reasonOf(err)));
        return;
      }
      unwritten.current = null;
      if (live.current) {
        serial.current += 1;
        setCopiedSerial(serial.current);
      }
      toast.show({ kind: "package-copied", hostPath: frozen.host_path });
    },
    [failed, toast],
  );

  const freeze = useCallback(async (): Promise<void> => {
    unwritten.current = null;
    await flushAll();
    let frozen: PackageFrozen;
    try {
      frozen = await api.copy(displayNo);
    } catch (err) {
      failed(packageNotCopied(reasonOf(err)));
      return;
    }
    if (live.current) setVersion(frozen.package_version);
    await write(frozen);
  }, [api, displayNo, failed, write]);

  const start = useCallback((work: () => Promise<void>): void => {
    if (inFlight.current) return;
    inFlight.current = true;
    setBusy(true);
    setError(null);
    void work().finally(() => {
      inFlight.current = false;
      if (live.current) setBusy(false);
    });
  }, []);

  const press = useCallback((): void => start(freeze), [start, freeze]);

  const retry = useCallback((): void => {
    const kept = unwritten.current;
    start(kept === null ? freeze : () => write(kept));
  }, [start, freeze, write]);

  return { press, retry, busy, copied: copiedSerial !== null, error, version };
}

/**
 * The Copy Package button (DESIGN.md, the only fully vermillion element): paper text on
 * vermillion, ink on hover, square corners, the focus outline offset outside the fill so it
 * shows. It reads `Copied` on an ink fill for 2 s after a copy, and is never `disabled`: while
 * a copy is in flight it is `aria-busy` and a press does nothing. `C` presses it from anywhere
 * but a text entry, with no modifier held and no chord pending.
 */
export function CopyPackageButton({ copy }: { copy: CopyPackage }) {
  const { press, busy, copied } = copy;
  useEffect(() => {
    // Capture phase: runs before the chord listener settles a pending first key.
    const onKeyDown = (event: KeyboardEvent): void => {
      // An autofill keydown may carry no key; a held key repeats and must not freeze again.
      if (typeof event.key !== "string" || event.repeat) return;
      if (event.key.toLowerCase() !== COPY_KEY || event.isComposing) return;
      if (event.defaultPrevented || event.ctrlKey || event.altKey || event.metaKey) return;
      if (chordPending() || chordsHeld() || isEditable(event.target)) return;
      event.preventDefault();
      press();
    };
    document.addEventListener("keydown", onKeyDown, true);
    return () => document.removeEventListener("keydown", onKeyDown, true);
  }, [press]);

  return (
    <button
      type="button"
      data-part="copy-package"
      aria-busy={busy ? true : undefined}
      aria-keyshortcuts="C"
      onClick={press}
      className={copied ? COPIED_CLASSES : COPY_PACKAGE_CLASSES}
    >
      {copied ? COPY_PACKAGE_DONE : COPY_PACKAGE}
    </button>
  );
}
