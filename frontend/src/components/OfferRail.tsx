import { forwardRef, type KeyboardEvent, useEffect, useImperativeHandle, useRef, useState } from "react";

import type { OfferSummary } from "../api/offers";
import { chordPending } from "../keyboard/chords";
import { LISTBOX_LABEL, RAIL_TITLE, railCount } from "../copy/offers";
import { RAIL_LABEL } from "../copy/shell";
import { InlineErrorBanner } from "./InlineErrorBanner";
import { OfferRow } from "./OfferRow";
import { SkeletonRows } from "./SkeletonRows";

interface OfferRailProps {
  offers: OfferSummary[] | null;
  error: string | null;
  running: boolean;
  selected: number | null;
  onSelect: (ref: number) => void;
  onToggleDream: () => void;
  /** Read the queue again, after a failed read. */
  onReload: () => void;
}

/** What the dashboard may ask of the rail: the `g d` chord focuses it. */
export interface RailHandle {
  /** Focus the listbox on the selected Offer, else the first; nothing when it is empty. */
  focusList: () => void;
}

const DREAM_KEY = "s";

/**
 * The left rail: `Watched offers`, the count, then the default queue as a listbox, in the
 * server's order. Roving focus: ↑/↓ move the active option and Home/End jump to the ends,
 * without selecting; Enter or a click selects; `s` toggles the dream flag of the selected row.
 * While a manual Watcher run is in flight, five skeleton rows stand in for the list. A failed
 * read is an error banner whose `Retry` reads the queue again.
 */
export const OfferRail = forwardRef<RailHandle, OfferRailProps>(function OfferRail(
  { offers, error, running, selected, onSelect, onToggleDream, onReload },
  ref,
) {
  const rows = offers ?? [];
  // The active option is tracked by its Offer, so a live re-read that re-orders the queue
  // leaves it on the same row; its last index is the fallback once that Offer left.
  const [active, setActive] = useState<{ no: number | null; index: number }>({
    no: null,
    index: 0,
  });
  const options = useRef<(HTMLDivElement | null)[]>([]);
  const found = rows.findIndex((offer) => offer.display_no === active.no);
  const current = found >= 0 ? found : Math.min(active.index, Math.max(rows.length - 1, 0));
  const activate = (index: number): void =>
    setActive({ no: rows[index]?.display_no ?? null, index });

  useEffect(() => {
    if (selected !== null) setActive((prior) => ({ no: selected, index: prior.index }));
  }, [selected]);

  useEffect(() => {
    options.current = options.current.slice(0, rows.length);
  }, [rows.length]);

  const move = (index: number): void => {
    const target = Math.min(Math.max(index, 0), rows.length - 1);
    if (target < 0) return;
    activate(target);
    options.current[target]?.focus();
  };

  useImperativeHandle(ref, () => ({
    focusList: () => {
      if (running) return;
      const index = rows.findIndex((offer) => offer.display_no === selected);
      move(index >= 0 ? index : 0);
    },
  }));

  const onKeyDown = (event: KeyboardEvent<HTMLDivElement>): void => {
    if (event.altKey || event.ctrlKey || event.metaKey) return;
    const moves: Record<string, number> = {
      ArrowDown: current + 1,
      ArrowUp: current - 1,
      Home: 0,
      End: rows.length - 1,
    };
    const to = moves[event.key];
    if (to !== undefined) {
      event.preventDefault();
      move(to);
      return;
    }
    const row = rows[current];
    if (event.key === "Enter" && row !== undefined) {
      event.preventDefault();
      onSelect(row.display_no);
      return;
    }
    const dream = event.key.toLowerCase() === DREAM_KEY && !event.shiftKey;
    if (dream && selected !== null && !chordPending()) {
      event.preventDefault();
      onToggleDream();
    }
  };

  return (
    <aside
      aria-label={RAIL_LABEL}
      aria-busy={running}
      className="min-h-0 min-w-0 overflow-y-auto border-r border-rule py-masthead-top"
    >
      <div className="mb-1 flex items-baseline justify-between border-b border-dashed border-text-annotation px-5 pb-3">
        <h2 className="font-mono text-section-label text-text-annotation uppercase">{RAIL_TITLE}</h2>
        {offers === null || running || error !== null ? null : (
          <span className="font-mono text-masthead-meta text-text-annotation">
            {railCount(rows.length)}
          </span>
        )}
      </div>
      {error === null ? null : (
        <div className="px-5 py-3">
          <InlineErrorBanner message={error} onRetry={onReload} />
        </div>
      )}
      {running ? (
        <SkeletonRows />
      ) : (
        <div role="listbox" aria-label={LISTBOX_LABEL} onKeyDown={onKeyDown}>
          {rows.map((offer, index) => (
            <OfferRow
              key={offer.display_no}
              ref={(element) => {
                options.current[index] = element;
              }}
              offer={offer}
              selected={offer.display_no === selected}
              active={index === current}
              onPick={() => {
                activate(index);
                onSelect(offer.display_no);
              }}
            />
          ))}
        </div>
      )}
    </aside>
  );
});
