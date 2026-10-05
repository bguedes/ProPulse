const PARIS_DAY = new Intl.DateTimeFormat("en-CA", {
  timeZone: "Europe/Paris",
  year: "numeric",
  month: "2-digit",
  day: "2-digit",
});

/**
 * The Paris calendar date of an instant, `YYYY-MM-DD`: `2026-10-04T22:30:00Z` is `2026-10-05`.
 * An instant that is no date is answered as written; this never throws.
 */
export function parisDate(at: string): string {
  const moment = new Date(at);
  if (Number.isNaN(moment.getTime())) return at;
  return PARIS_DAY.format(moment);
}

/** Whole days from `at` to `now`; `null` when `at` is no date. */
export function daysSince(at: string, now: Date = new Date()): number | null {
  const moment = new Date(at);
  if (Number.isNaN(moment.getTime())) return null;
  return Math.floor((now.getTime() - moment.getTime()) / 86_400_000);
}
