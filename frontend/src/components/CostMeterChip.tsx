import type { CostReading, MeterState } from "../api/cost";
import {
  COST_METER,
  COST_MONTH,
  COST_OVER,
  COST_SEP,
  costName,
  formatEur,
  NO_AMOUNT,
} from "../copy/cost";

interface CostMeterChipProps {
  reading: CostReading | null;
}

/** The colour of each state: at-cap and blocked share the over colour. */
const STATE_COLOURS = {
  ok: "text-state-cost-ok",
  approaching: "text-state-cost-warn",
  at_cap: "text-state-cost-over",
  blocked: "text-state-cost-over",
} as const satisfies Record<MeterState, string>;

/**
 * The cost meter on the masthead's trailing edge: `Cost meter · €2.34 / €10.00 · month`, in
 * mono 12px, coloured by the server's state, the numerator struck through when blocked. The
 * amounts are always shown, so colour never carries the state alone; the accessible name
 * states it in words. State changes are instant. A plain element, not a button: the breakdown
 * popover comes with Epic 5.
 */
export function CostMeterChip({ reading }: CostMeterChipProps) {
  const spent = reading === null ? NO_AMOUNT : formatEur(reading.spent_micro_eur);
  const cap = reading === null ? NO_AMOUNT : formatEur(reading.cap_micro_eur);
  const state = reading?.state ?? null;
  const colour = state === null ? STATE_COLOURS.ok : STATE_COLOURS[state];
  return (
    <p
      role="group"
      aria-label={costName(spent, cap, state)}
      data-state={state ?? "unknown"}
      className={`bg-transparent px-2 py-1 font-mono text-masthead-meta ${colour}`}
    >
      <span aria-hidden="true">
        {COST_METER}
        {COST_SEP}
        <b className={state === "blocked" ? "font-bold line-through" : "font-bold"}>{spent}</b>
        {COST_OVER}
        {cap}
        {COST_SEP}
        {COST_MONTH}
      </span>
    </p>
  );
}
