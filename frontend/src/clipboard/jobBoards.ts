/**
 * The job boards ProPulse never reads, mirrored from `propulse/domain/job_boards.py` (one
 * denylist; a backend test keeps the two lists equal). Used by `Coller l'annonce` (story 9.1):
 * a lone job-board link is never taken as the apply URL.
 */

export const JOB_BOARD_DOMAINS = [
  "linkedin.com",
  "lnkd.in",
  "indeed.com",
  "indeed.fr",
  "indeed.de",
  "indeed.co.uk",
  "welcometothejungle.com",
  "welcometothejungle.co",
  "glassdoor.com",
  "glassdoor.fr",
  "glassdoor.co.uk",
  "monster.com",
  "monster.fr",
  "apec.fr",
  "hellowork.com",
  "jobteaser.com",
  "otta.com",
  "stepstone.fr",
  "welcomekit.co",
  "wellfound.com",
  "angel.co",
  "cadremploi.fr",
  "francetravail.fr",
  "pole-emploi.fr",
  "meteojob.com",
  "jobijoba.com",
  "talent.com",
  "jooble.org",
  "ziprecruiter.com",
  "xing.com",
] as const;

/** Boards refused under every country domain: `<brand>.<tld>` or `<brand>.<sld>.<cctld>`. */
export const JOB_BOARD_BRANDS = ["indeed", "glassdoor", "stepstone"] as const;
const MAX_SUFFIX_LABEL = 3;

function isOn(host: string, domain: string): boolean {
  return host === domain || host.endsWith(`.${domain}`);
}

function brandOf(host: string): string | null {
  const labels = host.split(".");
  for (const [at, label] of labels.entries()) {
    const rest = labels.slice(at + 1);
    const brand = (JOB_BOARD_BRANDS as readonly string[]).includes(label);
    if (brand && rest.length >= 1 && rest.length <= 2 && rest.every((part) => part.length > 0 && part.length <= MAX_SUFFIX_LABEL)) {
      return [label, ...rest].join(".");
    }
  }
  return null;
}

/** The job board `host` belongs to (`linkedin.com` for `www.linkedin.com`), or `null`. */
export function jobBoardOf(host: string): string | null {
  const normalised = host.replace(/\.+$/, "").toLowerCase();
  return JOB_BOARD_DOMAINS.find((domain) => isOn(normalised, domain)) ?? brandOf(normalised);
}

/** The job board a URL is on, or `null` (not a URL, or not a board). */
export function jobBoardOfUrl(url: string): string | null {
  try {
    return jobBoardOf(new URL(url.trim()).hostname);
  } catch {
    return null; // not a URL: not a board link
  }
}
