"use client";

import { useEffect, useRef, useState } from "react";
import { useParams } from "next/navigation";
import { useAuth } from "@/app/context/AuthContext";

interface HintMessage {
  hint: string;
  type: "discovery" | "objection" | "positive";
}

const TYPE_STYLES: Record<HintMessage["type"], { bg: string; label: string }> = {
  discovery: { bg: "bg-blue-500/20 border-blue-400/40", label: "Discovery" },
  objection: { bg: "bg-amber-500/20 border-amber-400/40", label: "Einwand" },
  positive: { bg: "bg-emerald-500/20 border-emerald-400/40", label: "Stärke" },
};

export default function LiveCoachingPage() {
  const { repId } = useParams<{ repId: string }>();
  const { token } = useAuth();
  const [hints, setHints] = useState<(HintMessage & { id: number })[]>([]);
  const [status, setStatus] = useState<"connecting" | "active" | "closed" | "error">(
    "connecting"
  );
  const wsRef = useRef<WebSocket | null>(null);
  const idRef = useRef(0);

  useEffect(() => {
    if (!token || !repId) return;

    const proto = window.location.protocol === "https:" ? "wss:" : "ws:";
    const host = process.env.NEXT_PUBLIC_API_URL?.replace(/^https?:\/\//, "") ?? "localhost:8000";
    const ws = new WebSocket(`${proto}//${host}/ws/live/${repId}`);
    wsRef.current = ws;

    ws.onopen = () => {
      ws.send(JSON.stringify({ token, call_type: "cold_call" }));
      setStatus("active");
    };

    ws.onmessage = (ev) => {
      try {
        const hint: HintMessage = JSON.parse(ev.data);
        if (hint.hint && hint.type) {
          idRef.current += 1;
          const id = idRef.current;
          setHints((prev) => [{ ...hint, id }, ...prev].slice(0, 10));
        }
      } catch {
        // ignore non-JSON frames
      }
    };

    ws.onerror = () => setStatus("error");
    ws.onclose = () => setStatus((s) => (s === "active" ? "closed" : s));

    return () => {
      ws.close();
    };
  }, [token, repId]);

  const statusLabel = {
    connecting: "Verbinde…",
    active: "Live",
    closed: "Verbindung getrennt",
    error: "Verbindungsfehler",
  }[status];

  const statusDot = {
    connecting: "bg-amber-400 animate-pulse",
    active: "bg-emerald-400 animate-pulse",
    closed: "bg-neutral-500",
    error: "bg-red-500",
  }[status];

  return (
    <div className="min-h-screen bg-neutral-950 text-white p-6 flex flex-col gap-4">
      <header className="flex items-center gap-3">
        <span className={`w-2.5 h-2.5 rounded-full ${statusDot}`} />
        <h1 className="text-lg font-semibold">Live-Coaching</h1>
        <span className="text-neutral-400 text-sm ml-auto">{statusLabel}</span>
      </header>

      {status === "connecting" && (
        <p className="text-neutral-400 text-sm">
          Warte auf das macOS Capture-Tool — starte einen Anruf und öffne diesen Tab.
        </p>
      )}

      {status === "active" && hints.length === 0 && (
        <p className="text-neutral-400 text-sm">
          Coaching-Hinweise erscheinen hier sobald genug Gespräch transkribiert wurde…
        </p>
      )}

      <ul className="flex flex-col gap-3">
        {hints.map((h) => {
          const style = TYPE_STYLES[h.type] ?? TYPE_STYLES.discovery;
          return (
            <li
              key={h.id}
              className={`rounded-xl border px-4 py-3 text-sm leading-relaxed ${style.bg}`}
            >
              <span className="text-xs font-semibold uppercase tracking-wide opacity-60 block mb-1">
                {style.label}
              </span>
              {h.hint}
            </li>
          );
        })}
      </ul>
    </div>
  );
}
