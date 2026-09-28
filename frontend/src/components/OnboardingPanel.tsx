import { type ReactNode, useId } from "react";

import type { CheckResult, Precondition } from "../api/gate";
import {
  CHECK_AGAIN,
  PANEL_STAMPS,
  PANEL_TITLES,
  REMEDY_LABEL,
  waitingFor,
} from "../copy/onboarding";
import { GhostButton } from "./GhostButton";

/** A panel's state: the server's outcome, `blocked` read as waiting, or a CV to import. */
export type PanelState = keyof typeof PANEL_STAMPS;

interface OnboardingPanelProps {
  check: CheckResult;
  state: PanelState;
  /** The panel before this one, which a waiting panel names. */
  previous: Precondition | null;
  onCheckAgain: () => void;
  /** What the panel adds under its check once it is reached (the hosted roles, the import). */
  children?: ReactNode;
}

const STAMP_COLOURS = {
  pass: "text-text-annotation",
  fail: "text-state-error",
  waiting: "text-text-annotation",
  import: "text-text-primary",
} as const satisfies Record<PanelState, string>;

/**
 * One first-run panel: its heading and state stamp, then the check's resolved value and, when
 * red, its remedy verbatim and `Check again`. A waiting panel is collapsed and inert: only its
 * heading and `Waiting for <previous panel>`.
 */
export function OnboardingPanel({
  check,
  state,
  previous,
  onCheckAgain,
  children,
}: OnboardingPanelProps) {
  const titleId = useId();
  const red = state === "fail";
  const frame = red ? "border-l-state-error" : "border-l-transparent";
  return (
    <section
      aria-labelledby={titleId}
      data-precondition={check.precondition}
      data-state={state}
      className={`border-t border-l-2 border-t-rule-faint py-4 pl-4 ${frame}`}
    >
      <div className="flex items-baseline gap-3">
        <h3 id={titleId} className="font-serif text-card-title text-text-primary">
          {PANEL_TITLES[check.precondition]}
        </h3>
        <span className={`font-mono text-data-tag uppercase ${STAMP_COLOURS[state]}`}>
          {PANEL_STAMPS[state]}
        </span>
      </div>
      {state === "waiting" ? (
        <p className="mt-1 font-mono text-masthead-meta text-text-annotation">
          {waitingFor(previous ?? check.precondition)}
        </p>
      ) : (
        <>
          <p className="mt-1 font-mono text-masthead-meta break-words text-text-secondary">
            {check.resolved}
          </p>
          {red && check.remedy !== null && check.remedy !== undefined ? (
            <div className="mt-2 max-w-[var(--spacing-measure)]">
              <p className="font-mono text-section-label text-text-annotation uppercase">
                {REMEDY_LABEL}
              </p>
              <p className="font-serif text-body-prose break-words text-text-primary">
                {check.remedy}
              </p>
            </div>
          ) : null}
          {red ? (
            <div className="mt-3">
              <GhostButton label={CHECK_AGAIN} onClick={onCheckAgain} />
            </div>
          ) : null}
          {children}
        </>
      )}
    </section>
  );
}
