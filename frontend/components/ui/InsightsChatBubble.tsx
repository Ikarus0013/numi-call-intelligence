"use client";

import Link from "next/link";

export interface SourceCall {
  call_id: string;
  rep_name: string;
  date: string;
}

interface InsightsChatBubbleProps {
  role: "user" | "assistant";
  content: string;
  sources?: SourceCall[];
}

export function InsightsChatBubble({ role, content, sources }: InsightsChatBubbleProps) {
  if (role === "user") {
    return (
      <div className="flex justify-end">
        <div className="max-w-[70%] bg-blue-500 text-white rounded-2xl rounded-tr-sm px-4 py-2.5 text-[13px] leading-relaxed">
          {content}
        </div>
      </div>
    );
  }

  return (
    <div className="flex flex-col gap-2 max-w-[80%]">
      <div className="bg-white border border-gray-200 rounded-2xl rounded-tl-sm px-4 py-3 text-[13px] text-gray-800 leading-relaxed shadow-sm whitespace-pre-wrap">
        {content}
      </div>
      {sources && sources.length > 0 && (
        <div className="flex flex-col gap-1.5 pl-1">
          <p className="text-[10px] text-gray-400 font-medium uppercase tracking-wider">
            Basierend auf {sources.length} {sources.length === 1 ? "Call" : "Calls"}
          </p>
          <div className="flex flex-wrap gap-1.5">
            {sources.map((s) => (
              <Link
                key={s.call_id}
                href={`/calls/${s.call_id}`}
                className="inline-flex items-center gap-1 text-[11px] bg-gray-100 hover:bg-gray-200 text-gray-600 rounded-full px-2.5 py-1 transition-colors"
              >
                <span className="font-medium">{s.rep_name}</span>
                <span className="text-gray-300">·</span>
                <span className="text-gray-400">
                  {new Date(s.date).toLocaleDateString("de-DE", {
                    day: "2-digit",
                    month: "2-digit",
                    year: "numeric",
                  })}
                </span>
              </Link>
            ))}
          </div>
        </div>
      )}
    </div>
  );
}
