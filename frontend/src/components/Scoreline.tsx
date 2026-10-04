import { useId } from "react";

import { ENFORCED, ENFORCED_TEXT, NOT_SCORED_TEXT, NOT_SCORED_VALUE, scoreValue } from "../copy/ensemble";

/** The full scale of a Judge criterion. */
const SCALE_MAX = 100;

/** A scoreline's value: a 0–100 score, `null` when the Judge gave no decision, or `enforced`. */
export type ScorelineValue = number | null | "enforced";

interface ScorelineProps {
  label: string;
  value: ScorelineValue;
  /** The winner's card fills its bars in vermillion; the others in ink. */
  winner: boolean;
}

/** The label / bar / value mini-grid: 130px, 1fr, 28px. */
const SCORELINE_GRID =
  "grid grid-cols-[var(--spacing-scoreline-label)_1fr_var(--spacing-scoreline-value)] items-center gap-2";

type Measured = number | "enforced";

function percent(value: Measured): number {
  if (value === "enforced") return SCALE_MAX;
  return Math.min(SCALE_MAX, Math.max(0, value));
}

function spoken(value: Measured): string {
  return value === "enforced" ? ENFORCED_TEXT : scoreValue(value);
}

/** A criterion the Judge did not score: no meter, an empty track, `n/a` and its reason read. */
function Unscored({ label }: { label: string }) {
  return (
    <div data-part="scoreline" data-unscored="true" className={SCORELINE_GRID}>
      <span className="font-mono text-data-tag text-text-annotation">{label}</span>
      <div aria-hidden="true" data-part="scoreline-bar" className="h-scoreline-bar bg-surface-ruled" />
      <span data-part="scoreline-value" className="text-right font-mono text-data-tag text-text-primary">
        <span aria-hidden="true">{NOT_SCORED_VALUE}</span>
        <span className="sr-only">{NOT_SCORED_TEXT}</span>
      </span>
    </div>
  );
}

/**
 * One Judge criterion on an Ensemble candidate card (DESIGN.md `ensemble-candidate-card`): a
 * three-column mini-grid, a 130px mono label, a 3px paper-ruled track with its fill, a 28px mono
 * value. A scored bar is a `meter` named by its label whose text value is read (`82 out of 100`);
 * the visible number repeats it for sighted readers only. A criterion the Judge did not score
 * (no decision) is no meter at all: an empty track and `n/a`, its reason read. Factual preservation is not a Judge
 * number: a full bar labelled `enforced`, the claim gate's precondition.
 */
export function Scoreline({ label, value, winner }: ScorelineProps) {
  const labelId = useId();
  if (value === null) return <Unscored label={label} />;
  const fill = winner ? "bg-accent-signal" : "bg-text-primary";
  const enforced = value === "enforced";
  return (
    <div data-part="scoreline" className={SCORELINE_GRID}>
      <span id={labelId} className="font-mono text-data-tag text-text-annotation">
        {label}
      </span>
      <div className="flex items-center gap-2">
        <div
          role="meter"
          aria-labelledby={labelId}
          aria-valuemin={0}
          aria-valuemax={SCALE_MAX}
          aria-valuenow={percent(value)}
          aria-valuetext={spoken(value)}
          data-part="scoreline-bar"
          className="h-scoreline-bar flex-1 bg-surface-ruled"
        >
          <div data-part="scoreline-fill" className={`h-full ${fill}`} style={{ width: `${percent(value)}%` }} />
        </div>
        {enforced ? (
          <span aria-hidden="true" data-part="enforced" className="font-mono text-data-tag text-text-secondary">
            {ENFORCED}
          </span>
        ) : null}
      </div>
      <span aria-hidden="true" data-part="scoreline-value" className="text-right font-mono text-data-tag text-text-primary">
        {enforced ? "" : String(value)}
      </span>
    </div>
  );
}
