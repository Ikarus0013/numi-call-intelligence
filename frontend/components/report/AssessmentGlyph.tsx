// AssessmentGlyph (NUM-853 §3.4): 18px flat square, mono letter, no pill.
// Both refusal-flavored values ("n/a" = does not apply, not_assessable =
// not enough signal) render the outline dash; the row label tells them
// apart. The bronze corner ↓ marks any downgrade (rater self-downgrade or
// critic) — a demo moment, never hidden.

import type { Assessment } from "./types";

const GLYPHS: Record<string, { letter: string; cls: string }> = {
  yes: { letter: "Y", cls: "bg-verdict-yes text-white" },
  partial: { letter: "P", cls: "bg-verdict-partial text-white" },
  no: { letter: "N", cls: "bg-verdict-no text-white" },
  "n/a": {
    letter: "–",
    cls: "border border-verdict-na text-verdict-na bg-transparent",
  },
  not_assessable: {
    letter: "–",
    cls: "border border-verdict-na text-verdict-na bg-transparent",
  },
};

export function AssessmentGlyph({
  assessment,
  downgraded,
}: {
  assessment: Assessment;
  downgraded?: boolean;
}) {
  const g = GLYPHS[assessment] ?? GLYPHS["n/a"];
  return (
    <span className="relative inline-block shrink-0" data-testid="assessment-glyph" data-assessment={assessment}>
      <span
        aria-hidden="true"
        className={`flex h-[18px] w-[18px] items-center justify-center rounded-sm font-mono text-[11px] font-bold leading-none ${g.cls}`}
      >
        {g.letter}
      </span>
      {downgraded && (
        <span
          data-testid="downgrade-marker"
          className="absolute -right-1.5 -top-1.5 font-mono text-[10px] font-bold leading-none text-bronze"
          aria-hidden="true"
        >
          ↓
        </span>
      )}
    </span>
  );
}
