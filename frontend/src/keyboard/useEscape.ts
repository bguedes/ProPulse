/**
 * Escape as a layered stack (EXPERIENCE.md: Esc dismisses the modal, closes an overlay, exits an
 * inline edit). Each active layer registers with `useEscape(handler, active)`; Escape goes to the
 * most recently activated layer only, and stops there. The cost cap modal is a layer; future
 * overlays and inline edits use the same hook.
 */
import { useEffect, useRef } from "react";

interface Layer {
  run: () => void;
  /** A modal layer (the cost cap modal): single-letter shortcuts behind it wait. */
  modal: boolean;
}

let layers: readonly Layer[] = [];

function onKeyDown(event: KeyboardEvent): void {
  if (event.key !== "Escape" || event.defaultPrevented || event.isComposing) return;
  const top = layers[layers.length - 1];
  if (top === undefined) return;
  event.preventDefault();
  top.run();
}

function push(layer: Layer): () => void {
  if (layers.length === 0) document.addEventListener("keydown", onKeyDown);
  layers = [...layers, layer];
  return () => {
    layers = layers.filter((current) => current !== layer);
    if (layers.length === 0) document.removeEventListener("keydown", onKeyDown);
  };
}

/** The number of active Escape layers (for tests and diagnostics). */
export function escapeDepth(): number {
  return layers.length;
}

/** Whether a modal layer is active: a single-letter shortcut (the overlay's `E`) does nothing then. */
export function modalEscapeActive(): boolean {
  return layers.some((layer) => layer.modal);
}

/**
 * While `active`, make `handler` the top Escape layer; the latest active layer wins. `modal`
 * marks the layer of a modal, which holds the single-letter shortcuts behind it.
 */
export function useEscape(handler: () => void, active = true, modal = false): void {
  const latest = useRef(handler);
  // Assigned during render, so an Escape before the next effect still reaches this handler.
  latest.current = handler;

  useEffect(() => {
    if (!active) return undefined;
    return push({ run: () => latest.current(), modal });
  }, [active, modal]);
}
