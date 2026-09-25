import { Masthead } from "./components/Masthead";
import { ResizeNotice } from "./components/ResizeNotice";
import { RAIL_LABEL } from "./copy/shell";
import { SERVER_SETTINGS, type SettingsApi, useTheme } from "./theme/useTheme";

interface AppProps {
  settings?: SettingsApi;
}

/**
 * The Notebook shell: the masthead over a 380px rail and the main pane, split by a 1px ink
 * rule. The rail and the main pane are empty landmarks here; the list and the brief fill them.
 */
export function App({ settings = SERVER_SETTINGS }: AppProps) {
  const theme = useTheme(settings);
  return (
    <>
      {/* viewport-shell carries no display utility: its media query alone must decide. */}
      <div className="viewport-shell">
        <div className="flex min-h-screen flex-col bg-surface-base text-text-primary">
          <Masthead mode={theme.mode} error={theme.error} onToggle={theme.toggle} />
          <div className="grid flex-1 grid-cols-[var(--spacing-rail)_1fr]">
            <aside aria-label={RAIL_LABEL} className="border-r border-rule" />
            <main className="min-w-0" />
          </div>
        </div>
      </div>
      <ResizeNotice />
    </>
  );
}
