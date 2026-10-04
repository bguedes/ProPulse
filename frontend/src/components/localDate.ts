/** The browser's local calendar date of an instant: `2026-09-30T22:30:00Z` in Paris is `2026-10-01`. */
export function localDate(at: string): string {
  const moment = new Date(at);
  const month = String(moment.getMonth() + 1).padStart(2, "0");
  const day = String(moment.getDate()).padStart(2, "0");
  return `${moment.getFullYear()}-${month}-${day}`;
}
