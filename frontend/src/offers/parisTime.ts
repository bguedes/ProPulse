/**
 * A server timestamp, shown in Europe/Paris as `YYYY-MM-DD HH:mm`. Display formatting only: no
 * date arithmetic happens on the client (AD-17).
 */
const PARIS = new Intl.DateTimeFormat("en-GB", {
  timeZone: "Europe/Paris",
  year: "numeric",
  month: "2-digit",
  day: "2-digit",
  hour: "2-digit",
  minute: "2-digit",
  hourCycle: "h23",
});

/** `2026-09-25T06:00:00Z` → `2026-09-25 08:00`; `null` when the value is not a time. */
export function parisTime(iso: string): string | null {
  const moment = new Date(iso);
  if (Number.isNaN(moment.getTime())) return null;
  const parts = Object.fromEntries(PARIS.formatToParts(moment).map((p) => [p.type, p.value]));
  return `${parts["year"]}-${parts["month"]}-${parts["day"]} ${parts["hour"]}:${parts["minute"]}`;
}
