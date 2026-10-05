import { useId, useState } from "react";

import type { FallbackBanner, RemedyCode, WallMarker } from "../api/formRead";
import type { PrefillOutcome } from "../api/prefill";
import {
  ACKNOWLEDGE_ACTION,
  ACKNOWLEDGING,
  bannerName,
  COPY_PACKAGE_ACTION,
  COPY_PACKAGE_COPIED,
  type CopyRoute,
  type DriverAction,
  FALLBACK_SENTENCES,
  type FallbackStatus,
  NO_REMEDY,
  OPEN_PAGE_ACTION,
  PAGE_ACTIONS_HEADING,
  pageActionLine,
  REMEDIES,
  type RemedyPart,
  RETRY_ACTION,
  typedBeforeStop,
  UNKNOWN_TYPED,
  wallLine,
} from "../copy/fallback";
import type { CopyPackage } from "./CopyPackageButton";
import { GHOST_BUTTON_CLASSES, GhostButton } from "./GhostButton";

type PageAction = NonNullable<PrefillOutcome["page_actions"]>[number];

/** One line of a banner: words, or a remedy whose commands and variables are code. */
export type BannerLine = string | readonly RemedyPart[];

/** The host of `url`, or an empty string when it has none. */
export function hostOf(url: string): string {
  try {
    return new URL(url).host;
  } catch {
    return "";
  }
}

/** Whether `url` may be opened as a plain link: an http or https URL with a host. */
export function linkable(url: string): boolean {
  return /^https?:\/\//i.test(url) && hostOf(url) !== "";
}

export interface DriverOutcomeBannerProps {
  action: DriverAction;
  status: FallbackStatus;
  /** The server's classification: its kind, and whether a retry or the page is offered. */
  banner: FallbackBanner;
  remedyCode?: RemedyCode | null | undefined;
  wallMarkers?: readonly WallMarker[] | undefined;
  refusedAs?: string | null | undefined;
  /** What the page did during a fill (`page_acted`), so Bruno knows what to check. */
  pageActions?: readonly PageAction[] | undefined;
  /** The fields a pre-fill typed before it stopped; `null` when the browser did not say. */
  typed?: number | null;
  /** A last sentence of the action's own (a read names the list that stays). */
  note?: string | undefined;
  /** When a stored stop happened and from which version; absent for a fresh one. */
  stamp?: string | undefined;
  /** Just returned by Bruno's press: only a fresh danger is announced as an alert. */
  fresh?: boolean;
  /** The employer page, opened in Bruno's own browser by a plain link. */
  applyUrl: string;
  /** The same action again: the read, or the pre-fill. */
  onRetry?: (() => void) | undefined;
  /** The Brief's Copy Package; `null` where no package can be copied from here. */
  copy?: CopyPackage | null | undefined;
  /** Where the package comes from when `copy` is absent: the Brief, or not yet. */
  copyRoute?: Exclude<CopyRoute, "here">;
  /** Records the site check after the page acted; offered only while it is pending. */
  onAcknowledge?: (() => void) | undefined;
  acknowledging?: boolean;
}

/**
 * The lines a banner says, in order: its sentence, then the remedy, what the wall showed, the
 * fields typed before the stop, and the action's own note.
 */
export function bannerLines({
  action,
  status,
  remedyCode,
  wallMarkers,
  refusedAs,
  typed,
  note,
  applyUrl,
  copy,
  copyRoute = "none",
}: Pick<
  DriverOutcomeBannerProps,
  "action" | "status" | "remedyCode" | "wallMarkers" | "refusedAs" | "typed" | "note" | "applyUrl" | "copy" | "copyRoute"
>): BannerLine[] {
  const route: CopyRoute = copy === null || copy === undefined ? copyRoute : "here";
  const context = { host: hostOf(applyUrl), refusedAs: refusedAs ?? null, route };
  const lines: BannerLine[] = [FALLBACK_SENTENCES[status][action](context)];
  if (status === "driver_unavailable") {
    lines.push(remedyCode === null || remedyCode === undefined ? NO_REMEDY : REMEDIES[remedyCode]);
  }
  const seen = wallLine(wallMarkers ?? []);
  if (seen !== null && (status === "captcha" || status === "login_required" || status === "account_required")) {
    lines.push(seen);
  }
  if (typed === null) lines.push(UNKNOWN_TYPED);
  else if (typed !== undefined && typed > 0) lines.push(typedBeforeStop(typed));
  if (note !== undefined) lines.push(note);
  return lines;
}

function Line({ line }: { line: BannerLine }) {
  if (typeof line === "string") return <p>{line}</p>;
  return (
    <p>
      {line.map((part, at) => ("code" in part ? <code key={at}>{part.code}</code> : <span key={at}>{part.text}</span>))}
    </p>
  );
}

/** The banner's `Copier le paquet`: the footer's own press, busy and result mirrored inline. */
function CopyAction({ copy }: { copy: CopyPackage }) {
  const [pressed, setPressed] = useState(false);
  return (
    <>
      <button
        type="button"
        data-part="driver-outcome-copy"
        aria-busy={copy.busy}
        aria-disabled={copy.busy}
        onClick={() => {
          setPressed(true);
          copy.press();
        }}
        className={`${GHOST_BUTTON_CLASSES} aria-disabled:cursor-default aria-disabled:text-text-annotation`}
      >
        {copy.copied && pressed ? COPY_PACKAGE_COPIED : COPY_PACKAGE_ACTION}
      </button>
      {pressed && copy.error !== null ? (
        <p data-part="driver-outcome-copy-error" className="basis-full font-serif text-body-prose text-text-primary">
          {copy.error}
        </p>
      ) : null}
    </>
  );
}

/**
 * One read's or pre-fill's stop, at the point of failure (story 6.6): inside that action's own
 * block, under its button, named by a visible heading. A `danger` or `transient` stop takes the
 * inline error banner's shape (the vermillion rule, the `!` glyph); a `wall` or a `refusal` is a
 * designed stop, so it takes the notice shape (an ink rule). Only a fresh danger (just returned
 * by Bruno's press) is announced as an alert; a stored or reloaded stop, and every other kind,
 * is a polite status, and a stored one says when it happened and from which version. Neither
 * shape relies on colour alone. It says the status in French, its remedy, what the wall showed
 * or what the page did, then offers `Réessayer` (only when the server allows it: never after the
 * page acted), `J'ai vérifié sur le site de l'employeur` while that check is pending, `Ouvrir la
 * page dans mon navigateur` (a plain link the app never drives) and `Copier le paquet` (the
 * Brief's own Copy Package press, its busy state and result shown here). Without a package to
 * copy here, the sentence says where it comes from instead.
 */
export function DriverOutcomeBanner(props: DriverOutcomeBannerProps) {
  const { action, status, banner, applyUrl, onRetry, copy, pageActions, stamp, onAcknowledge, acknowledging } = props;
  const headingId = useId();
  const alarm = banner.kind === "danger" || banner.kind === "transient";
  const announced = props.fresh === true && banner.kind === "danger";
  const lines = bannerLines(props);
  const rule = alarm ? "border-l-state-error" : "border-l-text-primary";
  const actions = pageActions ?? [];
  return (
    <section
      role={announced ? "alert" : "status"}
      aria-labelledby={headingId}
      data-part="driver-outcome"
      data-kind={banner.kind}
      data-status={status}
      className={`border-l-[length:var(--spacing-banner-rule)] ${rule} bg-surface-card px-4 py-3 font-serif text-body-prose text-text-primary`}
    >
      <h4 id={headingId} data-part="driver-outcome-heading" className="font-mono text-row-meta text-text-primary">
        {alarm ? (
          <span aria-hidden="true" data-part="driver-outcome-glyph" className="mr-2">
            !
          </span>
        ) : null}
        {bannerName(action, status)}
      </h4>
      {stamp === undefined ? null : (
        <p data-part="driver-outcome-stamp" className="font-mono text-row-meta text-text-annotation">
          {stamp}
        </p>
      )}
      <div className="mt-1 min-w-0 break-words">
        {lines.map((line, at) => (
          <Line key={at} line={line} />
        ))}
      </div>
      {status === "page_acted" && actions.length > 0 ? (
        <div data-part="driver-outcome-page-actions" className="mt-1">
          <p className="font-mono text-row-meta text-text-annotation">{PAGE_ACTIONS_HEADING}</p>
          <ul aria-label={PAGE_ACTIONS_HEADING}>
            {actions.map((item, at) => (
              <li key={at}>{pageActionLine(item.kind, item.method ?? null, item.host ?? "")}</li>
            ))}
          </ul>
        </div>
      ) : null}
      <div data-part="driver-outcome-actions" className="mt-2 flex flex-wrap items-baseline gap-3">
        {banner.retry && onRetry !== undefined ? (
          <GhostButton label={RETRY_ACTION} onClick={onRetry} part="driver-outcome-retry" />
        ) : null}
        {onAcknowledge === undefined ? null : (
          <button
            type="button"
            data-part="driver-outcome-acknowledge"
            aria-busy={acknowledging === true}
            aria-disabled={acknowledging === true}
            onClick={() => {
              if (acknowledging !== true) onAcknowledge();
            }}
            className={`${GHOST_BUTTON_CLASSES} aria-disabled:cursor-default aria-disabled:text-text-annotation`}
          >
            {acknowledging === true ? ACKNOWLEDGING : ACKNOWLEDGE_ACTION}
          </button>
        )}
        {banner.open_page && linkable(applyUrl) ? (
          <a
            href={applyUrl}
            target="_blank"
            rel="noopener noreferrer"
            data-part="driver-outcome-open"
            className={`${GHOST_BUTTON_CLASSES} no-underline`}
          >
            {OPEN_PAGE_ACTION}
          </a>
        ) : null}
        {copy === null || copy === undefined ? null : <CopyAction copy={copy} />}
      </div>
    </section>
  );
}
