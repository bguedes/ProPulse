import type { AdaptationSource, CvDocument } from "../api/brief";
import { adaptedFor, type CvChoice, cvTab } from "../copy/brief";
import { SEP } from "../copy/offers";

/** A position's employer and period: `Acme · 2021 – 2024`, or the employer alone. */
function employerLine(employer: string, period: string): string {
  return period === "" ? employer : `${employer} ${SEP} ${period}`;
}

/**
 * The card as plain lines, for `Copy section`: the tab, the name and headline, each position's
 * role, employer and period, its bullets led by `§`, then the caption.
 */
export function cvPlainLines(
  cv: CvDocument,
  title: string,
  company: string,
  source: AdaptationSource = "baseline",
  choice: CvChoice = null,
): string[] {
  const header = [cv.header.name, cv.header.headline ?? ""].filter((line) => line !== "");
  const positions = (cv.experience ?? []).flatMap((entry) => [
    entry.role,
    employerLine(entry.employer, entry.period_text ?? ""),
    ...(entry.bullets ?? []).map((bullet) => `§ ${bullet}`),
  ]);
  return [cvTab(source, choice), ...header, ...positions, adaptedFor(title, company, source, choice)];
}

interface CvPreviewCardProps {
  cv: CvDocument;
  /** The Offer's title and company, named by the caption. */
  offerTitle: string;
  company: string;
  /** Who wrote it, named by the tab and the caption: the baseline (the default) or the Ensemble. */
  source?: AdaptationSource;
  /** Bruno's part in this Ensemble candidate (story 4.5): over the Judge's winner, without one, or none. */
  choice?: CvChoice;
}

/**
 * The adapted CV's excerpt (DESIGN.md `cv-preview-card`): paper-aged, a 1px ink-faded border, a
 * vermillion tab strip at the top-left naming its source (`baseline · adapted`, or
 * `Ensemble · adapted` for the Judge's winner, story 4.3b, `Ensemble · your choice` for the
 * candidate Bruno chose over it, story 4.5), the header name and
 * headline, each position's role (serif bold) and employer (serif italic) with its period, its
 * bullets led by a vermillion `§` hidden from assistive technology, then a dashed divider and
 * the caption naming the Offer it was adapted for.
 */
export function CvPreviewCard({ cv, offerTitle, company, source = "baseline", choice = null }: CvPreviewCardProps) {
  const headline = cv.header.headline ?? "";
  return (
    <div data-part="cv-preview-card" className="border border-text-annotation bg-surface-card">
      <p
        data-part="cv-tab"
        className="inline-block bg-accent-signal px-3 py-1 font-mono text-data-tag text-surface-base uppercase"
      >
        {cvTab(source, choice)}
      </p>
      <div className="px-5 pt-3 pb-4">
        <p className="font-serif text-card-title text-text-primary">{cv.header.name}</p>
        {headline === "" ? null : (
          <p className="font-serif text-body-prose text-text-secondary">{headline}</p>
        )}
        {(cv.experience ?? []).map((entry, index) => (
          <div key={`${entry.employer}-${entry.role}-${index}`} data-part="cv-position" className="mt-4">
            <p className="font-serif text-body-prose font-bold text-text-primary">{entry.role}</p>
            <p className="font-serif text-body-prose text-text-secondary italic">
              {employerLine(entry.employer, entry.period_text ?? "")}
            </p>
            <ul className="mt-1">
              {(entry.bullets ?? []).map((bullet, at) => (
                <li key={at} className="flex gap-2 font-serif text-body-prose text-text-primary">
                  <span aria-hidden="true" data-part="section-glyph" className="text-accent-signal">
                    §
                  </span>
                  <span className="min-w-0">{bullet}</span>
                </li>
              ))}
            </ul>
          </div>
        ))}
        <hr className="mt-4 border-0 border-t border-dashed border-text-annotation" />
        <p data-part="cv-caption" className="mt-2 font-serif text-body-narrative text-text-annotation italic">
          {adaptedFor(offerTitle, company, source, choice)}
        </p>
      </div>
    </div>
  );
}
