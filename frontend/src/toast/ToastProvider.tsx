/**
 * The one toast of the app: `ToastProvider` (mounted once, in `App`) and `useToast()`.
 *
 * - `show(message)` accepts only the reserved copy or a typed variant (`ToastMessage`, a closed
 *   union): there is no free-text toast, and no toast for an error but a Judge choice not
 *   recorded after its overlay closed (story 4.5), when no banner is left to say it.
 * - A toast dismisses itself after `TOAST_MS`; a new one replaces the current one, and restarts
 *   the delay, so two never show at once.
 * - The status region is always mounted; only its text changes, so each toast is announced.
 */
import { createContext, type ReactNode, useCallback, useContext, useEffect, useMemo, useRef, useState } from "react";

import { Toast } from "../components/Toast";
import type { ToastMessage } from "../copy/toast";

/** How long a toast stays, in milliseconds. */
export const TOAST_MS = 2000;

export interface ToastApi {
  show: (message: ToastMessage) => void;
}

interface Shown {
  message: ToastMessage;
  /** Increases with each show, so the same message shown twice still restarts the delay. */
  serial: number;
}

const NO_PROVIDER: ToastApi = {
  show: () => {
    throw new Error("useToast() needs a ToastProvider above it");
  },
};

const ToastContext = createContext<ToastApi>(NO_PROVIDER);

export function ToastProvider({ children }: { children: ReactNode }) {
  const [shown, setShown] = useState<Shown | null>(null);
  const serial = useRef(0);

  const show = useCallback((message: ToastMessage) => {
    serial.current += 1;
    setShown({ message, serial: serial.current });
  }, []);

  useEffect(() => {
    if (shown === null) return undefined;
    const timer = window.setTimeout(() => setShown(null), TOAST_MS);
    return () => window.clearTimeout(timer);
  }, [shown]);

  const api = useMemo<ToastApi>(() => ({ show }), [show]);
  return (
    <ToastContext.Provider value={api}>
      {children}
      <Toast message={shown?.message ?? null} />
    </ToastContext.Provider>
  );
}

/** The app's toast; `show` takes reserved copy or the typed Copy Package variant only. */
export function useToast(): ToastApi {
  return useContext(ToastContext);
}
