"use client";

// NUM-1101 (SProj3 §11-B, THE HERO): the 3-step first-run welcome for the
// meeting assistant. what Numi does -> how to get a meeting in (bot capture is
// LIVE per NUM-1333: Invite Numi + calendar auto-join, plus record and upload)
// -> what you get back (summary, action items, read-only API). Copy is
// trilingual (EN/NL/DE) via the `meetOnboarding.welcome` namespace.

import { useState } from "react";
import { useTranslations } from "next-intl";
import { Xmark, Microphone, Upload, SparksSolid } from "iconoir-react";

const TOTAL = 3;

export function WelcomeModal({ onDone }: { onDone: () => void }) {
  const t = useTranslations("meetOnboarding.welcome");
  const [step, setStep] = useState(1);

  const icons = [
    <SparksSolid key="i1" width={22} height={22} />,
    <Microphone key="i2" width={22} height={22} />,
    <Upload key="i3" width={22} height={22} />,
  ];
  const title = t(`s${step}Title`);
  const body = t(`s${step}Body`);
  const last = step === TOTAL;

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/40 p-4">
      <div className="w-full max-w-lg rounded-2xl bg-white p-7 shadow-xl">
        <div className="mb-5 flex items-center justify-between">
          <div className="flex items-center gap-1.5">
            {Array.from({ length: TOTAL }, (_, i) => (
              <span
                key={i}
                className={`h-1.5 rounded-full transition-all ${
                  i + 1 === step
                    ? "w-6 bg-bronze-deep"
                    : i + 1 < step
                      ? "w-4 bg-bronze-deep/50"
                      : "w-4 bg-gray-200"
                }`}
              />
            ))}
          </div>
          <button
            onClick={onDone}
            aria-label={t("skip")}
            className="text-gray-400 hover:text-gray-600"
          >
            <Xmark width={18} height={18} />
          </button>
        </div>

        <div className="flex h-11 w-11 items-center justify-center rounded-xl bg-surface text-bronze-deep">
          {icons[step - 1]}
        </div>

        <h2 className="mt-4 text-lg font-semibold text-gray-900">{title}</h2>
        <p className="mt-2 text-sm leading-relaxed text-gray-600">{body}</p>

        <div className="mt-7 flex items-center justify-between">
          <span className="text-xs text-gray-400">
            {t("step", { n: step, total: TOTAL })}
          </span>
          <div className="flex items-center gap-2">
            {step > 1 && (
              <button
                onClick={() => setStep((s) => s - 1)}
                className="rounded-lg px-3.5 py-2 text-sm font-medium text-gray-600 hover:bg-gray-100"
              >
                {t("back")}
              </button>
            )}
            <button
              onClick={() => (last ? onDone() : setStep((s) => s + 1))}
              className="rounded-lg bg-bronze-deep px-4 py-2 text-sm font-medium text-white hover:opacity-90"
            >
              {last ? t("start") : t("next")}
            </button>
          </div>
        </div>
      </div>
    </div>
  );
}
