import { RUN_WATCHER, RUN_WATCHER_NAME } from "../copy/offers";

interface WatcherButtonProps {
  running: boolean;
  onRun: () => void;
}

/** `RUN WATCHER`, in the data-tag style beside the colour-mode toggle; disabled while running. */
export function WatcherButton({ running, onRun }: WatcherButtonProps) {
  return (
    <button
      type="button"
      aria-label={RUN_WATCHER_NAME}
      disabled={running}
      onClick={onRun}
      className="cursor-pointer rounded-none border border-rule bg-transparent px-2 py-1 font-mono text-data-tag text-text-primary uppercase disabled:cursor-default disabled:text-text-annotation"
    >
      {RUN_WATCHER}
    </button>
  );
}
