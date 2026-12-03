"use client";

// NUM-1414: "Get a month free" — placeholder perks/referral surface reached from
// the meeting-assistant sidebar bottom cluster (Whispr-style). Intentionally an
// honest empty state for now: no mock data, no fake counters. Ron: "we are going
// to add stuff here later." When the referral flow lands, it replaces this stub.

import { Gift } from "iconoir-react";
import { useTranslations } from "next-intl";

export default function PerksPage() {
  const t = useTranslations("meetPerks");

  return (
    <div className="mx-auto max-w-3xl">
      <div className="mb-6 flex items-center gap-2">
        <Gift width={20} height={20} className="text-bronze-deep" />
        <h1 className="text-xl font-semibold text-gray-900">{t("title")}</h1>
      </div>

      <div className="flex flex-col items-center justify-center rounded-2xl border border-dashed border-gray-300 bg-white px-6 py-16 text-center">
        <span className="flex h-12 w-12 items-center justify-center rounded-full bg-surface text-bronze-deep">
          <Gift width={24} height={24} />
        </span>
        <span className="mt-4 inline-flex items-center rounded-full bg-surface px-2.5 py-1 font-mono text-[11px] font-semibold uppercase tracking-wide text-gray-500">
          {t("badge")}
        </span>
        <p className="mt-4 text-[15px] font-medium text-gray-900">{t("lead")}</p>
        <p className="mt-2 max-w-md text-[13px] leading-relaxed text-gray-500">
          {t("body")}
        </p>
      </div>
    </div>
  );
}
