"use client";

// NUM-1156 (child of NUM-1057): workspace-level Integrations tab for the (meet)
// shell. Promotes the NUM-1102 per-meeting Integrations panel to a discoverable,
// workspace-scoped home — the `numi_ro_` token is workspace-scoped, not
// per-meeting, so this is its correct home.
//
// What it renders:
//   1. "What's possible" cards (reused NUM-1102 capability copy).
//   2. Token management — mint / list / revoke read-only `numi_ro_` tokens
//      (via the shared useApiTokens hook → same endpoints the per-meeting panel
//      uses, so there is ONE workspace token list, no duplicate state).
//   3. MCP base URL + REST curl examples (/mcp/v1/meetings + .../summary).
//   4. "Connect to Claude" — the Claude DESKTOP (stdio) setup: a copy-paste
//      claude_desktop_config.json pre-filled with the base URL + minted token,
//      3 steps, and sample prompts. Explicitly NOT a claude.ai web connector.
//
// HARD SOVEREIGNTY GATE (CTO accuracy, NUM-1040): piping a meeting into Claude
// sends that content to Anthropic (US). That is the customer's explicit choice,
// not a Numi default, and it is NOT sovereign. The read-only API + a fully
// on-prem tool are the sovereign route. This page must never imply "analyze in
// Claude" is EU-sovereign. See the sovereignty note at the bottom — do not soften it.

import { useState, useCallback } from "react";
import Link from "next/link";
import { useAuth } from "@/app/context/AuthContext";
import { useApiTokens } from "@/app/hooks/useApiTokens";
import {
  Terminal,
  Sparks,
  Code,
  Key,
  Shield,
  WarningTriangle,
  Copy,
  ClipboardCheck,
  Plus,
  Trash,
} from "iconoir-react";

// ---------------------------------------------------------------------------
// "What's possible" — reused NUM-1102 capability copy, trimmed to the three
// workspace-level routes the ticket calls out: analyze in Claude / feed
// CRM+warehouse / on-prem tool. Every card maps to something shipped
// (MCP NUM-1066, REST /mcp/v1).
// ---------------------------------------------------------------------------
const CAPABILITIES: { icon: React.ReactNode; title: string; body: string }[] = [
  {
    icon: <Sparks width={16} height={16} />,
    title: "Analyze in Claude",
    body: "Connect the read-only MCP server and ask Claude to summarize risks, pull open questions, or compare meetings across your workspace.",
  },
  {
    icon: <Code width={16} height={16} />,
    title: "Feed your CRM & warehouse",
    body: "GET transcripts and faithful summaries as JSON with one read-only token. Pipe them into your CRM, data warehouse, or a script.",
  },
  {
    icon: <Key width={16} height={16} />,
    title: "Wire an on-prem tool",
    body: "The same REST surface serves a fully on-prem tool. Read-only, workspace-scoped, revocable here anytime: the sovereign route.",
  },
];

function WhatsPossible() {
  return (
    <section className="mb-8">
      <h2 className="mb-3 text-sm font-semibold text-gray-900">
        What you can do with your meetings
      </h2>
      <div className="grid gap-3 sm:grid-cols-3">
        {CAPABILITIES.map((c) => (
          <div
            key={c.title}
            className="rounded-xl border border-gray-200/70 bg-paper p-4"
          >
            <div className="mb-1.5 flex items-center gap-2 text-bronze-deep">
              {c.icon}
              <span className="text-sm font-semibold text-gray-900">
                {c.title}
              </span>
            </div>
            <p className="text-xs leading-relaxed text-gray-600">{c.body}</p>
          </div>
        ))}
      </div>
    </section>
  );
}

// A copy-to-clipboard button used by the code blocks below.
function CopyButton({
  text,
  copiedKey,
  thisKey,
  copy,
  compact,
}: {
  text: string;
  copiedKey: string | null;
  thisKey: string;
  copy: (text: string, key: string) => void;
  compact?: boolean;
}) {
  const done = copiedKey === thisKey;
  if (compact) {
    return (
      <button
        type="button"
        onClick={() => copy(text, thisKey)}
        className="inline-flex items-center gap-1 text-xs text-gray-500 hover:text-bronze-deep"
      >
        {done ? (
          <ClipboardCheck width={13} height={13} className="text-bronze-deep" />
        ) : (
          <Copy width={13} height={13} />
        )}
        {done ? "Copied" : "Copy"}
      </button>
    );
  }
  return (
    <button
      type="button"
      onClick={() => copy(text, thisKey)}
      className="inline-flex shrink-0 items-center gap-1 rounded-lg border border-gray-200/70 bg-paper px-2.5 py-1.5 text-xs font-medium text-gray-700 hover:border-bronze-deep/40 hover:text-bronze-deep"
    >
      {done ? (
        <ClipboardCheck width={13} height={13} className="text-bronze-deep" />
      ) : (
        <Copy width={13} height={13} />
      )}
      {done ? "Copied" : "Copy"}
    </button>
  );
}

export default function IntegrationsShowcase() {
  const { token } = useAuth();
  const { tokens, mcpBaseUrl, minted, minting, error, mint, revoke } =
    useApiTokens(token);

  const [copiedKey, setCopiedKey] = useState<string | null>(null);
  const copy = useCallback((text: string, key: string) => {
    navigator.clipboard?.writeText(text).then(
      () => {
        setCopiedKey(key);
        setTimeout(() => setCopiedKey((k) => (k === key ? null : k)), 1800);
      },
      () => {
        /* clipboard blocked — no-op */
      },
    );
  }, []);

  const base = mcpBaseUrl; // already trailing-slash-stripped, never empty
  const bearer = minted ? minted.token : "$NUMI_TOKEN";

  // REST examples — list + a single meeting's grounded summary. Workspace-level,
  // so the summary line uses a $MEETING_ID placeholder (get one from the list).
  const restExample =
    `# Read-only. Workspace-scoped. Revoke anytime.\n` +
    `# 1. List every meeting in this workspace:\n` +
    `curl -H "Authorization: Bearer ${bearer}" \\\n` +
    `  ${base}/mcp/v1/meetings\n` +
    `\n# 2. Read one meeting's faithful summary:\n` +
    `curl -H "Authorization: Bearer ${bearer}" \\\n` +
    `  ${base}/mcp/v1/meetings/$MEETING_ID/summary`;

  // Claude DESKTOP config (stdio bridge). Matches mcp_server/README.md exactly:
  // command=python spawns the local numi_meetings_mcp.py bridge, which holds the
  // token and wraps the REST surface as tools. This is NOT a claude.ai web
  // connector — Claude Desktop spawns a local process.
  const claudeToken = minted ? minted.token : "numi_ro_YOUR_TOKEN";
  const claudeConfig = JSON.stringify(
    {
      mcpServers: {
        "numi-meetings": {
          command: "python",
          args: ["/path/to/cc-intelligence/mcp_server/numi_meetings_mcp.py"],
          env: {
            NUMI_API_URL: base,
            NUMI_API_TOKEN: claudeToken,
          },
        },
      },
    },
    null,
    2,
  );

  return (
    <div className="mx-auto max-w-3xl">
      {/* Header */}
      <div className="mb-2 flex items-center gap-2">
        <Terminal width={20} height={20} className="text-bronze-deep" />
        <h1 className="text-xl font-semibold text-gray-900">Integrations</h1>
      </div>
      <p className="mb-8 text-sm leading-relaxed text-gray-600">
        Plug your workspace&apos;s meetings into Claude or your own tools with a
        read-only, workspace-scoped API token. Numi transcribes and summarizes
        on EU infrastructure; this surface only <em>reads</em> those artifacts.
      </p>

      {/* 1. What's possible */}
      <WhatsPossible />

      {/* 2. Token management */}
      <section className="mb-8">
        <h2 className="mb-1 flex items-center gap-1.5 text-sm font-semibold text-gray-900">
          <Key width={15} height={15} className="text-bronze-deep" />
          Read-only API token
        </h2>
        <p className="mb-3 text-xs text-gray-500">
          One token covers every meeting in this workspace. The plaintext is
          shown once, at mint. Revoke anytime.
        </p>

        <div className="rounded-xl border border-gray-200/70 bg-paper p-5">
          {minted ? (
            <div className="mb-4 rounded-lg border border-bronze-deep/30 bg-surface p-3">
              <p className="mb-1.5 text-xs font-medium text-gray-900">
                New token (shown once, copy it now):
              </p>
              <div className="flex items-center gap-2">
                <code className="flex-1 truncate rounded bg-paper px-2 py-1.5 font-mono text-xs text-bronze-deep">
                  {minted.token}
                </code>
                <CopyButton
                  text={minted.token}
                  copiedKey={copiedKey}
                  thisKey="token"
                  copy={copy}
                />
              </div>
            </div>
          ) : (
            <button
              type="button"
              onClick={() => mint("Integrations tab")}
              disabled={minting}
              className="mb-4 inline-flex items-center gap-1.5 rounded-lg bg-bronze-deep px-3.5 py-2 text-xs font-semibold text-white transition hover:bg-bronze-deep/90 disabled:opacity-50"
            >
              <Plus width={14} height={14} />
              {minting ? "Minting…" : "Generate read-only token"}
            </button>
          )}
          {error && <p className="mb-3 text-xs text-red-600">{error}</p>}

          {/* Active tokens */}
          {tokens.length > 0 && (
            <div className="border-t border-gray-200/70 pt-3">
              <p className="mb-2 text-[11px] font-medium uppercase tracking-wide text-gray-400">
                Active tokens
              </p>
              <ul className="space-y-1.5">
                {tokens.map((t) => (
                  <li
                    key={t.id}
                    className="flex items-center justify-between gap-2 text-xs"
                  >
                    <span className="flex items-center gap-1.5 text-gray-600">
                      <Key width={12} height={12} className="text-gray-400" />
                      <code className="font-mono">{t.token_prefix}…</code>
                      {t.name && (
                        <span className="text-gray-400">· {t.name}</span>
                      )}
                    </span>
                    <button
                      type="button"
                      onClick={() => revoke(t.id)}
                      className="inline-flex items-center gap-1 text-gray-400 hover:text-red-600"
                    >
                      <Trash width={12} height={12} />
                      Revoke
                    </button>
                  </li>
                ))}
              </ul>
            </div>
          )}
        </div>
      </section>

      {/* 3. REST examples */}
      <section className="mb-8">
        <h2 className="mb-1 flex items-center gap-1.5 text-sm font-semibold text-gray-900">
          <Code width={15} height={15} className="text-bronze-deep" />
          REST API
        </h2>
        <p className="mb-3 text-xs text-gray-500">
          Base URL <code className="font-mono text-gray-600">{base}</code>.
          Present the token as{" "}
          <code className="font-mono text-gray-600">
            Authorization: Bearer numi_ro_…
          </code>
        </p>
        <div className="rounded-xl border border-gray-200/70 bg-paper p-5">
          <div className="mb-1.5 flex items-center justify-between">
            <span className="text-xs font-medium text-gray-700">
              curl: list meetings, then read a summary
            </span>
            <CopyButton
              text={restExample}
              copiedKey={copiedKey}
              thisKey="rest"
              copy={copy}
              compact
            />
          </div>
          <pre className="overflow-x-auto rounded-lg bg-ink/95 p-3 font-mono text-[11px] leading-relaxed text-gray-100">
            {restExample}
          </pre>
          {!minted && (
            <p className="mt-1.5 text-[11px] text-gray-400">
              Generate a token above, then swap it in for{" "}
              <code className="font-mono">$NUMI_TOKEN</code>.
            </p>
          )}
        </div>
      </section>

      {/* 4. Connect to Claude (Desktop) — the core of this tab */}
      <section className="mb-8">
        <h2 className="mb-1 flex items-center gap-1.5 text-sm font-semibold text-gray-900">
          <Sparks width={15} height={15} className="text-bronze-deep" />
          Connect to Claude Desktop
        </h2>
        <p className="mb-3 text-xs text-gray-500">
          The Numi MCP server is a local stdio bridge that Claude{" "}
          <span className="font-medium text-gray-600">Desktop</span> spawns, not
          a claude.ai web connector. Claude runs the bridge on your machine; it
          holds your token and exposes your meetings as tools.
        </p>

        <div className="rounded-xl border border-gray-200/70 bg-paper p-5">
          {/* 3 steps */}
          <ol className="mb-4 space-y-2 text-xs text-gray-700">
            <li className="flex gap-2">
              <span className="mt-px flex h-4 w-4 shrink-0 items-center justify-center rounded-full bg-bronze-deep text-[10px] font-bold text-white">
                1
              </span>
              <span>
                Install the bridge:{" "}
                <code className="font-mono text-gray-600">
                  pip install -r mcp_server/requirements.txt
                </code>{" "}
                (one Python file,{" "}
                <code className="font-mono text-gray-600">
                  numi_meetings_mcp.py
                </code>
                ).
              </span>
            </li>
            <li className="flex gap-2">
              <span className="mt-px flex h-4 w-4 shrink-0 items-center justify-center rounded-full bg-bronze-deep text-[10px] font-bold text-white">
                2
              </span>
              <span>
                Add the block below to your{" "}
                <code className="font-mono text-gray-600">
                  claude_desktop_config.json
                </code>{" "}
                (Claude Desktop → Settings → Developer → Edit Config). Point{" "}
                <code className="font-mono text-gray-600">args</code> at the
                bridge&apos;s path on your machine.
              </span>
            </li>
            <li className="flex gap-2">
              <span className="mt-px flex h-4 w-4 shrink-0 items-center justify-center rounded-full bg-bronze-deep text-[10px] font-bold text-white">
                3
              </span>
              <span>
                Restart Claude Desktop. The{" "}
                <code className="font-mono text-gray-600">numi-meetings</code>{" "}
                tools appear, and Claude can read your meetings.
              </span>
            </li>
          </ol>

          {/* claude_desktop_config.json */}
          <div className="mb-1.5 flex items-center justify-between">
            <span className="text-xs font-medium text-gray-700">
              claude_desktop_config.json
            </span>
            <CopyButton
              text={claudeConfig}
              copiedKey={copiedKey}
              thisKey="claude"
              copy={copy}
              compact
            />
          </div>
          <pre className="overflow-x-auto rounded-lg bg-ink/95 p-3 font-mono text-[11px] leading-relaxed text-gray-100">
            {claudeConfig}
          </pre>
          {!minted && (
            <p className="mt-1.5 text-[11px] text-gray-400">
              Generate a token above to pre-fill{" "}
              <code className="font-mono">NUMI_API_TOKEN</code>.
            </p>
          )}

          {/* Sample prompts */}
          <div className="mt-4 border-t border-gray-200/70 pt-3">
            <p className="mb-2 text-[11px] font-medium uppercase tracking-wide text-gray-400">
              Try asking Claude
            </p>
            <ul className="space-y-1.5 text-xs text-gray-600">
              <li className="rounded-lg bg-surface/60 px-3 py-1.5">
                &ldquo;List my Numi meetings and summarize the decisions from the
                most recent one.&rdquo;
              </li>
              <li className="rounded-lg bg-surface/60 px-3 py-1.5">
                &ldquo;Compare the risks raised across my last three
                meetings.&rdquo;
              </li>
            </ul>
          </div>
        </div>
      </section>

      {/* 5. HARD sovereignty note — CTO accuracy gate. Do not soften. */}
      <section className="mb-4">
        <div className="rounded-xl border border-amber-300/70 bg-amber-50/60 p-4">
          <div className="mb-1.5 flex items-center gap-2">
            <WarningTriangle
              width={16}
              height={16}
              className="shrink-0 text-amber-600"
            />
            <span className="text-sm font-semibold text-amber-900">
              Analyzing in Claude is not sovereign
            </span>
          </div>
          <p className="text-xs leading-relaxed text-amber-900/90">
            Numi transcribes and summarizes on EU infrastructure. But when you
            connect Claude and analyze a meeting, that meeting&apos;s content
            travels to <span className="font-semibold">Anthropic (US)</span>.
            That is your explicit choice to &ldquo;analyze in Claude&rdquo;, not
            a Numi default, and it is not EU-sovereign. The read-only REST API
            and a fully on-prem tool are the sovereign route: the same data,
            never leaving infrastructure you control.
          </p>
        </div>
      </section>

      {/* Cross-link back to a meeting's own panel */}
      <p className="text-[11px] text-gray-400">
        Looking for a single meeting? Open it from{" "}
        <Link
          href="/meetings"
          className="font-medium text-gray-500 underline decoration-gray-300 underline-offset-2 hover:text-bronze-deep"
        >
          Meetings
        </Link>
        . Its Integrations panel has a copy-paste example scoped to that meeting.
      </p>

      {/* Sovereignty is also documented on the EU Compliancy tab. */}
      <p className="mt-2 flex items-center gap-1 text-[11px] text-gray-400">
        <Shield width={11} height={11} className="text-gray-400" />
        See{" "}
        <Link
          href="/meet/compliance"
          className="font-medium text-gray-500 underline decoration-gray-300 underline-offset-2 hover:text-bronze-deep"
        >
          EU Compliancy
        </Link>{" "}
        for the full EU data-flow.
      </p>
    </div>
  );
}
