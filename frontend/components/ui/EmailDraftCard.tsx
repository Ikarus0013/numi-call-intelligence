"use client";

import { useState } from "react";
import { useTranslations } from "next-intl";
import { BentoCard } from "@/components/layout/BentoCard";
import { Mail, Copy, Check } from "iconoir-react";

interface Props {
  subject: string;
  body: string;
}

export function EmailDraftCard({ subject, body }: Props) {
  const [copied, setCopied] = useState(false);
  const tCallDetail = useTranslations("callDetail");
  const tCommon = useTranslations("common");

  function handleCopy() {
    const text = `${tCallDetail("subject")}: ${subject}\n\n${body}`;
    navigator.clipboard.writeText(text).then(() => {
      setCopied(true);
      setTimeout(() => setCopied(false), 2000);
    });
  }

  const mailtoHref = `mailto:?subject=${encodeURIComponent(subject)}&body=${encodeURIComponent(body)}`;

  return (
    <BentoCard colSpan={12}>
      <div className="flex items-center justify-between mb-4">
        <div className="text-xs text-gray-400 font-semibold uppercase tracking-wider">
          {tCallDetail("followUpEmail")}
        </div>
        <div className="flex items-center gap-2">
          <button
            onClick={handleCopy}
            className="flex items-center gap-1.5 text-xs text-gray-500 hover:text-gray-900 transition-colors border border-gray-200 rounded-md px-2.5 py-1"
          >
            {copied ? (
              <Check width={12} height={12} className="text-score-green" strokeWidth={2.5} />
            ) : (
              <Copy width={12} height={12} strokeWidth={2} />
            )}
            {copied ? tCommon("copied") : tCommon("copy")}
          </button>
          <a
            href={mailtoHref}
            className="flex items-center gap-1.5 text-xs text-gray-500 hover:text-gray-900 transition-colors border border-gray-200 rounded-md px-2.5 py-1"
          >
            <Mail width={12} height={12} strokeWidth={2} />
            {tCallDetail("openInEmailClient")}
          </a>
        </div>
      </div>
      <div className="space-y-3">
        <div className="flex items-baseline gap-2 bg-gray-50 rounded-lg px-3 py-2">
          <span className="text-xs text-gray-400 font-medium shrink-0">{tCallDetail("subject")}</span>
          <span className="text-sm font-mono text-gray-700">{subject}</span>
        </div>
        <div className="bg-gray-50 rounded-lg px-3 py-3">
          <pre className="text-sm font-mono text-gray-700 whitespace-pre-wrap leading-relaxed">
            {body}
          </pre>
        </div>
      </div>
    </BentoCard>
  );
}
