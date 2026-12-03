"use client";

/**
 * UsageCard — trial usage card pinned to the sidebar bottom (NUM-813).
 * Replaces the dashboard-header QuotaGauge pill: calls progress bar plus
 * days-left line, with the exact trial end date as a tooltip. Amber/red
 * warning states match the old pill exactly (color = state, not decoration).
 */

import { useTranslations, useLocale } from "next-intl";

import { useQuota, daysLeft } from "@/app/lib/useQuota";

export function UsageCard() {
  const t = useTranslations("usage");
  const locale = useLocale();
  const state = useQuota();

  if (state.kind === "loading") {
    return (
      <div className="mx-2 mb-2 rounded-lg border border-gray-200/70 bg-white px-3 py-2.5 text-[11px] text-gray-400">
        {t("loading")}
      </div>
    );
  }

  if (state.kind === "error") {
    return (
      <div className="mx-2 mb-2 rounded-lg border border-gray-200/70 bg-white px-3 py-2.5 text-[11px] text-gray-400">
        {t("unavailable")}
      </div>
    );
  }

  const { quota } = state;
  const used = quota.calls_processed;
  const limit = quota.calls_limit;
  const days = daysLeft(quota.trial_ends_at);
  const exceeded = limit > 0 && used >= limit;
  const warning = !exceeded && limit > 0 && used >= limit - 1;

  const fillClass = exceeded ? "bg-red-500" : warning ? "bg-amber-500" : "bg-bronze";
  const fillPct = limit > 0 ? Math.min(100, Math.round((used / limit) * 100)) : 0;

  const trialEndDate =
    quota.trial_ends_at && !Number.isNaN(new Date(quota.trial_ends_at).getTime())
      ? new Date(quota.trial_ends_at).toLocaleDateString(
          locale === "de" ? "de-DE" : "en-US",
          { day: "numeric", month: "short", year: "numeric" },
        )
      : null;

  const daysLabel =
    days === null
      ? t("trialNotStarted")
      : days === 0
      ? t("trialEndsToday")
      : t("daysLeft", { days });

  return (
    <div className="mx-2 mb-2 rounded-lg border border-gray-200/70 bg-white px-3 py-2.5">
      <p className="text-[10px] font-medium text-gray-400 uppercase tracking-widest select-none mb-2">
        {t("title")}
      </p>
      <div className="flex items-baseline justify-between mb-1.5">
        <span className="text-[11px] text-gray-600">{t("calls")}</span>
        <span
          className={`text-[11px] font-mono tabular-nums ${
            exceeded ? "text-red-600" : warning ? "text-amber-600" : "text-gray-700"
          }`}
        >
          <span className="font-medium">{used}</span>
          <span className="text-gray-400"> / {limit}</span>
        </span>
      </div>
      <div
        className="h-1.5 rounded-full bg-surface overflow-hidden"
        role="progressbar"
        aria-valuenow={used}
        aria-valuemin={0}
        aria-valuemax={limit}
        aria-label={t("calls")}
      >
        <div
          className={`h-full rounded-full ${fillClass} transition-[width] duration-300`}
          style={{ width: `${fillPct}%` }}
        />
      </div>
      <p
        className={`mt-2 text-[11px] text-gray-500 ${trialEndDate ? "cursor-help" : ""}`}
        title={trialEndDate ? t("trialEndsOn", { date: trialEndDate }) : undefined}
      >
        {daysLabel}
      </p>
    </div>
  );
}
