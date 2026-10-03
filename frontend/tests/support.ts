/**
 * Test doubles: a controllable `prefers-color-scheme` and a scripted settings API.
 */
import { vi } from "vitest";

import type { GateData } from "../src/api/gate";
import type { Theme, ThemeChoice, UiSettings } from "../src/api/settings";
import type { MorningApi } from "../src/offers/useMorningList";
import type { OnboardingApi } from "../src/onboarding/useOnboarding";
import type { SettingsApi } from "../src/theme/useTheme";

export interface FakeColourScheme {
  /** Flip the OS preference and notify the listeners, as an OS change would. */
  set: (dark: boolean) => void;
}

/** Install a `window.matchMedia` whose dark query answers `dark`. */
export function osColourScheme(dark: boolean): FakeColourScheme {
  let matches = dark;
  const listeners = new Set<(event: MediaQueryListEvent) => void>();
  const query = {
    get matches() {
      return matches;
    },
    media: "(prefers-color-scheme: dark)",
    onchange: null,
    addEventListener: (_: string, listener: (event: MediaQueryListEvent) => void) => {
      listeners.add(listener);
    },
    removeEventListener: (_: string, listener: (event: MediaQueryListEvent) => void) => {
      listeners.delete(listener);
    },
    addListener: () => undefined,
    removeListener: () => undefined,
    dispatchEvent: () => true,
  };
  vi.stubGlobal(
    "matchMedia",
    vi.fn(() => query),
  );
  return {
    set: (next: boolean) => {
      matches = next;
      for (const listener of listeners) listener({ matches: next } as MediaQueryListEvent);
    },
  };
}

export interface Deferred<T> {
  promise: Promise<T>;
  resolve: (value: T) => void;
  reject: (reason: unknown) => void;
}

export function deferred<T>(): Deferred<T> {
  let resolve!: (value: T) => void;
  let reject!: (reason: unknown) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

export interface FakeSettings extends SettingsApi {
  saved: Theme[];
}

/** A settings API that reads `stored` and records each save; `failSaves` rejects them. */
export function fakeSettings(
  stored: Theme | null,
  { failSaves = false }: { failSaves?: boolean } = {},
): FakeSettings {
  const saved: Theme[] = [];
  return {
    saved,
    read: () => Promise.resolve<UiSettings>({ theme: stored }),
    save: (theme: Theme) => {
      saved.push(theme);
      return failSaves
        ? Promise.reject(new Error("the encrypted store could not be read or written"))
        : Promise.resolve<ThemeChoice>({ theme });
    },
  };
}

/** A morning list with nothing in it and no run yet: for tests about the shell alone. */
export function quietMorning(): MorningApi {
  const never = (): Promise<never> => Promise.reject(new Error("not used by this test"));
  return {
    list: () => Promise.resolve([]),
    get: never,
    setDream: never,
    hydrate: never,
    confirmMatch: never,
    rejectMatch: never,
    brief: never,
    run: never,
    watcher: () =>
      Promise.resolve({
        source_state: "never_run",
        last_run: null,
        last_successful_pull: null,
        remedy: null,
        schedule_running: false,
        careers_degraded: [],
      }),
  };
}

/** A gate report with every check passed, a CV imported and the welcome already shown. */
export function greenGate(): GateData {
  return {
    green: true,
    checks: [
      { precondition: "keychain", outcome: "pass", resolved: "PROPULSE_DB_KEY" },
      { precondition: "local_inference", outcome: "pass", resolved: "http://127.0.0.1:1234" },
      { precondition: "cv_location", outcome: "pass", resolved: "CV version 1 imported" },
    ],
    hosted: [],
    first_run: { cv_version: 1, welcomed: true },
  };
}

/** An onboarding API for tests about the dashboard: already complete at mount. */
export function greenOnboarding(): OnboardingApi {
  const never = (): Promise<never> => Promise.reject(new Error("not used by this test"));
  const gate = greenGate();
  return {
    initial: gate,
    readGate: () => Promise.resolve(gate),
    startImport: never,
    confirmImport: never,
    discardImport: never,
    saveWelcomed: never,
  };
}
