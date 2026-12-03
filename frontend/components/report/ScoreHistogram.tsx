"use client";

// ScoreHistogram (NUM-853 §3.2): 10 fixed bins 0–100, flat bars, the bin
// containing this call in bronze. No gridlines, no axis labels beyond the
// 0/100 endpoints, hover tooltip only.

import { useTranslations } from "next-intl";
import type { ScoreContext } from "./types";

export function ScoreHistogram({
  context,
  score,
}: {
  context: ScoreContext;
  score: number | null;
}) {
  const t = useTranslations("report");
  const max = Math.max(1, ...context.bins.map((b) => b.count));

  return (
    <div data-testid="score-histogram" className="w-full">
      <div className="flex h-[72px] items-end gap-[3px] border-b border-line">
        {context.bins.map((bin) => {
          const own =
            score != null &&
            score >= bin.lo &&
            (bin.hi === 100 ? score <= bin.hi : score < bin.hi);
          const h = Math.round((bin.count / max) * 64);
          return (
            <div
              key={bin.lo}
              data-testid={own ? "histogram-own-bin" : undefined}
              title={t("histogramTooltip", {
                lo: bin.lo,
                hi: bin.hi,
                count: bin.count,
              })}
              className={`flex-1 rounded-t-[2px] transition-[height] duration-150 ease-out ${
                own ? "bg-bronze" : "bg-line"
              }`}
              style={{ height: `${Math.max(h, bin.count > 0 ? 3 : 0)}px` }}
            />
          );
        })}
      </div>
      <div className="mt-0.5 flex justify-between font-mono text-xs text-ink-faint">
        <span>0</span>
        <span>100</span>
      </div>
    </div>
  );
}
