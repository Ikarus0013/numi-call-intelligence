"use client";

// NUM-1451 (child of NUM-1449): persistent "recording" indicator (Ruling 2d).
//
// While a silent local capture runs, the operator's own UI must show an
// unmissable recording state and stopping must be one click. This is a fixed,
// always-on-top pill rather than something buried in a modal, so it stays
// visible even if the operator navigates away from the record surface.
//
// Reusable: the browser tab-recorder mounts it while capturing; the future
// on-device desktop engine (NUM-1448) reuses the same primitive.

function formatElapsed(seconds: number): string {
  const m = Math.floor(seconds / 60)
    .toString()
    .padStart(2, "0");
  const s = (seconds % 60).toString().padStart(2, "0");
  return `${m}:${s}`;
}

export function RecordingIndicator({
  elapsed,
  onStop,
  stopping = false,
  label = "Recording",
}: {
  /** Seconds elapsed while capturing. */
  elapsed: number;
  /** One-click stop. Kept as the only affordance so stopping is unambiguous. */
  onStop: () => void;
  /** True while the recording is finishing so the button reflects the wind-down. */
  stopping?: boolean;
  /** Optional context, e.g. the meeting title. */
  label?: string;
}) {
  return (
    <div
      role="status"
      aria-live="polite"
      aria-label={`${label} in progress`}
      className="fixed bottom-5 right-5 z-[60] flex items-center gap-3 rounded-full border border-red-200 bg-white px-4 py-2.5 shadow-lg"
    >
      <span className="relative flex h-2.5 w-2.5" aria-hidden="true">
        <span className="absolute inline-flex h-full w-full animate-ping rounded-full bg-red-400 opacity-75" />
        <span className="relative inline-flex h-2.5 w-2.5 rounded-full bg-red-500" />
      </span>
      <span className="text-sm font-medium text-gray-900">{label}</span>
      <span className="font-mono text-sm tabular-nums text-gray-500">
        {formatElapsed(elapsed)}
      </span>
      <button
        type="button"
        onClick={onStop}
        disabled={stopping}
        className="ml-1 inline-flex items-center gap-1.5 rounded-full bg-red-600 px-3 py-1 text-xs font-medium text-white hover:bg-red-700 disabled:opacity-50"
      >
        <span className="h-2 w-2 rounded-[2px] bg-white" aria-hidden="true" />
        {stopping ? "Stopping…" : "Stop"}
      </button>
    </div>
  );
}
