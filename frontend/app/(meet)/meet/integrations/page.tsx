"use client";

// /meet/integrations — the (meet) shell's Integrations surface.
//
// Three tabs share this route:
//   - "Calendar auto-join" (NUM-1252): connect Google Calendar + auto-join rules.
//   - "API & MCP" (NUM-1156): read-only numi_ro_ tokens, MCP + REST showcase.
//   - "Discover" (NUM-1364): demand-capture catalog — Request, never Connect.
//
// Calendar is the default tab — connecting the calendar is the primary action a
// meeting-assistant workspace takes here; the API surface is the power-user path.
// The components are self-contained (each owns its own max-w container), so
// this wrapper only owns the tab switcher.

import { useState } from "react";
import { Calendar, Search, Terminal } from "iconoir-react";
import CalendarAutoJoin from "@/components/meet/CalendarAutoJoin";
import IntegrationsDiscover from "@/components/meet/IntegrationsDiscover";
import IntegrationsShowcase from "@/components/meet/IntegrationsShowcase";

type Tab = "calendar" | "api" | "discover";

const TABS: { id: Tab; label: string; icon: React.ReactNode }[] = [
  { id: "calendar", label: "Calendar auto-join", icon: <Calendar width={15} height={15} /> },
  { id: "api", label: "API & MCP", icon: <Terminal width={15} height={15} /> },
  { id: "discover", label: "Discover", icon: <Search width={15} height={15} /> },
];

export default function IntegrationsPage() {
  const [tab, setTab] = useState<Tab>("calendar");

  return (
    <div>
      <div className="mx-auto mb-6 max-w-3xl">
        <div className="flex gap-1 border-b border-gray-200">
          {TABS.map((t) => {
            const active = tab === t.id;
            return (
              <button
                key={t.id}
                type="button"
                onClick={() => setTab(t.id)}
                aria-current={active ? "page" : undefined}
                className={`-mb-px flex items-center gap-1.5 border-b-2 px-3 py-2 text-sm font-medium transition-colors ${
                  active
                    ? "border-bronze-deep text-gray-900"
                    : "border-transparent text-gray-400 hover:text-gray-700"
                }`}
              >
                <span className={active ? "text-bronze-deep" : "text-gray-400"}>
                  {t.icon}
                </span>
                {t.label}
              </button>
            );
          })}
        </div>
      </div>

      {tab === "calendar" && <CalendarAutoJoin />}
      {tab === "api" && <IntegrationsShowcase />}
      {tab === "discover" && <IntegrationsDiscover />}
    </div>
  );
}
