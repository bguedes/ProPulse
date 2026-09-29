/**
 * The registry of pending answer edits (story 3.8B). The answers grid registers its `flush`
 * while it is mounted; `flushAll()` sends every pending edit at once and resolves when each is
 * saved or failed, never rejecting. The package link awaits it before it navigates, and later
 * stories await it before a freeze, an export or a status transition.
 */

/** Sends a surface's pending edits; resolves once each is saved or failed. */
export type Flush = () => Promise<void>;

const registry = new Set<Flush>();

/** Register `flush`; returns the unregister. */
export function registerFlush(flush: Flush): () => void {
  registry.add(flush);
  return () => {
    registry.delete(flush);
  };
}

/** Run every registered flush at once; resolves when all have settled. */
export async function flushAll(): Promise<void> {
  await Promise.allSettled([...registry].map((flush) => Promise.resolve().then(flush)));
}
