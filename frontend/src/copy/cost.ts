/**
 * The cost meter's and the cost cap modal's copy, verbatim. Direct, senior register: no
 * celebration, no "we", no exclamation.
 */
import type { MeterState } from "../api/cost";

const MICRO_PER_CENT = 10_000;
const CENTS_PER_EURO = 100;

export const COST_METER = "Cost meter";
export const COST_MONTH = "month";
export const COST_SEP = " · ";
export const COST_OVER = " / ";
/** An amount never read yet. */
export const NO_AMOUNT = "—";

/**
 * `€2.34` from micro-euros: two decimals, rounded half up, like the server's `format_eur`.
 * Display formatting only; a negative amount (never sent) reads as zero.
 */
export function formatEur(microEur: number): string {
  const cents = Math.floor((Math.max(0, microEur) + MICRO_PER_CENT / 2) / MICRO_PER_CENT);
  const euros = Math.floor(cents / CENTS_PER_EURO);
  const rest = String(cents % CENTS_PER_EURO).padStart(2, "0");
  return `€${euros}.${rest}`;
}

/** What the state adds to the chip's accessible name. */
export const STATE_SUFFIXES = {
  ok: "",
  approaching: ", approaching the cap",
  at_cap: ", cap reached",
  blocked: ", hosted model calls paused",
} as const satisfies Record<MeterState, string>;

/** The chip's accessible name: `€2.34 of €10.00 this month`, then the state. */
export function costName(spent: string, cap: string, state: MeterState | null): string {
  const suffix = state === null ? "" : STATE_SUFFIXES[state];
  return `${spent} of ${cap} this month${suffix}`;
}

export const CAP_TITLE = "Cost cap reached";
export const DISMISS = "Dismiss";

/** The modal's body: the amounts from the latest `GET /api/cost`, then the remedy. */
export function capBody(spent: string, cap: string): string {
  return (
    `This month's spend is ${spent} of ${cap}. The next hosted model call would go over the ` +
    "cap, so hosted calls are paused. Local models, discovery and the dashboard keep working. " +
    "To raise the cap, edit monthly_cap_eur in propulse/config/pricing.toml, then restart " +
    "ProPulse with uv run python -m companion start."
  );
}
