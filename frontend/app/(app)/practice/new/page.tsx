"use client";

import { useState } from "react";
import { useRouter } from "next/navigation";
import { useTranslations } from "next-intl";
import { useAuth } from "@/app/context/AuthContext";
import { BentoGrid } from "@/components/layout/BentoGrid";
import { BentoCard } from "@/components/layout/BentoCard";
import { NavArrowLeft } from "iconoir-react";
import { capture } from "@/app/lib/posthog";

const INDUSTRIES = [
  { value: "SaaS / Software", key: "saas" },
  { value: "Fintech", key: "fintech" },
  { value: "E-Commerce", key: "ecommerce" },
  { value: "Retail", key: "retail" },
  { value: "Healthcare", key: "healthcare" },
  { value: "Manufacturing", key: "manufacturing" },
  { value: "Other", key: "other" },
] as const;

const ROLES = [
  { value: "CFO", key: "cfo" },
  { value: "CTO", key: "cto" },
  { value: "VP Sales", key: "vpSales" },
  { value: "Head of IT", key: "headOfIt" },
  { value: "Founder / CEO", key: "founderCeo" },
  { value: "Procurement Manager", key: "procurementManager" },
] as const;

const COMPANY_SIZES = [
  { value: "SMB (1–50)", labelKey: "smb", descriptionKey: "smbDescription" },
  { value: "Mid-Market (51–500)", labelKey: "midMarket", descriptionKey: "midMarketDescription" },
  { value: "Enterprise (500+)", labelKey: "enterprise", descriptionKey: "enterpriseDescription" },
] as const;

const DIFFICULTIES = [
  { value: "easy", labelKey: "easy", descriptionKey: "easyDescription" },
  { value: "medium", labelKey: "medium", descriptionKey: "mediumDescription" },
  { value: "hard", labelKey: "hard", descriptionKey: "hardDescription" },
] as const;

export default function NewPracticeSessionPage() {
  const { token } = useAuth();
  const router = useRouter();
  const t = useTranslations("practice");
  const tIndustries = useTranslations("practice.industries");
  const tRoles = useTranslations("practice.roles");
  const tSizes = useTranslations("practice.companySizes");
  const tCommon = useTranslations("common");

  const [industry, setIndustry] = useState<string>(INDUSTRIES[0].value);
  const [role, setRole] = useState<string>(ROLES[0].value);
  const [companySize, setCompanySize] = useState<string>(COMPANY_SIZES[0].value);
  const [painPoints, setPainPoints] = useState("");
  const [difficulty, setDifficulty] = useState("medium");
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function handleSubmit(e: React.FormEvent) {
    e.preventDefault();
    setSubmitting(true);
    setError(null);

    try {
      const apiUrl = process.env.NEXT_PUBLIC_API_URL;
      const res = await fetch(`${apiUrl}/practice/sessions`, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          ...(token ? { Authorization: `Bearer ${token}` } : {}),
        },
        body: JSON.stringify({
          persona: {
            industry,
            role,
            company_size: companySize,
            pain_points: painPoints,
            difficulty,
          },
        }),
      });

      if (!res.ok) throw new Error("Failed to create session");
      const data = await res.json();
      capture("practice_started", {
        session_id: data.session_id,
        industry,
        role,
        company_size: companySize,
        difficulty,
      });
      router.push(`/practice/${data.session_id}`);
    } catch {
      setError(tCommon("genericError"));
      setSubmitting(false);
    }
  }

  return (
    <div className="animate-fade-in">
      <button
        onClick={() => router.push("/practice")}
        className="text-sm text-gray-400 hover:text-gray-900 transition-colors mb-6 flex items-center gap-1"
      >
        <NavArrowLeft width={14} height={14} /> {t("backToPractice")}
      </button>

      <h1 className="text-lg font-semibold text-gray-900 mb-6">{t("defineProspect")}</h1>

      <form onSubmit={handleSubmit}>
        <BentoGrid className="mb-4">
          <BentoCard colSpan={8}>
            <div className="space-y-6">
              {/* Industry */}
              <div>
                <label className="text-xs text-gray-400 font-semibold uppercase tracking-wider block mb-2">
                  {t("industry")}
                </label>
                <div className="flex flex-wrap gap-2">
                  {INDUSTRIES.map((ind) => (
                    <button
                      key={ind.value}
                      type="button"
                      onClick={() => setIndustry(ind.value)}
                      className={`text-sm px-3 py-1.5 rounded border transition-colors ${
                        industry === ind.value
                          ? "border-blue-500 bg-blue-50 text-blue-600"
                          : "border-gray-200 text-gray-500 hover:border-gray-300"
                      }`}
                    >
                      {tIndustries(ind.key)}
                    </button>
                  ))}
                </div>
              </div>

              {/* Decision maker */}
              <div>
                <label className="text-xs text-gray-400 font-semibold uppercase tracking-wider block mb-2">
                  {t("decisionMaker")}
                </label>
                <div className="flex flex-wrap gap-2">
                  {ROLES.map((r) => (
                    <button
                      key={r.value}
                      type="button"
                      onClick={() => setRole(r.value)}
                      className={`text-sm px-3 py-1.5 rounded border transition-colors ${
                        role === r.value
                          ? "border-blue-500 bg-blue-50 text-blue-600"
                          : "border-gray-200 text-gray-500 hover:border-gray-300"
                      }`}
                    >
                      {tRoles(r.key)}
                    </button>
                  ))}
                </div>
              </div>

              {/* Company size */}
              <div>
                <label className="text-xs text-gray-400 font-semibold uppercase tracking-wider block mb-2">
                  {t("companySize")}
                </label>
                <div className="flex gap-3">
                  {COMPANY_SIZES.map((cs) => (
                    <button
                      key={cs.value}
                      type="button"
                      onClick={() => setCompanySize(cs.value)}
                      className={`flex-1 text-left px-4 py-3 rounded border transition-colors ${
                        companySize === cs.value
                          ? "border-blue-500 bg-blue-50"
                          : "border-gray-200 hover:border-gray-300"
                      }`}
                    >
                      <div
                        className={`text-sm font-medium ${
                          companySize === cs.value ? "text-blue-600" : "text-gray-700"
                        }`}
                      >
                        {tSizes(cs.labelKey)}
                      </div>
                      <div className="text-xs text-gray-400 mt-0.5">{tSizes(cs.descriptionKey)}</div>
                    </button>
                  ))}
                </div>
              </div>

              {/* Pain points */}
              <div>
                <label className="text-xs text-gray-400 font-semibold uppercase tracking-wider block mb-2">
                  {t("painPoints")}
                </label>
                <textarea
                  value={painPoints}
                  onChange={(e) => setPainPoints(e.target.value)}
                  rows={3}
                  placeholder={t("painPointsPlaceholder")}
                  className="w-full text-sm border border-gray-200 rounded px-3 py-2 text-gray-700 placeholder-gray-300 focus:outline-none focus:border-blue-400 resize-none"
                />
              </div>
            </div>
          </BentoCard>

          {/* Difficulty */}
          <BentoCard colSpan={4}>
            <div className="text-xs text-gray-400 font-semibold uppercase tracking-wider mb-3">
              {t("difficulty")}
            </div>
            <div className="space-y-3">
              {DIFFICULTIES.map((d) => (
                <button
                  key={d.value}
                  type="button"
                  onClick={() => setDifficulty(d.value)}
                  className={`w-full text-left px-4 py-3 rounded border transition-colors ${
                    difficulty === d.value
                      ? "border-blue-500 bg-blue-50"
                      : "border-gray-200 hover:border-gray-300"
                  }`}
                >
                  <div
                    className={`text-sm font-medium mb-1 ${
                      d.value === "easy"
                        ? "text-score-green"
                        : d.value === "medium"
                        ? "text-score-amber"
                        : "text-score-red"
                    }`}
                  >
                    {t(d.labelKey)}
                  </div>
                  <div className="text-xs text-gray-400 leading-relaxed">{t(d.descriptionKey)}</div>
                </button>
              ))}
            </div>
          </BentoCard>
        </BentoGrid>

        {error && (
          <div className="text-sm text-score-red mb-4">{error}</div>
        )}

        <button
          type="submit"
          disabled={submitting}
          className="bg-blue-500 hover:bg-blue-600 disabled:opacity-50 text-white text-sm font-medium px-6 py-2.5 rounded transition-colors"
        >
          {submitting ? t("startingCall") : t("startCall")}
        </button>
      </form>
    </div>
  );
}
