import { type KeyboardEvent, useEffect, useRef, useState } from "react";

import type { OfferSummary } from "../api/offers";
import { LISTBOX_LABEL, RAIL_TITLE, railCount } from "../copy/offers";
import { RAIL_LABEL } from "../copy/shell";
import { OfferRow } from "./OfferRow";
import { SkeletonRows } from "./SkeletonRows";

interface OfferRailProps {
  offers: OfferSummary[] | null;
  error: string | null;
  running: boolean;
  selected: number | null;
  onSelect: (ref: number) => void;
  onToggleDream: () => void;
}

const DREAM_KEY = "s";

/**
 * The left rail: `Watched offers`, the count, then the default queue as a listbox, in the
 * server's order. Roving focus: ↑/↓ move the active option and Home/End jump to the ends,
 * without selecting; Enter or a click selects; `s` toggles the dream flag of the selected row.
 * While a manual Watcher run is in flight, five skeleton rows stand in for the list.
 */
export function OfferRail({
  offers,
  error,
  running,
  selected,
  onSelect,
  onToggleDream,
}: OfferRailProps) {
  const rows = offers ?? [];
  const [active, setActive] = useState(0);
  const options = useRef<(HTMLDivElement | null)[]>([]);
  const current = Math.min(active, Math.max(rows.length - 1, 0));

  useEffect(() => {
    if (selected === null || offers === null) return;
    const index = offers.findIndex((offer) => offer.display_no === selected);
    if (index >= 0) setActive(index);
  }, [offers, selected]);

  useEffect(() => {
    options.current = options.current.slice(0, rows.length);
  }, [rows.length]);

  const move = (index: number): void => {
    const target = Math.min(Math.max(index, 0), rows.length - 1);
    if (target < 0) return;
    setActive(target);
    options.current[target]?.focus();
  };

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
    if (event.key.toLowerCase() === DREAM_KEY && !event.shiftKey && selected !== null) {
      event.preventDefault();
      onToggleDream();
    }
  };

  return (
    <aside
      aria-label={RAIL_LABEL}
      aria-busy={running}
      className="min-w-0 border-r border-rule py-masthead-top"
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
        <p role="alert" className="px-5 py-3 font-mono text-row-meta text-state-error">
          {error}
        </p>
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
                setActive(index);
                onSelect(offer.display_no);
              }}
            />
          ))}
        </div>
      )}
    </aside>
  );
}
