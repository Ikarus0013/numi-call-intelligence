"use client";

import { useState, useEffect } from "react";
import Link from "next/link";
import { useAuth } from "@/app/context/AuthContext";
import { BentoGrid } from "@/components/layout/BentoGrid";
import { BentoCard } from "@/components/layout/BentoCard";
import { ScoreBadge } from "@/components/ui/ScoreBadge";
import { Skeleton } from "@/components/ui/Skeleton";
import { Upload, Xmark, Check } from "iconoir-react";
import { useLocale, useTranslations } from "next-intl";

type TrainingCategory = "onboarding" | "objection_handling" | "discovery" | "closing";
type ActiveTab = "all" | TrainingCategory;

interface TrainingCall {
  call_id: string;
  training_title: string;
  rep_name: string | null;
  call_date: string | null;
  duration_seconds: number | null;
  training_category: TrainingCategory | null;
  overall_score: number | null;
  status: string;
}

const CATEGORY_COLORS: Record<TrainingCategory, string> = {
  onboarding: "bg-purple-100 text-purple-700",
  objection_handling: "bg-amber-100 text-amber-700",
  discovery: "bg-blue-100 text-blue-700",
  closing: "bg-green-100 text-green-700",
};

function formatDuration(seconds: number | null): string {
  if (seconds == null) return "—";
  const m = Math.floor(seconds / 60);
  const s = seconds % 60;
  return `${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}`;
}

function formatCardDate(dateStr: string | null, locale: string): string {
  if (!dateStr) return "—";
  const date = new Date(dateStr);
  if (isNaN(date.getTime())) return dateStr;
  return date.toLocaleDateString(locale === "de" ? "de-DE" : "en-US", {
    day: "2-digit",
    month: "short",
    year: "numeric",
  });
}

function TrainingCard({
  call,
  locale,
  categoryLabel,
  anonymousLabel,
  href,
}: {
  call: TrainingCall;
  locale: string;
  categoryLabel: (cat: TrainingCategory) => string;
  anonymousLabel: string;
  href: string;
}) {
  return (
    <Link
      href={href}
      className="block text-left bg-white border border-gray-200 rounded-xl p-4 hover:border-blue-200 hover:shadow-sm transition-all group w-full"
    >
      <div className="flex items-start justify-between gap-2 mb-2">
        <h3 className="text-sm font-medium text-gray-900 leading-snug group-hover:text-blue-600 transition-colors">
          {call.training_title}
        </h3>
        {call.overall_score != null && (
          <ScoreBadge score={call.overall_score} size="sm" />
        )}
      </div>

      {call.training_category && (
        <span
          className={`inline-block text-xs font-medium px-2 py-0.5 rounded-full mb-3 ${
            CATEGORY_COLORS[call.training_category]
          }`}
        >
          {categoryLabel(call.training_category)}
        </span>
      )}

      <div className="flex items-center justify-between text-xs text-gray-400 font-mono mt-auto">
        <span>{call.rep_name ?? anonymousLabel}</span>
        <span>{formatDuration(call.duration_seconds)}</span>
      </div>
      <div className="text-xs text-gray-400 mt-0.5 font-mono">
        {formatCardDate(call.call_date, locale)}
      </div>
    </Link>
  );
}

export default function TrainingPage() {
  const { isManager, token } = useAuth();
  const locale = useLocale();
  const t = useTranslations("training");

  const TABS: { value: ActiveTab; labelKey: string }[] = [
    { value: "all", labelKey: "tabAll" },
    { value: "onboarding", labelKey: "tabOnboarding" },
    { value: "objection_handling", labelKey: "tabObjectionHandling" },
    { value: "discovery", labelKey: "tabDiscovery" },
    { value: "closing", labelKey: "tabClosing" },
  ];

  const categoryLabel = (cat: TrainingCategory): string => {
    switch (cat) {
      case "onboarding": return t("tabOnboarding");
      case "objection_handling": return t("tabObjectionHandling");
      case "discovery": return t("tabDiscovery");
      case "closing": return t("tabClosing");
    }
  };

  const [calls, setCalls] = useState<TrainingCall[]>([]);
  const [loading, setLoading] = useState(true);
  const [activeTab, setActiveTab] = useState<ActiveTab>("all");
  const [showUpload, setShowUpload] = useState(false);

  const apiUrl = process.env.NEXT_PUBLIC_API_URL;

  useEffect(() => {
    const headers: HeadersInit = token ? { Authorization: `Bearer ${token}` } : {};
    fetch(`${apiUrl}/training`, { headers })
      .then((r) => (r.ok ? r.json() : Promise.reject()))
      .then((data) => {
        // API returns { calls: [...], total: N }
        const raw: Record<string, unknown>[] = Array.isArray(data.calls) ? data.calls
          : Array.isArray(data) ? data
          : [];
        setCalls(raw.map((c) => ({
          call_id: c.call_id as string,
          training_title: (c.training_title as string) ?? "—",
          rep_name: (c.uploaded_by as string | null) ?? null,
          call_date: (c.call_date as string | null) ?? null,
          duration_seconds: (c.duration_seconds as number | null) ?? null,
          training_category: (c.training_category as TrainingCategory | null) ?? null,
          overall_score: (c.score as number | null) ?? null,
          status: (c.status as string) ?? "done",
        })));
      })
      .catch(() => setCalls([]))
      .finally(() => setLoading(false));
  }, [apiUrl, token]);

  const filtered =
    activeTab === "all"
      ? calls
      : calls.filter((c) => c.training_category === activeTab);

  return (
    <div className="animate-fade-in">
      <div className="mb-6 flex items-center justify-between">
        <h1 className="text-xl font-semibold text-gray-900">{t("title")}</h1>
        {isManager && (
          <button
            onClick={() => setShowUpload(true)}
            className="flex items-center gap-2 bg-blue-600 hover:bg-blue-500 text-white text-sm px-4 py-2 rounded-md transition-colors font-medium"
          >
            <Upload width={14} height={14} />
            {t("uploadCall")}
          </button>
        )}
      </div>

      <BentoGrid>
        <BentoCard colSpan={12}>
          {/* Tabs */}
          <div className="flex gap-1 mb-5 border-b border-gray-100 pb-4">
            {TABS.map((tab) => (
              <button
                key={tab.value}
                onClick={() => setActiveTab(tab.value)}
                className={`text-sm px-3 py-1.5 rounded-md transition-colors ${
                  activeTab === tab.value
                    ? "bg-blue-50 text-blue-600 font-medium"
                    : "text-gray-500 hover:text-gray-900 hover:bg-gray-50"
                }`}
              >
                {t(tab.labelKey)}
              </button>
            ))}
          </div>

          {/* Card grid */}
          {loading ? (
            <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-4">
              {[0, 1, 2, 3, 4, 5].map((i) => (
                <div key={i} className="border border-gray-100 rounded-xl p-4 space-y-2">
                  <Skeleton className="h-4 w-3/4" />
                  <Skeleton className="h-3 w-1/3" />
                  <Skeleton className="h-3 w-1/2 mt-3" />
                </div>
              ))}
            </div>
          ) : filtered.length === 0 ? (
            <div className="flex flex-col items-center justify-center py-20 text-gray-400">
              <div className="text-sm">{t("noCallsInCategory")}</div>
              {isManager && (
                <button
                  onClick={() => setShowUpload(true)}
                  className="mt-3 text-xs text-blue-500 hover:text-blue-600 transition-colors"
                >
                  {t("uploadFirst")}
                </button>
              )}
            </div>
          ) : (
            <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-4">
              {filtered.map((call) => (
                <TrainingCard
                  key={call.call_id}
                  call={call}
                  locale={locale}
                  categoryLabel={categoryLabel}
                  anonymousLabel={t("anonymous")}
                  href={`/training/${call.call_id}`}
                />
              ))}
            </div>
          )}
        </BentoCard>
      </BentoGrid>

      {showUpload && (
        <TrainingUploadModal
          onClose={() => setShowUpload(false)}
          onUploaded={() => {
            setShowUpload(false);
            setLoading(true);
            const headers: HeadersInit = token ? { Authorization: `Bearer ${token}` } : {};
            fetch(`${apiUrl}/training`, { headers })
              .then((r) => (r.ok ? r.json() : Promise.reject()))
              .then((data) => {
                const raw: Record<string, unknown>[] = Array.isArray(data.calls) ? data.calls
                  : Array.isArray(data) ? data
                  : [];
                setCalls(raw.map((c) => ({
                  call_id: c.call_id as string,
                  training_title: (c.training_title as string) ?? "—",
                  rep_name: (c.uploaded_by as string | null) ?? null,
                  call_date: (c.call_date as string | null) ?? null,
                  duration_seconds: (c.duration_seconds as number | null) ?? null,
                  training_category: (c.training_category as TrainingCategory | null) ?? null,
                  overall_score: (c.score as number | null) ?? null,
                  status: (c.status as string) ?? "done",
                })));
              })
              .catch(() => {})
              .finally(() => setLoading(false));
          }}
          token={token}
        />
      )}
    </div>
  );
}

function TrainingUploadModal({
  onClose,
  onUploaded,
  token,
}: {
  onClose: () => void;
  onUploaded: () => void;
  token: string | null;
}) {
  const t = useTranslations("training");
  const tUpload = useTranslations("upload");
  const [file, setFile] = useState<File | null>(null);
  const [title, setTitle] = useState("");
  const [category, setCategory] = useState<TrainingCategory | "">("");
  const [uploading, setUploading] = useState(false);
  const [submitted, setSubmitted] = useState(false);
  const [dragOver, setDragOver] = useState(false);

  async function handleSubmit(e: React.FormEvent) {
    e.preventDefault();
    if (!file) return;
    setUploading(true);
    try {
      const form = new FormData();
      form.append("file", file);
      if (title) form.append("training_title", title);
      if (category) form.append("training_category", category);
      const res = await fetch(`${process.env.NEXT_PUBLIC_API_URL}/training/upload`, {
        method: "POST",
        headers: token ? { Authorization: `Bearer ${token}` } : {},
        body: form,
      });
      if (!res.ok) throw new Error("Upload failed");
      setSubmitted(true);
      setTimeout(onUploaded, 1500);
    } catch {
      setUploading(false);
    }
  }

  return (
    <div className="fixed inset-0 bg-black/40 flex items-center justify-center z-50 p-4">
      <div className="bg-white border border-gray-200 rounded-xl w-full max-w-md p-6">
        <div className="flex items-center justify-between mb-5">
          <h2 className="text-gray-900 font-semibold">{t("modalTitle")}</h2>
          <button
            onClick={onClose}
            className="text-gray-400 hover:text-gray-900 p-0.5 rounded transition-colors"
          >
            <Xmark width={18} height={18} />
          </button>
        </div>

        {submitted ? (
          <div className="text-center py-8">
            <div className="text-score-green mb-3 flex justify-center">
              <Check width={32} height={32} strokeWidth={2} />
            </div>
            <p className="text-gray-900 text-sm">{t("uploaded")}</p>
          </div>
        ) : (
          <form onSubmit={handleSubmit} className="space-y-4">
            <div
              className={`border-2 border-dashed rounded-lg p-8 text-center transition-colors ${
                dragOver ? "border-blue-500 bg-blue-500/5" : "border-gray-200"
              }`}
              onDragOver={(e) => { e.preventDefault(); setDragOver(true); }}
              onDragLeave={() => setDragOver(false)}
              onDrop={(e) => {
                e.preventDefault();
                setDragOver(false);
                const dropped = e.dataTransfer.files[0];
                if (dropped) setFile(dropped);
              }}
            >
              {file ? (
                <p className="text-sm text-gray-900 font-mono">{file.name}</p>
              ) : (
                <>
                  <p className="text-gray-500 text-sm mb-2">{tUpload("dragDrop")}</p>
                  <label className="cursor-pointer text-blue-500 text-sm hover:text-blue-600">
                    {tUpload("orBrowse")}
                    <input
                      type="file"
                      accept="audio/*"
                      className="sr-only"
                      onChange={(e) => setFile(e.target.files?.[0] ?? null)}
                    />
                  </label>
                </>
              )}
            </div>

            <div>
              <label className="block text-xs text-gray-600 mb-1.5">{t("titleLabel")}</label>
              <input
                type="text"
                value={title}
                onChange={(e) => setTitle(e.target.value)}
                placeholder={t("titlePlaceholder")}
                className="w-full bg-gray-50 border border-gray-200 text-gray-900 rounded-md px-3 py-2 text-sm placeholder:text-gray-400 focus:outline-none focus:ring-1 focus:ring-blue-500"
              />
            </div>

            <div>
              <label className="block text-xs text-gray-600 mb-1.5">
                {t("categoryLabel")} <span className="text-gray-400">({tUpload("optional")})</span>
              </label>
              <select
                value={category}
                onChange={(e) => setCategory(e.target.value as TrainingCategory | "")}
                className="w-full bg-gray-50 border border-gray-200 text-gray-900 rounded-md px-3 py-2 text-sm focus:outline-none focus:ring-1 focus:ring-blue-500"
              >
                <option value="">—</option>
                <option value="onboarding">{t("tabOnboarding")}</option>
                <option value="objection_handling">{t("tabObjectionHandling")}</option>
                <option value="discovery">{t("tabDiscovery")}</option>
                <option value="closing">{t("tabClosing")}</option>
              </select>
            </div>

            <button
              type="submit"
              disabled={!file || uploading}
              className="w-full bg-blue-600 hover:bg-blue-500 disabled:opacity-50 text-white rounded-md px-3 py-2 text-sm font-medium transition-colors"
            >
              {uploading ? t("uploading") : t("uploadButton")}
            </button>
          </form>
        )}
      </div>
    </div>
  );
}
