"use client";

// NUM-1156: shared read-only MCP/API token logic, extracted from the NUM-1102
// per-meeting Integrations panel so the workspace-level Integrations tab
// (/meet/integrations) and the per-meeting panel mint / list / revoke the SAME
// workspace-scoped `numi_ro_` tokens through the SAME endpoints — one source of
// token truth, no duplicate state.
//
// The plaintext token exists once, at mint (`minted.token`); the list only ever
// returns non-secret prefixes. mcpBaseUrl comes from GET /meetings-config (and
// is echoed on mint), falling back to the public API host.

import { useState, useEffect, useCallback } from "react";
import { apiFetch } from "@/app/lib/api";

// Only the non-secret prefix comes back on list; the plaintext exists once.
export interface ApiTokenInfo {
  id: string;
  name: string | null;
  token_prefix: string;
  created_at: string | null;
  last_used_at: string | null;
}
export interface MintTokenResponse {
  token: string;
  mcp_base_url: string;
  info: ApiTokenInfo;
}

export interface UseApiTokens {
  tokens: ApiTokenInfo[];
  /** MCP base URL, already trailing-slash-stripped; never empty (falls back). */
  mcpBaseUrl: string;
  /** The freshly minted token — plaintext, shown once. Null until/after mint. */
  minted: MintTokenResponse | null;
  minting: boolean;
  error: string | null;
  mint: (name: string) => Promise<void>;
  revoke: (id: string) => Promise<void>;
}

const FALLBACK_BASE = "https://api.numigtm.com";

export function useApiTokens(token: string | null | undefined): UseApiTokens {
  const [tokens, setTokens] = useState<ApiTokenInfo[]>([]);
  const [mcpBaseUrl, setMcpBaseUrl] = useState<string>("");
  const [minted, setMinted] = useState<MintTokenResponse | null>(null);
  const [minting, setMinting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const loadTokens = useCallback(async () => {
    if (!token) return;
    try {
      const res = await apiFetch("/meeting-api-tokens", { token });
      if (res.ok) setTokens(await res.json());
    } catch {
      /* transient — leave the list as-is */
    }
  }, [token]);

  useEffect(() => {
    if (!token) return;
    loadTokens();
    apiFetch("/meetings-config", { token })
      .then((r) => (r.ok ? r.json() : null))
      .then((c) => c && c.mcp_base_url && setMcpBaseUrl(c.mcp_base_url))
      .catch(() => {});
  }, [token, loadTokens]);

  const mint = useCallback(
    async (name: string) => {
      if (!token || minting) return;
      setMinting(true);
      setError(null);
      try {
        const res = await apiFetch("/meeting-api-tokens", {
          token,
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ name }),
        });
        if (!res.ok) {
          setError("Could not mint a token. Please try again.");
          return;
        }
        const data: MintTokenResponse = await res.json();
        setMinted(data);
        if (data.mcp_base_url) setMcpBaseUrl(data.mcp_base_url);
        loadTokens();
      } catch {
        setError("Could not mint a token. Please try again.");
      } finally {
        setMinting(false);
      }
    },
    [token, minting, loadTokens],
  );

  const revoke = useCallback(
    async (id: string) => {
      if (!token) return;
      try {
        const res = await apiFetch(`/meeting-api-tokens/${id}/revoke`, {
          token,
          method: "POST",
        });
        if (res.ok || res.status === 204) {
          setMinted((m) => (m?.info.id === id ? null : m));
          loadTokens();
        }
      } catch {
        /* leave the row; user can retry */
      }
    },
    [token, loadTokens],
  );

  return {
    tokens,
    mcpBaseUrl: (mcpBaseUrl || FALLBACK_BASE).replace(/\/$/, ""),
    minted,
    minting,
    error,
    mint,
    revoke,
  };
}
