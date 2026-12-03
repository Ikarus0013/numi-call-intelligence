"use client";

// NUM-1101 (SProj3 §11-B, THE HERO): persistent first-run progress checklist.
// upload/record a meeting -> open it and read the summary -> copy a summary to
// use it elsewhere -> done. Steps are driven by real state (uploaded is derived
// from the live meetings list, not a stored flag) so the checklist can never
// claim progress the user has not made.

import { useTranslations } from "next-intl";
import { Check, Xmark } from "iconoir-react";

interface Props {
  uploaded: boolean;
  viewed: boolean;
  action: boolean;
  onDismiss: () => void;
}

function Step({ done, label }: { done: boolean; label: string }) {
  return (
    <li className="flex items-center gap-2.5">
      <span
        className={`flex h-5 w-5 shrink-0 items-center justify-center rounded-full ${
          done ? "bg-bronze-deep text-white" : "border border-gray-300 text-transparent"
        }`}
      >
        {done && <Check width={12} height={12} />}
      </span>
      <span className={`text-sm ${done ? "text-gray-400 line-through" : "text-gray-700"}`}>
        {label}
      </span>
    </li>
  );
}

export function OnboardingChecklist({ uploaded, viewed, action, onDismiss }: Props) {
  const t = useTranslations("meetOnboarding.checklist");
  const allDone = uploaded && viewed && action;
  const doneCount = [uploaded, viewed, action].filter(Boolean).length;

  return (
    <div className="mb-6 rounded-xl border border-gray-200/70 bg-paper p-5">
      <div className="mb-3 flex items-start justify-between">
        <div>
          <h2 className="text-sm font-semibold text-gray-900">{t("title")}</h2>
          <p className="mt-0.5 text-xs text-gray-500">
            {allDone ? t("allDone") : t("subtitle")}
          </p>
        </div>
        <div className="flex items-center gap-2">
          <span className="text-xs font-medium text-gray-400">{doneCount}/3</span>
          {allDone && (
            <button
              onClick={onDismiss}
              aria-label={t("dismiss")}
              title={t("dismiss")}
              className="rounded-md p-1 text-gray-400 hover:bg-surface hover:text-gray-700"
            >
              <Xmark width={15} height={15} />
            </button>
          )}
        </div>
      </div>

      <ul className="space-y-2.5">
        <Step done={uploaded} label={t("upload")} />
        <Step done={viewed} label={t("view")} />
        <Step done={action} label={t("action")} />
      </ul>

      {!viewed && (
        <p className="mt-3 text-xs text-gray-400">{t("sampleHint")}</p>
      )}
    </div>
  );
}
