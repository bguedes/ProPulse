import { PACKAGE_COPIED_LEAD, type ToastMessage, toastText } from "../copy/toast";

/**
 * The toast's live region, always mounted and empty until a success is shown, so a screen
 * reader hears each new message. The line itself (DESIGN.md `toast`): bottom-centre, ink
 * background, paper text, mono data-tag type, a 2px radius; no icon, no motion. It carries
 * reserved copy only, or a typed line: Copy Package's, whose host path keeps its own case (a
 * path is case-sensitive), or the Judge override's (story 4.5); the provider sets and clears it.
 */
export function Toast({ message }: { message: ToastMessage | null }) {
  return (
    <div role="status" data-part="toast-region">
      {message === null ? null : (
        <p
          data-part="toast"
          className="fixed bottom-6 left-1/2 z-10 -translate-x-1/2 rounded-sm bg-text-primary px-4 py-2 font-mono text-data-tag text-surface-base uppercase"
        >
          {typeof message === "string" || message.kind !== "package-copied" ? (
            toastText(message)
          ) : (
            <>
              {PACKAGE_COPIED_LEAD}
              <span data-part="toast-path" className="normal-case">
                {message.hostPath}
              </span>
            </>
          )}
        </p>
      )}
    </div>
  );
}
