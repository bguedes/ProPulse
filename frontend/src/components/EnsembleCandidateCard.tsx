import { useId } from "react";

import type { CandidateView, DiscardedView, DroppedView, EnsembleAdapter } from "../api/ensemble";
import {
  CANDIDATE_NAMES,
  CHOOSE_LABEL,
  CANDIDATE_SUBTITLES,
  candidateBadge,
  discardedBy,
  droppedFor,
  FACTUAL_PRESERVATION,
  KEYWORD_RECALL,
  NARRATIVE_COHERENCE,
  NO_VERDICT,
  NOT_RECORDED,
  SECTION_REGULARITY,
  SELECTED_STAMP,
  TONE_ALIGNMENT,
  VERDICT_LABEL,
} from "../copy/ensemble";
import { GhostButton } from "./GhostButton";
import { Scoreline, type ScorelineValue } from "./Scoreline";

/** One adapter's slot in a run: scored, discarded by a gate, dropped, or not in the record. */
export type CandidateSlot =
  | { adapter: EnsembleAdapter; outcome: "kept"; view: CandidateView }
  | { adapter: EnsembleAdapter; outcome: "discarded"; view: DiscardedView }
  | { adapter: EnsembleAdapter; outcome: "dropped"; view: DroppedView }
  | { adapter: EnsembleAdapter; outcome: "absent" };

/** The five criteria, in their fixed order: three Judge scores, one computed, one enforced. */
function scorelines(view: CandidateView): readonly [string, ScorelineValue][] {
  return [
    [KEYWORD_RECALL, view.keyword_recall ?? null],
    [SECTION_REGULARITY, view.section_header_regularity],
    [NARRATIVE_COHERENCE, view.narrative_coherence ?? null],
    [TONE_ALIGNMENT, view.tone_alignment ?? null],
    [FACTUAL_PRESERVATION, "enforced"],
  ];
}

function outcomeLine(slot: CandidateSlot): string | null {
  switch (slot.outcome) {
    case "discarded":
      return discardedBy(slot.view.failures);
    case "dropped":
      return droppedFor(slot.view.reason);
    case "absent":
      return NOT_RECORDED;
    case "kept":
      return null;
  }
}

/** The winner's stamp: vermillion, paper text, rotated 3deg; its text is read. */
function SelectedStamp() {
  return (
    <p
      data-part="selected-stamp"
      className="absolute -top-2 right-3 rotate-3 bg-accent-signal px-2 py-1 font-mono text-data-tag tracking-stamp text-surface-base"
    >
      {SELECTED_STAMP}
    </p>
  );
}

/** A kept card Bruno may choose (story 4.5): its accessible name, whether it is chosen, the action. */
export interface CardChoice {
  name: string;
  pressed: boolean;
  onChoose: () => void;
}

interface CardProps {
  slot: CandidateSlot;
  /** The selected candidate's treatment: the Judge's winner, or Bruno's choice over it. */
  selected: boolean;
  /** The text label under the subtitle: the winner's, `Your choice`, `Judge's pick`, or none. */
  label?: string | null;
  /** Makes a kept card a button; absent for an outcome card or a read-only overlay. */
  choice?: CardChoice | null;
}

/**
 * The card footer's `Choose` button (story 4.5): a ghost button whose accessible name says which
 * candidate and over what, pressed when the card is the one selected, reachable with Tab and
 * activated with Enter or Space, as a native button is; the card's text stays selectable.
 * Pressing the selected card's button does nothing.
 */
function ChooseButton({ choice }: { choice: CardChoice }) {
  return (
    <div data-part="card-footer" className="mt-3 flex justify-end">
      <GhostButton
        label={CHOOSE_LABEL}
        name={choice.name}
        pressed={choice.pressed}
        part="choose-candidate"
        onClick={() => {
          if (!choice.pressed) choice.onChoose();
        }}
      />
    </div>
  );
}

/**
 * One Ensemble candidate (DESIGN.md `ensemble-candidate-card`), an article named by its serif
 * name: the mono badge (`Candidate A · ATS adapter`), the name and the subtitle; then, for a
 * survivor, the five scorelines and, after a dashed rule, the Judge's one-line verdict in serif
 * italic. A discarded or dropped adapter keeps its slot and states its outcome instead.
 *
 * The selected card (the Judge's winner, or the candidate Bruno chose over it, story 4.5): paper
 * background, a 2px vermillion border, vermillion fills, the rotated `SELECTED` stamp and a
 * visible text label (`Winner, picked by the Judge` or `Your choice`), so the outcome never rests
 * on colour or position. The others: paper-aged, a 1px ink-faded border, ink fills; the Judge's
 * original card, once overruled, keeps the label `Judge's pick`. A kept card Bruno may choose
 * ends with a `Choose` button in its footer.
 */
export function EnsembleCandidateCard({ slot, selected, label = null, choice }: CardProps) {
  const nameId = useId();
  const verdictId = useId();
  const { adapter } = slot;
  const outcome = outcomeLine(slot);
  const frame = selected
    ? "border-2 border-accent-signal bg-surface-base"
    : "border border-text-annotation bg-surface-card";
  return (
    <article
      aria-labelledby={nameId}
      data-part="candidate-card"
      data-adapter={adapter}
      data-winner={selected ? "true" : undefined}
      className={`relative min-w-0 rounded-none px-4 py-3 ${frame}`}
    >
      {selected ? <SelectedStamp /> : null}
      <p className="font-mono text-data-tag text-text-annotation uppercase">{candidateBadge(adapter)}</p>
      <h4 id={nameId} className="mt-1 font-serif text-candidate-name text-text-primary">
        {CANDIDATE_NAMES[adapter]}
      </h4>
      <p className="font-serif text-margin-annotation text-text-secondary italic">{CANDIDATE_SUBTITLES[adapter]}</p>
      {label === null ? null : (
        <p
          data-part="winner-label"
          className={`mt-2 font-mono text-row-meta ${selected ? "text-accent-signal" : "text-text-secondary"}`}
        >
          {label}
        </p>
      )}
      {slot.outcome === "kept" ? (
        <>
          <div data-part="scorelines" className="mt-3 flex flex-col gap-2">
            {scorelines(slot.view).map(([name, value]) => (
              <Scoreline key={name} label={name} value={value} winner={selected} />
            ))}
          </div>
          <div className="mt-3 border-t border-dashed border-text-annotation pt-2">
            <p id={verdictId} className="sr-only">
              {VERDICT_LABEL}
            </p>
            <p
              aria-describedby={verdictId}
              data-part="verdict"
              className="font-serif text-margin-annotation text-text-secondary italic"
            >
              {slot.view.verdict ?? NO_VERDICT}
            </p>
          </div>
        </>
      ) : (
        <p data-part="candidate-outcome" className="mt-3 font-serif text-body-prose text-text-primary">
          {outcome}
        </p>
      )}
      {choice === undefined || choice === null ? null : <ChooseButton choice={choice} />}
    </article>
  );
}
