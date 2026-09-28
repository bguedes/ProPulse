/**
 * The colour-mode state of the shell.
 *
 * - With no stored preference, the OS decides, and later OS changes are followed.
 * - A stored preference (`GET /api/settings/ui`) wins over the OS once it arrives, unless
 *   Bruno already picked in the meantime. The shell stays hidden until that read settles, or
 *   `REVEAL_DEADLINE_MS` pass, so a stored mode never flashes the other one first.
 * - A pick flips `data-theme` in the same tick, then is stored (`PUT`), one save at a time so
 *   the last pick is the one stored; a save that throws or fails never blocks the next one.
 *   Saves settle in order, so the error shown is that of the most recent failed save, until a
 *   later save succeeds. The new mode is kept for the session either way.
 * - `retry` stores the current mode again (the error banner's retry), in the same queue.
 */
import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";

import {
  readUiSettings,
  saveTheme,
  type Theme,
  type ThemeChoice,
  type UiSettings,
} from "../api/settings";
import { NO_ANSWER, themeNotSaved } from "../copy/shell";
import {
  applyTheme,
  DARK_QUERY,
  osTheme,
  otherTheme,
  REVEAL_DEADLINE_MS,
  revealShell,
} from "./theme";

export interface SettingsApi {
  read: () => Promise<UiSettings>;
  save: (theme: Theme) => Promise<ThemeChoice>;
}

export const SERVER_SETTINGS: SettingsApi = {
  read: () => readUiSettings(),
  save: (theme) => saveTheme(theme),
};

export interface ThemeState {
  mode: Theme;
  error: string | null;
  toggle: () => void;
  /** Store the current mode again, after a failed save. */
  retry: () => void;
}

function reason(err: unknown): string {
  return err instanceof Error && err.message !== "" ? err.message : NO_ANSWER;
}

export function useTheme(api: SettingsApi = SERVER_SETTINGS): ThemeState {
  const [mode, setMode] = useState<Theme>(osTheme);
  const [error, setError] = useState<string | null>(null);
  const picked = useRef(false);
  const saves = useRef<Promise<void>>(Promise.resolve());

  useLayoutEffect(() => {
    applyTheme(mode);
  }, [mode]);

  useEffect(() => {
    let live = true;
    const deadline = window.setTimeout(revealShell, REVEAL_DEADLINE_MS);
    const settle = (): void => {
      window.clearTimeout(deadline);
      revealShell();
    };
    Promise.resolve()
      .then(() => api.read())
      .then(
        (stored) => {
          if (live && !picked.current && stored.theme !== null) {
            picked.current = true;
            applyTheme(stored.theme);
            setMode(stored.theme);
          }
          settle();
        },
        () => {
          // No stored preference could be read: the OS keeps deciding. No pick of Bruno's was
          // lost, so there is nothing to report.
          settle();
        },
      );
    return () => {
      live = false;
      window.clearTimeout(deadline);
    };
  }, [api]);

  useEffect(() => {
    const query = window.matchMedia?.(DARK_QUERY);
    if (query === undefined) return undefined;
    const follow = (event: MediaQueryListEvent): void => {
      if (!picked.current) setMode(event.matches ? "lamplight" : "daylight");
    };
    query.addEventListener("change", follow);
    return () => query.removeEventListener("change", follow);
  }, []);

  /** Queue a save of `next`, after every earlier one. */
  const store = useCallback(
    (next: Theme) => {
      const run = (): Promise<void> =>
        Promise.resolve()
          .then(() => api.save(next))
          .then(
            () => setError(null),
            (err: unknown) => setError(themeNotSaved(reason(err))),
          );
      saves.current = saves.current.then(run, run).catch(() => undefined);
    },
    [api],
  );

  const toggle = useCallback(() => {
    const next = otherTheme(mode);
    picked.current = true;
    applyTheme(next);
    setMode(next);
    store(next);
  }, [mode, store]);

  const retry = useCallback(() => store(mode), [mode, store]);

  return { mode, error, toggle, retry };
}
