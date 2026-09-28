import type { CheckResult, GateData, Precondition } from "../api/gate";
import {
  CHECK_AGAIN,
  CHECKS_LABEL,
  FIRST_RUN_INTRO,
  FIRST_RUN_TITLE,
  NO_ANSWER_TITLE,
} from "../copy/onboarding";
import { BRAND, SUBLINE } from "../copy/shell";
import type { OnboardingState } from "../onboarding/useOnboarding";
import { InlineErrorBanner } from "./InlineErrorBanner";
import { OnboardingCvImport } from "./OnboardingCvImport";
import { OnboardingHosted } from "./OnboardingHosted";
import { OnboardingPanel, type PanelState } from "./OnboardingPanel";

interface OnboardingSurfaceProps {
  onboarding: OnboardingState;
}

/** The state a panel shows: the server's outcome, plus a CV that is present but not imported. */
function panelState(check: CheckResult, gate: GateData): PanelState {
  if (check.outcome === "blocked") return "waiting";
  if (check.outcome === "fail") return "fail";
  const pending =
    check.precondition === "cv_location" &&
    gate.first_run !== null &&
    gate.first_run.cv_version === null;
  return pending ? "import" : "pass";
}

function Panels({ gate, onboarding }: { gate: GateData; onboarding: OnboardingState }) {
  return (
    <div className="mt-6">
      {gate.checks.map((check, index) => {
        const state = panelState(check, gate);
        const before: Precondition | null = gate.checks[index - 1]?.precondition ?? null;
        return (
          <OnboardingPanel
            key={check.precondition}
            check={check}
            state={state}
            previous={before}
            onCheckAgain={onboarding.checkAgain}
          >
            {check.precondition === "local_inference" ? (
              <OnboardingHosted hosted={gate.hosted} />
            ) : null}
            {state === "import" || (state === "pass" && onboarding.cv.state.kind === "confirmed") ? (
              <OnboardingCvImport cv={onboarding.cv} />
            ) : null}
          </OnboardingPanel>
        );
      })}
    </div>
  );
}

/**
 * The first-run surface, shown instead of the dashboard until onboarding is complete: the
 * brand, then (on a first run only) `First run` and its intro, then the three panels in gate
 * order, each blocking the next. A gate that could not be read shows inline, with
 * `Check again`.
 */
export function OnboardingSurface({ onboarding }: OnboardingSurfaceProps) {
  const { gate, gateError, framing } = onboarding;
  return (
    <div className="flex min-h-screen flex-col bg-surface-base text-text-primary">
      <header className="flex items-baseline gap-2 border-b border-rule bg-surface-base px-6 pt-masthead-top pb-3">
        <h1 className="font-serif text-masthead text-text-primary">{BRAND}</h1>
        <span className="font-mono text-data-tag text-text-annotation uppercase">{SUBLINE}</span>
      </header>
      <main
        className="mx-auto w-full max-w-[var(--spacing-measure)] px-6 pt-8 pb-12"
        aria-label={framing ? FIRST_RUN_TITLE : CHECKS_LABEL}
      >
        {framing ? (
          <>
            <h2 className="font-serif text-dossier-title text-text-primary">{FIRST_RUN_TITLE}</h2>
            <p className="mt-2 font-serif text-body-prose text-text-secondary">
              {FIRST_RUN_INTRO}
            </p>
          </>
        ) : null}
        {gateError === null ? null : (
          <div className="mt-6">
            <InlineErrorBanner
              message={`${NO_ANSWER_TITLE}: ${gateError}`}
              onRetry={onboarding.checkAgain}
              retryLabel={CHECK_AGAIN}
            />
          </div>
        )}
        {gate === null ? null : <Panels gate={gate} onboarding={onboarding} />}
      </main>
    </div>
  );
}
