import { EmptyState } from "./components/EmptyState";
import { Masthead } from "./components/Masthead";
import { OfferDetail } from "./components/OfferDetail";
import { OfferRail } from "./components/OfferRail";
import { ResizeNotice } from "./components/ResizeNotice";
import { type MorningApi, SERVER_MORNING, useMorningList } from "./offers/useMorningList";
import { SERVER_SETTINGS, type SettingsApi, useTheme } from "./theme/useTheme";

interface AppProps {
  settings?: SettingsApi;
  morning?: MorningApi;
}

/**
 * The Notebook shell: the masthead over a 380px rail and the main pane, split by a 1px ink
 * rule. The rail lists the morning's Offers; the main pane shows the selected one, or the
 * empty state when the queue is empty.
 */
export function App({ settings = SERVER_SETTINGS, morning = SERVER_MORNING }: AppProps) {
  const theme = useTheme(settings);
  const list = useMorningList(morning);
  const empty = list.offers !== null && list.offers.length === 0 && list.listError === null;
  return (
    <>
      {/* viewport-shell carries no display utility: its media query alone must decide. */}
      <div className="viewport-shell">
        <div className="flex min-h-screen flex-col bg-surface-base text-text-primary">
          <Masthead
            mode={theme.mode}
            error={theme.error}
            onToggle={theme.toggle}
            watcherRunning={list.running}
            watcherError={list.watcherError}
            watcherStatus={list.watcherStatus}
            onRunWatcher={list.runNow}
          />
          <div className="grid flex-1 grid-cols-[var(--spacing-rail)_1fr]">
            <OfferRail
              offers={list.offers}
              error={list.listError}
              running={list.running}
              selected={list.selected}
              onSelect={list.select}
              onToggleDream={list.toggleDream}
            />
            <main className="min-w-0">
              {list.selected !== null ? (
                <OfferDetail
                  offer={list.detail}
                  error={list.detailError}
                  dreamError={list.dreamError}
                  onToggleDream={list.toggleDream}
                />
              ) : empty && !list.running ? (
                <EmptyState lastRun={list.lastRun} />
              ) : null}
            </main>
          </div>
        </div>
      </div>
      <ResizeNotice />
    </>
  );
}
