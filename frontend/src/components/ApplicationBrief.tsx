import { useCallback, useEffect, useId, useRef, useState } from "react";

import { type AnswersApi, SERVER_ANSWERS } from "../api/answers";
import { type ApplicationApi, type BriefApplication, type BriefSubmitted, isMarkable, SERVER_APPLICATION } from "../api/application";
import type { BriefCv, BriefRejection, BriefScore, BriefView } from "../api/brief";
import { type EnsembleApi, SERVER_ENSEMBLE } from "../api/ensemble";
import { type GenerationApi, offerPackagePath, packagePath, SERVER_GENERATION } from "../api/jobs";
import type { OfferDetail as Offer } from "../api/offers";
import { type PackageApi, SERVER_PACKAGE } from "../api/package";
import { type PrefillApi, type PrefillReview, type PrefillStep, SERVER_PREFILL } from "../api/prefill";
import { SERVER_SENT_QUESTION, type SentQuestionApi } from "../api/sentQuestion";
import {
  adaptationMode,
  type CvChoice,
  BRIEF_LOADING,
  briefFileLine,
  checkLabel,
  claimCheckFailed,
  cvFlags,
  cvRejected,
  ensembleFallback,
  languageCheckFailed,
  MARGIN_APPLY,
  MARGIN_LISTING,
  MATCHED,
  MISSED,
  MISSING_KEYWORDS_HEADING,
  NO_ADAPTATION,
  NO_ANSWERS_YET,
  NO_TEXT_YET,
  NOT_SCORED,
  packageVersion,
  scoreLine,
  SECTION_ANSWERS,
  SECTION_CV,
  SECTION_FIELDS,
  SECTION_FIT,
  STAMP,
  STRUCTURE_FAILED,
  structureLine,
  submittedLine,
  targetAts,
  TONE_FLAGS_HEADING,
} from "../copy/brief";
import {
  calendarDay,
  DREAM_BUTTON_NAME,
  DREAM_OFF,
  DREAM_ON,
  NO_OPEN_QUESTION,
  NONE_LISTED,
  PACKAGE_NOT_LINKED,
  REGENERATE_BUSY,
  relevance,
  SEP,
  sourceLabel,
  toneViolation,
} from "../copy/offers";
import { AutoMatchStrip } from "./AutoMatchStrip";
import { BriefRow, BriefSection } from "./BriefSection";
import { type CopyPackage, CopyPackageButton, useCopyPackage } from "./CopyPackageButton";
import { cvPlainLines, CvPreviewCard } from "./CvPreviewCard";
import { EnsembleFallbackNotice } from "./EnsembleFallbackNotice";
import { EnsembleInspector } from "./EnsembleOverlay";
import { FieldAnticipationPanel, fieldClipboardText } from "./FieldAnticipationPanel";
import type { ReadFormApi } from "./FormReadAction";
import { GenerationPanel, goTo, PackageLink } from "./GenerationPanel";
import { InlineErrorBanner } from "./InlineErrorBanner";
import { localDate } from "./localDate";
import { MarkSubmittedButton, useMarkSubmitted } from "./MarkSubmittedButton";
import { MarginNote, ModelMarker } from "./ModelMarker";
import { OpenAnswersGrid } from "./OpenAnswersGrid";
import { PrefillAction } from "./PrefillAction";
import { type SentOpening, SentQuestionPrompt, useSentOpening } from "./SentQuestion";
import { type FollowJob, type RegenerateAnswers, RegenerateBanner } from "./RegenerateAnswers";

type AnswerLine = { field: string; text: string };

function noReject(): void {
  // Without a handler, the posting that confirmed itself is shown and not set aside.
}

function present<T>(value: T | null | undefined): value is T {
  return value !== null && value !== undefined;
}

function keywords(list: readonly string[]): string {
  return list.length === 0 ? NONE_LISTED : list.join(", ");
}

/** The fit rationale's lines, as shown and as copied. */
function fitLines(score: BriefScore): string[] {
  return [
    scoreLine(score.score, score.band),
    score.rationale,
    `${MATCHED}: ${keywords(score.matched)}`,
    `${MISSED}: ${keywords(score.missed)}`,
  ];
}

/** The gates a rejected adaptation failed, named in its banner. */
function rejectionMessage(rejection: BriefRejection): string {
  const failed = [
    rejection.claims_failed ? claimCheckFailed(rejection.findings, rejection.drops) : null,
    present(rejection.detected_language) ? languageCheckFailed(rejection.detected_language) : null,
  ].filter(present);
  return cvRejected(failed);
}

/** What an ok CV still carries, each list only when it holds something. */
interface CvList {
  heading: string;
  items: string[];
}

function cvLists(cv: BriefCv): CvList[] {
  return [
    { heading: TONE_FLAGS_HEADING, items: (cv.tone_violations ?? []).map(toneViolation) },
    { heading: MISSING_KEYWORDS_HEADING, items: cv.missing_keywords ?? [] },
    { heading: STRUCTURE_FAILED, items: (cv.section_regularity.failed ?? []).map(checkLabel) },
  ].filter((list) => list.items.length > 0);
}

/** The CV's flag counts and structure line, under its card. */
function cvMeta(cv: BriefCv): string[] {
  return [
    cvFlags((cv.tone_violations ?? []).length, (cv.missing_keywords ?? []).length),
    structureLine(cv.section_regularity.passed, cv.section_regularity.checks),
  ];
}

/** The CV's meta lines and lists, as copied: `Tone flags: banned phrase: leverage`. */
function cvMetaText(cv: BriefCv): string[] {
  const fallback = cv.ensemble_fallback ?? "";
  return [
    ...(fallback === "" ? [] : [ensembleFallback(fallback)]),
    ...cvMeta(cv),
    ...cvLists(cv).flatMap((list) => list.items.map((item) => `${list.heading.replace(/:$/, "")}: ${item}`)),
  ];
}

/** The answers section's text, as copied: `label: text`, from what is on screen. */
function answersText(lines: readonly AnswerLine[]): string {
  if (lines.length === 0) return NO_OPEN_QUESTION;
  return lines.map((line) => `${line.field}: ${line.text.trim() === "" ? NO_TEXT_YET : line.text}`).join("\n");
}

function FitRationale({ score }: { score: BriefScore | null | undefined }) {
  if (!present(score)) {
    return <p className="font-serif text-body-prose text-text-secondary">{NOT_SCORED}</p>;
  }
  const [line, rationale, matched, missed] = fitLines(score);
  return (
    <div className="font-serif text-body-prose text-text-primary">
      <p className="font-mono text-masthead-meta text-text-secondary">{line}</p>
      <p className="mt-2">{rationale}</p>
      <p className="mt-2">{matched}</p>
      <p>{missed}</p>
    </div>
  );
}

function CvDetails({ cv }: { cv: BriefCv }) {
  return (
    <div data-part="cv-meta" className="mt-2 font-mono text-row-meta text-text-annotation">
      {cvMeta(cv).map((line) => (
        <p key={line}>{line}</p>
      ))}
      {cvLists(cv).map((list) => (
        <div key={list.heading} data-part="cv-list" className="mt-2">
          <p>{list.heading}</p>
          <ul className="font-serif text-body-prose text-text-primary">
            {list.items.map((item, at) => (
              <li key={at}>{item}</li>
            ))}
          </ul>
        </div>
      ))}
    </div>
  );
}

/** Bruno's part in the CV (story 4.5), from its two flags. */
function cvChoice(cv: { overridden?: boolean; unjudged?: boolean }): CvChoice {
  if (cv.overridden === true) return "overridden";
  return cv.unjudged === true ? "unjudged" : null;
}

function AdaptedCv({ brief, navigate }: { brief: BriefView; navigate: (path: string) => void }) {
  const { cv, rejection } = brief;
  if (present(cv)) {
    return (
      <>
        {present(cv.ensemble_fallback) && cv.ensemble_fallback !== "" ? (
          <div className="mb-3">
            <EnsembleFallbackNotice reason={cv.ensemble_fallback} />
          </div>
        ) : null}
        <CvPreviewCard
          cv={cv.cv_document}
          offerTitle={brief.title}
          company={brief.company}
          source={cv.source ?? "baseline"}
          choice={cvChoice(cv)}
        />
        <CvDetails cv={cv} />
        {packagePath(cv.package_url) === null ? (
          <div className="mt-3">
            <InlineErrorBanner message={PACKAGE_NOT_LINKED} />
          </div>
        ) : null}
      </>
    );
  }
  if (present(rejection)) {
    const path = packagePath(rejection.package_url);
    return (
      <div className="flex flex-col items-start gap-3">
        <InlineErrorBanner message={rejectionMessage(rejection)} />
        {path === null ? null : <PackageLink path={path} navigate={navigate} />}
      </div>
    );
  }
  return <p className="font-serif text-body-prose text-text-secondary">{NO_ADAPTATION}</p>;
}

/** The CV section's text, as `Copy section` writes it. */
function cvText(brief: BriefView): string {
  if (present(brief.cv)) {
    const source = brief.cv.source ?? "baseline";
    const lines = cvPlainLines(brief.cv.cv_document, brief.title, brief.company, source, cvChoice(brief.cv));
    return [...lines, ...cvMetaText(brief.cv)].join("\n");
  }
  if (present(brief.rejection)) return rejectionMessage(brief.rejection);
  return NO_ADAPTATION;
}

/** The stamp: its border is decoration, its text is read. */
function Stamp() {
  return (
    <div data-part="stamp" className="absolute top-5 right-6 -rotate-4">
      <span aria-hidden="true" className="absolute inset-0 border-2 border-accent-signal" />
      <p className="relative px-3 py-1 font-serif text-card-title font-bold tracking-[var(--text-section-label--letter-spacing)] text-accent-signal uppercase">
        {STAMP}
      </p>
    </div>
  );
}

interface ApplicationBriefProps {
  /** The Offer's detail: its source, dream flag, listing URL and job, and the header until the Brief is read. */
  offer: Offer;
  /** The Brief read (`GET /api/offers/{ref}/brief`); `null` before it answers or after a failure. */
  brief: BriefView | null;
  briefError: string | null;
  /** Read the Brief again, after a failed read. */
  onReloadBrief: () => void;
  dreamError: string | null;
  onToggleDream: () => void;
  /** Moves after a paste stored for this pick (0 on each new pick): the heading takes focus. */
  hydratedTick?: number;
  generation?: GenerationApi;
  /** Reads the Offer and its Brief again quietly, once a generation ends. */
  onGenerated?: () => void;
  refreshError?: string | null;
  answers?: AnswersApi;
  /** Copy Package's freeze (`POST /api/offers/{ref}/package`). */
  packageApi?: PackageApi;
  /** Mark as submitted (`POST /api/offers/{ref}/application/mark-submitted`). */
  applicationApi?: ApplicationApi;
  /** The latest stored Ensemble run (`GET /api/offers/{ref}/ensemble/latest`), read by the overlay. */
  ensembleApi?: EnsembleApi;
  /** Reads the Offer's form on request (story 6.4, `POST /api/offers/{ref}/form/read`). */
  formReadApi?: ReadFormApi;
  /** Pre-fills the Offer's form from its frozen package (story 6.5, `POST .../form/prefill`). */
  prefillApi?: PrefillApi;
  /** `Tu l'as envoyée ?` once the pre-filled window closed (story 9.6, `.../form/prefill/sent`). */
  sentApi?: SentQuestionApi;
  navigate?: (path: string) => void;
  /** A rejection of the posting that confirmed itself is in flight (story 9.3). */
  matching?: boolean;
  /** Why the last rejection failed. */
  matchError?: string | null;
  /** `Ce n'est pas elle`: the posting that confirmed itself is set aside, the next one proposed. */
  onRejectMatch?: () => void;
}

/**
 * The Application Brief of a hydrated Offer (story 3.9B, DESIGN.md `application-brief-card`), in
 * the main pane, which scrolls it. A sticky header (the file line, the title, the company and
 * location, the facts row with the dream toggle, the URLs in its margin); then, in two columns (a
 * 140px margin holding each section's annotations, a 1px vermillion rule, the prose), the
 * generation panel, the fit rationale, the adapted CV (its source, `baseline` or `Ensemble`, named
 * in the facts row and on its card, under a notice when the Ensemble fell back to the baseline,
 * story 4.3b), the open-ended answers and the expected fields, in that order; the cover letter
 * renders nothing yet. Under the facts row, `Inspect Judge` (key `E`) opens the deliberation
 * overlay (story 4.4), an inline panel hung under the sticky header across the prose column,
 * never a modal, where a kept candidate can be chosen over the Judge's pick (story 4.5; the
 * Brief is then read again, its CV card saying `Ensemble · your choice`). A sticky
 * footer holds the actions that exist once a CV exists: `Copy Package` (key `C`), beside it
 * `Pré-remplir` (stories 6.5, 9.5: read the form, freeze, fill a visible window, hand it over), the package
 * link, the latest package version and, once a package is frozen, `Mark as submitted` (key `M`,
 * confirmed by a second press), replaced by `Submitted · v<N> · <date>` once the Application is
 * marked (the panel keeps its own link otherwise). Every
 * model-produced section names its model in the margin; every section header carries `Copy
 * section`. The `HUMAN · IN · LOOP` stamp shows only when the package is complete and the panel
 * neither starts, reads nor follows a job. While the Brief reads `answers_stale` (story 9.2),
 * the panel offers `Régénérer les réponses` before `Generate again`, and a Copy Package or a
 * pre-fill refused `answers_stale` offers the same action in its banner; the job it starts is
 * followed by the panel. An Offer whose clear match confirmed itself automatically (story 9.3) names
 * that posting under the facts row, its URL a link, with `Ce n'est pas elle` unless the
 * Application is marked submitted; once a package was generated, it asks before setting it aside. The Brief is a region labelled by the Offer's title,
 * each section a region labelled by its header. While the first read is in flight a status line
 * says so; a failed read is a banner with a retry; the header and the generation panel stay.
 */
export function ApplicationBrief({
  offer,
  brief,
  briefError,
  onReloadBrief,
  dreamError,
  onToggleDream,
  hydratedTick = 0,
  generation = SERVER_GENERATION,
  onGenerated,
  refreshError = null,
  answers = SERVER_ANSWERS,
  packageApi = SERVER_PACKAGE,
  applicationApi = SERVER_APPLICATION,
  ensembleApi = SERVER_ENSEMBLE,
  formReadApi,
  prefillApi = SERVER_PREFILL,
  sentApi = SERVER_SENT_QUESTION,
  navigate = goTo,
  matching = false,
  matchError = null,
  onRejectMatch = noReject,
}: ApplicationBriefProps) {
  const titleId = useId();
  const heading = useRef<HTMLHeadingElement>(null);
  const [running, setRunning] = useState(false);
  const onRunningChange = useCallback((next: boolean) => setRunning(next), []);
  // The tick restarts at 0 on each new selection, so only a paste stored for this pick moves it:
  // the Brief may mount before or after that move, and picking from the rail never takes focus.
  useEffect(() => {
    if (hydratedTick > 0) heading.current?.focus();
  }, [hydratedTick]);

  const title = brief?.title ?? offer.title;
  const location = brief === null ? offer.location : brief.location;
  const sub = [brief?.company ?? offer.company, location ?? null].filter(
    (part): part is string => part !== null && part !== "",
  );
  const score = brief === null ? offer.score : (brief.score?.score ?? null);
  const complete = brief !== null && brief.complete === true && !running;
  const packageLink = present(brief?.cv) ? packagePath(brief.cv.package_url) : null;
  // The latest frozen version, known from the Application even without a current CV (a new CV,
  // a re-hydration or a prompt change leaves none): he can still mark what he froze and sent.
  const knownVersion = brief?.application?.package_version ?? brief?.cv?.package_version ?? null;
  const showFooter =
    brief !== null && ((present(brief.cv) && packageLink !== null) || (present(brief.application) && knownVersion !== null));
  const applyUrl = (brief === null ? offer.apply_url : brief.apply_url) ?? "";
  // One Copy Package for the Brief: the footer's button and every driver banner's
  // `Copier le paquet` press the same freeze and clipboard write (story 6.6).
  const copy = useCopyPackage(offer.display_no, packageApi);
  const sentOpening = useSentOpening(); // one per opening of this Brief, whatever remounts below
  // The panel sets it to its own answers-only start; the refusal banners press it (story 9.2).
  const regenerate = useRef<RegenerateAnswers | null>(null);
  const follow = useRef<FollowJob | null>(null);
  const [pressing, setPressing] = useState(false);
  // The panel follows a press's drafting job; without it mounted, the Brief is read again.
  const followDrafting = useCallback(
    (jobId: string) => {
      if (follow.current !== null) follow.current(jobId);
      else onReloadBrief();
    },
    [onReloadBrief],
  );
  const regenerateAnswers: RegenerateAnswers = useCallback(
    () => regenerate.current?.() ?? Promise.resolve(REGENERATE_BUSY),
    [],
  );

  return (
    <section aria-labelledby={titleId} data-part="application-brief" className="flex min-h-full flex-col">
      <header data-part="brief-header" className="sticky top-0 z-10 border-b border-rule bg-surface-base">
        <BriefRow
          margin={
            <>
              <MarginNote label={MARGIN_LISTING} text={offer.listing_url} mono part="listing-url" />
              {applyUrl === "" ? null : (
                <MarginNote label={MARGIN_APPLY} text={applyUrl} mono part="apply-url" />
              )}
            </>
          }
        >
          <div className="relative pt-5 pb-3">
            {complete ? <Stamp /> : null}
            <div data-part="header-content" className={complete ? "pr-stamp" : undefined}>
              <p className="font-mono text-row-meta text-text-annotation">{briefFileLine(offer.display_no)}</p>
              <h2
                id={titleId}
                ref={heading}
                tabIndex={-1}
                className="mt-1 font-serif text-dossier-title text-text-primary"
              >
                {title}
              </h2>
              <p className="mt-1 font-serif text-body-prose text-text-secondary italic">
                {sub.join(` ${SEP} `)}
              </p>
              <div
                data-part="facts"
                className="mt-3 flex flex-wrap items-baseline gap-5 font-mono text-masthead-meta text-text-secondary"
              >
                <span>{relevance(score, offer.paused)}</span>
                <span>{sourceLabel(offer.source)}</span>
                <span>{targetAts(brief?.field_list ?? offer.field_list)}</span>
                <span data-part="adaptation-mode">{adaptationMode(brief?.cv?.source)}</span>
                <button
                  type="button"
                  aria-pressed={offer.is_dream}
                  aria-label={DREAM_BUTTON_NAME}
                  onClick={onToggleDream}
                  className={`cursor-pointer rounded-none border border-rule bg-transparent px-2 py-1 font-mono text-row-meta ${
                    offer.is_dream ? "text-accent-signal" : "text-text-primary"
                  }`}
                >
                  {offer.is_dream ? DREAM_ON : DREAM_OFF}
                </button>
              </div>
              {dreamError === null ? null : (
                <div className="mt-3">
                  <InlineErrorBanner message={dreamError} onRetry={onToggleDream} />
                </div>
              )}
              {present(offer.auto_match) ? (
                <AutoMatchStrip
                  match={offer.auto_match}
                  busy={matching}
                  error={matchError}
                  onReject={onRejectMatch}
                  hasPackage={present(brief?.cv) || knownVersion !== null}
                />
              ) : null}
            </div>
            <EnsembleInspector
              key={`ensemble-${offer.display_no}`}
              displayNo={offer.display_no}
              api={ensembleApi}
              {...(onGenerated === undefined ? {} : { onOverridden: onGenerated })}
            />
          </div>
        </BriefRow>
      </header>
      <div data-part="brief-body" className="flex-1">
        <BriefRow margin={null}>
          <GenerationPanel
            key={`generation-${offer.display_no}`}
            displayNo={offer.display_no}
            job={offer.job}
            api={generation}
            readiness={offer.generation_readiness}
            navigate={navigate}
            showPackageLink={!showFooter}
            onRunningChange={onRunningChange}
            answersStale={brief?.answers_stale === true}
            regenerateAnswers={regenerate}
            followJob={follow}
            {...(onGenerated === undefined ? {} : { onGenerated })}
          />
          {refreshError === null ? null : (
            <div className="mt-5 max-w-[var(--spacing-measure)]">
              <InlineErrorBanner message={refreshError} {...(onGenerated === undefined ? {} : { onRetry: onGenerated })} />
            </div>
          )}
          {brief === null && briefError !== null ? (
            <div className="mt-5 max-w-[var(--spacing-measure)]">
              <InlineErrorBanner message={briefError} onRetry={onReloadBrief} />
            </div>
          ) : null}
          {brief === null && briefError === null ? (
            <p role="status" data-part="brief-loading" className="mt-5 font-mono text-row-meta text-text-annotation">
              {BRIEF_LOADING}
            </p>
          ) : null}
        </BriefRow>
        {brief === null ? null : (
          <BriefSections
            brief={brief}
            answers={answers}
            navigate={navigate}
            formReadApi={formReadApi}
            onRead={onGenerated}
            applyUrl={applyUrl}
            copy={showFooter ? copy : null}
            onRegenerateAnswers={regenerateAnswers}
            pressing={pressing}
          />
        )}
      </div>
      {!showFooter ? null : (
        <BriefFooter
          key={`footer-${offer.display_no}`}
          displayNo={offer.display_no}
          packageLink={offerPackagePath(offer.display_no)}
          knownVersion={knownVersion}
          application={brief.application ?? null}
          prefillReadiness={brief.prefill_readiness}
          prefillStep={brief.prefill_step ?? null}
          prefillReview={brief.prefill_review ?? null}
          draftingFailed={brief.prefill_drafting_failed === true}
          job={brief.job ?? null}
          onPressing={setPressing}
          onDrafting={followDrafting}
          latestPrefill={brief.latest_prefill ?? null}
          prefillApi={prefillApi}
          sentQuestion={brief.sent_question ?? null}
          sentApi={sentApi}
          sentOpening={sentOpening}
          onReloadBrief={onReloadBrief}
          copy={copy}
          applyUrl={applyUrl}
          applicationApi={applicationApi}
          navigate={navigate}
          onRegenerateAnswers={regenerateAnswers}
        />
      )}
    </section>
  );
}

/**
 * The sticky footer, shown while a current CV exists or, without one, while the Application
 * exists and a frozen version is known: `Copy Package` (the server keeps its refusals), the
 * package link (from the Offer's number), and the latest package version, from the Brief read
 * until a copy answers a newer one; then `Mark as submitted` while the Application's status
 * allows it and a package is frozen, or the submitted line once it is marked (from this footer's
 * own mark, else the Brief read). The mark sends the version shown here, the one last copied. A
 * failed copy's or mark's banner sits under them. Copy Package stays after a mark, and it never
 * depends on a read's or a pre-fill's outcome (story 6.6): `copy` is the Brief's one Copy Package.
 */
function BriefFooter({
  displayNo,
  packageLink,
  knownVersion,
  application,
  prefillReadiness,
  prefillStep,
  prefillReview,
  draftingFailed,
  job,
  onPressing,
  onDrafting,
  latestPrefill,
  prefillApi,
  sentQuestion,
  sentApi,
  sentOpening,
  onReloadBrief,
  copy,
  applyUrl,
  applicationApi,
  navigate,
  onRegenerateAnswers,
}: {
  displayNo: number;
  packageLink: string;
  /** The version the Brief read names (the Application's, else the CV's); `null` before the first copy. */
  knownVersion: number | null;
  /** The Application's status and what was marked submitted; `null` when unread or absent. */
  application: BriefApplication | null;
  /** Whether `Pré-remplir le formulaire` may run, as the server says (story 6.5); absent: no action. */
  prefillReadiness: BriefView["prefill_readiness"];
  /** Which pre-fill button shows, as the server says (story 9.5). */
  prefillStep: PrefillStep | null;
  /** The questions drafted after the latest read, to review before the fill (story 9.5). */
  prefillReview: PrefillReview | null;
  /** Hands a press's answers-only job to the generation panel (story 9.5). */
  onDrafting: (jobId: string) => void;
  /** The press's own drafting failed (story 9.5). */
  draftingFailed: boolean;
  /** The Offer's latest job, from the Brief read. */
  job: { job_id: string; status: string } | null;
  /** Told while a press runs, so the field panel's read waits. */
  onPressing: (busy: boolean) => void;
  /** The Application's latest pre-fill outcome, from the Brief read. */
  latestPrefill: NonNullable<BriefView["latest_prefill"]> | null;
  prefillApi: PrefillApi;
  /** `Tu l'as envoyée ?` about the latest pre-fill, from the Brief read (story 9.6). */
  sentQuestion: NonNullable<BriefView["sent_question"]> | null;
  sentApi: SentQuestionApi;
  sentOpening: SentOpening;
  /** Read the Brief again: after an `illegal_transition` (marked elsewhere) or a `package_changed`. */
  onReloadBrief: () => void;
  /** The Brief's Copy Package, shared with the driver banners. */
  copy: CopyPackage;
  /** The employer page, which a pre-fill banner may offer to open. */
  applyUrl: string;
  applicationApi: ApplicationApi;
  navigate: (path: string) => void;
  /** Starts the answers-only job through the generation panel (story 9.2). */
  onRegenerateAnswers: RegenerateAnswers;
}) {
  // A reply is at least as recent as the read it follows; a later read may name a newer one.
  const version =
    copy.version !== null && knownVersion !== null
      ? Math.max(copy.version, knownVersion)
      : (copy.version ?? knownVersion);
  const mark = useMarkSubmitted(displayNo, applicationApi, version, onReloadBrief);
  const submittedRef = useRef<HTMLSpanElement>(null);
  const [sentMarked, setSentMarked] = useState<BriefSubmitted | null>(null);
  // Focus follows a successful mark (the button, or `Oui`): the line replaces the action.
  useEffect(() => {
    if (mark.submitted !== null || sentMarked !== null) submittedRef.current?.focus();
  }, [mark.submitted, sentMarked]);
  const submitted = mark.submitted ?? sentMarked ?? application?.submitted ?? null;
  const markable =
    application !== null && submitted === null && isMarkable(application.status) && version !== null;
  return (
    <footer data-part="brief-footer" className="sticky bottom-0 z-10 border-t border-rule bg-surface-base">
      <BriefRow margin={null}>
        <div className="py-3">
          <div className="flex flex-wrap items-baseline gap-5">
            <CopyPackageButton copy={copy} />
            {prefillReadiness === null || prefillReadiness === undefined ? null : (
              <PrefillAction
                displayNo={displayNo}
                readiness={prefillReadiness}
                latest={latestPrefill}
                api={prefillApi}
                onDone={onReloadBrief}
                applyUrl={applyUrl}
                copy={copy}
                onRegenerateAnswers={onRegenerateAnswers}
                step={prefillStep}
                review={prefillReview}
                onDrafting={onDrafting}
                draftingFailed={draftingFailed}
                job={job}
                onBusyChange={onPressing}
              />
            )}
            <PackageLink path={packageLink} navigate={navigate} />
            {version === null ? null : (
              <span data-part="package-version" className="font-mono text-row-meta text-text-annotation">
                {packageVersion(version)}
              </span>
            )}
            {markable ? <MarkSubmittedButton mark={mark} /> : null}
            {submitted === null ? null : (
              <span
                ref={submittedRef}
                role="status"
                tabIndex={-1}
                data-part="submitted"
                className="font-mono text-row-meta text-text-secondary"
              >
                {submittedLine(submitted.package_version, calendarDay(localDate(submitted.at)))}
              </span>
            )}
          </div>
          <SentQuestionPrompt
            displayNo={displayNo}
            initial={sentQuestion}
            api={sentApi}
            applicationApi={applicationApi}
            acknowledge={prefillApi.acknowledge}
            submitted={submitted !== null}
            opening={sentOpening}
            onMarked={(marked) => {
              setSentMarked(marked);
              onReloadBrief(); // the readiness and the site check follow the mark
            }}
          />
          {copy.error === null ? null : (
            <div className="mt-3 max-w-[var(--spacing-measure)]">
              {copy.stale ? (
                <RegenerateBanner message={copy.error} regenerate={onRegenerateAnswers} onStarted={copy.dismiss} />
              ) : (
                <InlineErrorBanner message={copy.error} onRetry={copy.retry} />
              )}
            </div>
          )}
          {mark.error === null ? null : (
            <div className="mt-3 max-w-[var(--spacing-measure)]">
              <InlineErrorBanner message={mark.error} />
            </div>
          )}
        </div>
      </BriefRow>
    </footer>
  );
}

/** The sections fed by the Brief read, in their fixed order. */
function BriefSections({
  brief,
  answers,
  navigate,
  formReadApi,
  onRead,
  applyUrl,
  copy,
  onRegenerateAnswers,
  pressing,
}: {
  brief: BriefView;
  answers: AnswersApi;
  navigate: (path: string) => void;
  formReadApi?: ReadFormApi | undefined;
  /** Reads the Offer and its Brief again once its form was read. */
  onRead?: (() => void) | undefined;
  /** The employer page, which a read banner may offer to open. */
  applyUrl: string;
  /** The Brief's Copy Package, which a read banner presses; `null` before a package exists. */
  copy: CopyPackage | null;
  /** Starts the answers-only job, offered by a read whose questions changed (story 9.2). */
  onRegenerateAnswers: RegenerateAnswers;
  /** A press runs (story 9.5): the field panel's read waits. */
  pressing: boolean;
}) {
  const score = brief.score;
  const views = present(brief.answers) ? (brief.answers.views ?? []) : null;
  const currentTexts = useRef<(() => AnswerLine[]) | null>(null);
  // The grid sets the reader while it is mounted, which it is whenever this section copies.
  const shownAnswers = (): AnswerLine[] => currentTexts.current?.() ?? [];
  return (
    <>
      <BriefSection
        name={SECTION_FIT}
        margin={present(score) ? <ModelMarker marker={score.marker} /> : null}
        text={() => (present(score) ? fitLines(score).join("\n") : NOT_SCORED)}
      >
        <FitRationale score={score} />
      </BriefSection>
      <BriefSection
        name={SECTION_CV}
        margin={present(brief.cv) ? <ModelMarker marker={brief.cv.marker} /> : null}
        text={() => cvText(brief)}
      >
        <AdaptedCv brief={brief} navigate={navigate} />
      </BriefSection>
      {views === null ? (
        <BriefSection name={SECTION_ANSWERS} text={() => NO_ANSWERS_YET}>
          <p className="font-serif text-body-prose text-text-secondary">{NO_ANSWERS_YET}</p>
        </BriefSection>
      ) : (
        <BriefSection
          name={SECTION_ANSWERS}
          margin={<ModelMarker marker={brief.answers?.marker} />}
          text={() => answersText(shownAnswers())}
        >
          {(action, banner) => (
            <OpenAnswersGrid
              key={`answers-${brief.display_no}`}
              displayNo={brief.display_no}
              answers={views}
              targetLanguage={score?.target_language ?? brief.cv?.target_language ?? null}
              api={answers}
              action={action}
              banner={banner}
              currentTexts={currentTexts}
              newLabels={brief.prefill_review?.drafted ?? []}
            />
          )}
        </BriefSection>
      )}
      <BriefSection
        name={SECTION_FIELDS}
        text={() => brief.field_list.fields.map(fieldClipboardText).join("\n")}
      >
        {(action, banner) => (
          <FieldAnticipationPanel
            key={brief.display_no}
            target={brief.field_list}
            action={action}
            banner={banner}
            reading={{
              displayNo: brief.display_no,
              readability: brief.form_readability,
              ...(formReadApi === undefined ? {} : { api: formReadApi }),
              ...(onRead === undefined ? {} : { onRead }),
              applyUrl,
              copy,
              onRegenerateAnswers,
              pressing,
            }}
          />
        )}
      </BriefSection>

    </>
  );
}
