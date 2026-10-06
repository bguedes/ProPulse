import { type ReactNode, useEffect, useRef } from "react";

import { type GenerationApi, SERVER_GENERATION } from "./api/jobs";
import { isHydrated } from "./api/offers";
import { ApplicationBrief } from "./components/ApplicationBrief";
import { AutoPauseNotice } from "./components/AutoPauseNotice";
import { CareersNotice } from "./components/CareersNotice";
import { ChromeHiddenNotice } from "./components/ChromeHiddenNotice";
import { CostCapModal } from "./components/CostCapModal";
import { EmptyState } from "./components/EmptyState";
import { InlineErrorBanner } from "./components/InlineErrorBanner";
import { Masthead } from "./components/Masthead";
import { OfferDetail } from "./components/OfferDetail";
import { OfferRail, type RailHandle } from "./components/OfferRail";
import { OnboardingSurface } from "./components/OnboardingSurface";
import { RegistryProposalsNotice } from "./components/RegistryProposalsNotice";
import { ResizeNotice } from "./components/ResizeNotice";
import { WelcomeLine } from "./components/WelcomeLine";
import { CHECK_AGAIN, CHECKS_UNREAD, checkNotPassed } from "./copy/onboarding";
import { type CostApi, SERVER_COST, useCostMeter } from "./cost/useCostMeter";
import { registerChord } from "./keyboard/chords";
import { type MorningApi, SERVER_MORNING, useMorningList } from "./offers/useMorningList";
import { useRegistryProposals } from "./offers/useRegistryProposals";
import { UrlDeclaredNotice } from "./components/UrlDeclaredNotice";
import {
  type OnboardingApi,
  type OnboardingState,
  SERVER_ONBOARDING,
  useOnboarding,
} from "./onboarding/useOnboarding";
import { SERVER_SETTINGS, type SettingsApi, type ThemeState, useTheme } from "./theme/useTheme";
import { ToastProvider } from "./toast/ToastProvider";

interface AppProps {
  settings?: SettingsApi;
  morning?: MorningApi;
  cost?: CostApi;
  onboarding?: OnboardingApi;
  generation?: GenerationApi;
}

interface DashboardProps {
  theme: ThemeState;
  morning: MorningApi;
  cost: CostApi;
  generation: GenerationApi;
  /** The one-time welcome line, at the top of the main pane. */
  welcome: ReactNode;
  /** The banners of the checks that turned red after onboarding, first in the main pane. */
  gateBanners: ReactNode[];
}

/**
 * The dashboard: the masthead over a 380px rail and the main pane, split by a 1px ink rule.
 * The rail lists the morning's Offers; the main pane shows the selected one, or the empty
 * state when the queue is empty. The cost meter closes the masthead; the cost cap modal opens
 * over the page, without an overlay, when a request is refused by the cap. A failed Watcher run
 * and an unsaved colour mode are error banners at the top of the main pane, each retrying its
 * action; a check that turned red after onboarding comes first, with its remedy and Check again.
 * The careers sites found changed (story 8.5) follow, in one notice that is not an alert, and
 * the employers the overnight probe proposed (story 8.6a), in another, each declared in one
 * click; an Offer whose posting a proposal matched shows it above its paste form.
 * A hydrated Offer's pane is its Application Brief (story 3.9B); a snippet-only one keeps the
 * detail with its paste form, and so does a `fetched` one, with its found posting to confirm
 * (story 8.4b). The shell holds the viewport: the rail and the main pane each
 * scroll on their own, never the window. `g d` focuses the rail's listbox. Mounted once onboarding is complete and never unmounted by a
 * gate read: while a check is red its reads still answer, and only scoring and adapting wait.
 */
function Dashboard({ theme, morning, cost, generation, welcome, gateBanners }: DashboardProps) {
  const list = useMorningList(morning);
  const registry = useRegistryProposals(morning.registry, list.refreshDetail);
  const meter = useCostMeter(cost);
  const wasRunning = useRef(false);
  const rail = useRef<RailHandle>(null);
  const { refresh } = meter;
  useEffect(() => {
    // A manual Watcher run has settled: read the spend again. Its new Offers are only queued
    // for the Scorer, so their hosted spend, if any, shows on a later refresh.
    if (wasRunning.current && !list.running) refresh();
    wasRunning.current = list.running;
  }, [list.running, refresh]);
  useEffect(() => registerChord("g d", () => rail.current?.focusList()), []);
  const empty = list.offers !== null && list.offers.length === 0 && list.listError === null;
  return (
    <>
      <div className="flex h-screen flex-col bg-surface-base text-text-primary">
        <Masthead
          mode={theme.mode}
          onToggle={theme.toggle}
          watcherRunning={list.running}
          watcherStatus={list.watcherStatus}
          onRunWatcher={list.runNow}
          cost={meter.reading}
        />
        <div className="grid min-h-0 flex-1 grid-cols-[var(--spacing-rail)_1fr]">
          <OfferRail
            ref={rail}
            offers={list.offers}
            error={list.listError}
            running={list.running}
            selected={list.selected}
            onSelect={list.select}
            onToggleDream={list.toggleDream}
            onReload={list.reload}
          />
          <main className="min-h-0 min-w-0 overflow-y-auto">
            {gateBanners.length === 0 &&
            list.watcherError === null &&
            theme.error === null &&
            list.careersDegraded.length === 0 &&
            list.chromeHidden === 0 &&
            list.autoPause === null &&
            registry.proposals.length + registry.accepted.length + registry.shadowed.length ===
              0 ? null : (
              <div className="flex flex-col gap-3 px-6 pt-5">
                {gateBanners}
                {list.watcherError === null ? null : (
                  <InlineErrorBanner message={list.watcherError} onRetry={list.runNow} />
                )}
                {theme.error === null ? null : (
                  <InlineErrorBanner message={theme.error} onRetry={theme.retry} />
                )}
                <CareersNotice degraded={list.careersDegraded} />
                <ChromeHiddenNotice count={list.chromeHidden} />
                <AutoPauseNotice pause={list.autoPause} />
                <RegistryProposalsNotice
                  proposals={registry.proposals}
                  accepted={registry.accepted}
                  shadowed={registry.shadowed}
                  busy={registry.busy}
                  error={registry.error}
                  onDeclare={registry.declare}
                  onDismiss={registry.dismiss}
                  onExclude={registry.exclude}
                  onRevoke={registry.revoke}
                />
              </div>
            )}
            {welcome}
            {registry.urlNotice !== null && registry.urlNotice.displayNo === list.selected ? (
              <UrlDeclaredNotice text={registry.urlNotice.text} onDismiss={registry.dismissUrlNotice} />
            ) : null}
            {list.selected !== null &&
            list.detail !== null &&
            isHydrated(list.detail.hydration) ? (
              <ApplicationBrief
                key={list.detail.display_no}
                offer={list.detail}
                brief={list.brief}
                briefError={list.briefError}
                onReloadBrief={list.reloadBrief}
                dreamError={list.dreamError}
                onToggleDream={list.toggleDream}
                onGenerated={list.refreshDetail}
                refreshError={list.refreshError}
                hydratedTick={list.hydratedTick}
                generation={generation}
                matching={list.matching}
                matchError={list.matchError}
                onRejectMatch={list.rejectMatch}
              />
            ) : list.selected !== null ? (
              <OfferDetail
                offer={list.detail}
                error={list.detailError}
                dreamError={list.dreamError}
                onToggleDream={list.toggleDream}
                onReload={list.reloadDetail}
                onGenerated={list.refreshDetail}
                refreshError={list.refreshError}
                hydrating={list.hydrating}
                hydrateError={list.hydrateError}
                onHydrate={list.hydrate}
                hydratedTick={list.hydratedTick}
                generation={generation}
                matching={list.matching}
                matchError={list.matchError}
                noMatchHost={list.noMatchHost}
                onConfirmMatch={list.confirmMatch}
                onRejectMatch={list.rejectMatch}
                registry={registry}
                undeclaredUrl={list.undeclaredUrl}
                onClearUndeclared={list.clearUndeclared}
                onUrlDeclared={list.refreshDetail}
              />
            ) : empty && !list.running ? (
              <EmptyState lastRun={list.lastRun} />
            ) : null}
          </main>
        </div>
      </div>
      {meter.capOpen ? <CostCapModal reading={meter.reading} onDismiss={meter.dismissCap} /> : null}
    </>
  );
}

/**
 * One banner per check that turned red after onboarding (its name, its remedy, Check again), and
 * one when the gate could not be read at all.
 */
function gateBannersOf(first: OnboardingState): ReactNode[] {
  const unread =
    first.gateError === null
      ? []
      : [
          <InlineErrorBanner
            key="unread"
            message={CHECKS_UNREAD}
            onRetry={first.checkAgain}
            retryLabel={CHECK_AGAIN}
          />,
        ];
  return unread.concat(
    first.redChecks.map((check) => (
      <InlineErrorBanner
        key={check.precondition}
        message={checkNotPassed(check.precondition, check.remedy ?? null)}
        onRetry={first.checkAgain}
        retryLabel={CHECK_AGAIN}
      />
    )),
  );
}

/**
 * The Notebook shell. Until onboarding is complete (the gate green and a CV imported), it shows
 * the first-run panels (story 2.8); then the dashboard, with the one-time welcome line when
 * the panels were shown in this session. Once complete, a red check keeps the dashboard with a
 * banner naming it.
 */
export function App({
  settings = SERVER_SETTINGS,
  morning = SERVER_MORNING,
  cost = SERVER_COST,
  onboarding = SERVER_ONBOARDING,
  generation = SERVER_GENERATION,
}: AppProps) {
  const theme = useTheme(settings);
  const first = useOnboarding(onboarding);
  const welcome = first.welcome ? <WelcomeLine onDismiss={first.dismissWelcome} /> : null;
  return (
    <ToastProvider>
      {/* viewport-shell carries no display utility: its media query alone must decide. */}
      <div className="viewport-shell">
        {first.phase === "ready" ? (
          <Dashboard
            theme={theme}
            morning={morning}
            cost={cost}
            generation={generation}
            welcome={welcome}
            gateBanners={gateBannersOf(first)}
          />
        ) : first.phase === "onboarding" ? (
          <OnboardingSurface onboarding={first} />
        ) : (
          <div className="min-h-screen bg-surface-base" />
        )}
      </div>
      <ResizeNotice />
    </ToastProvider>
  );
}
