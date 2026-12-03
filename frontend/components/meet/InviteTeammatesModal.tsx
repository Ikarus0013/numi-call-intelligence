"use client";

// NUM-1365: "Invite Teammates" modal for the (meet) shell — manager/owner only.
// Otter-style placement under the sidebar profile block. v1 is copy-link (no
// SMTP): create an invite, copy the single-use link, hand it to the teammate.
// They sign up via the existing /(public)/invite/[token] page and land in this
// workspace as a *member* — the meeting ACL (NUM-1359/1360) then limits them to
// workspace-visible + explicitly-shared meetings, which is the confidentiality
// guarantee Ruben flagged on NUM-1244.

import { useCallback, useEffect, useState } from "react";
import { Xmark, Trash, Check, Copy, UserPlus } from "iconoir-react";
import { useTranslations } from "next-intl";
import { useAuth } from "@/app/context/AuthContext";
import { apiFetch } from "@/app/lib/api";

interface PendingInvite {
  id: string;
  email: string;
  status: string;
  expires_at: string;
  created_at: string;
}

interface CreateResponse extends PendingInvite {
  token: string;
  invite_path: string;
}

function inviteUrl(path: string): string {
  if (typeof window === "undefined") return path;
  return `${window.location.origin}${path}`;
}

export default function InviteTeammatesModal({
  open,
  onClose,
}: {
  open: boolean;
  onClose: () => void;
}) {
  const t = useTranslations("inviteTeammates");
  const { token } = useAuth();

  const [email, setEmail] = useState("");
  const [pending, setPending] = useState<PendingInvite[]>([]);
  const [lastLink, setLastLink] = useState<string | null>(null);
  const [copied, setCopied] = useState(false);
  const [creating, setCreating] = useState(false);
  const [error, setError] = useState("");
  const [loadingList, setLoadingList] = useState(false);

  const loadPending = useCallback(async () => {
    if (!token) return;
    setLoadingList(true);
    try {
      const res = await apiFetch("/api/workspace/invites", { token });
      if (res.ok) setPending(await res.json());
    } catch {
      // Non-fatal — the list is a convenience; create still works.
    } finally {
      setLoadingList(false);
    }
  }, [token]);

  useEffect(() => {
    if (!open) return;
    // Reset transient state each time the modal opens.
    setEmail("");
    setLastLink(null);
    setCopied(false);
    setError("");
    loadPending();
  }, [open, loadPending]);

  // Close on Escape.
  useEffect(() => {
    if (!open) return;
    function onKey(e: KeyboardEvent) {
      if (e.key === "Escape") onClose();
    }
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [open, onClose]);

  if (!open) return null;

  async function handleCreate(e: React.FormEvent) {
    e.preventDefault();
    if (!token || creating || !email.trim()) return;
    setError("");
    setLastLink(null);
    setCopied(false);
    setCreating(true);
    try {
      const res = await apiFetch("/api/workspace/invites", {
        token,
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ email: email.trim() }),
      });
      if (res.ok) {
        const data: CreateResponse = await res.json();
        setLastLink(inviteUrl(data.invite_path));
        setEmail("");
        // Prepend the freshly-created invite; it is active by definition.
        setPending((prev) => [
          {
            id: data.id,
            email: data.email,
            status: data.status,
            expires_at: data.expires_at,
            created_at: data.created_at,
          },
          ...prev.filter((p) => p.id !== data.id),
        ]);
        return;
      }
      if (res.status === 409) {
        setError(t("errorEmailExists"));
      } else if (res.status === 403) {
        setError(t("errorForbidden"));
      } else if (res.status === 422) {
        setError(t("errorInvalidEmail"));
      } else {
        setError(t("errorGeneric"));
      }
    } catch {
      setError(t("errorGeneric"));
    } finally {
      setCreating(false);
    }
  }

  async function handleCopy() {
    if (!lastLink) return;
    try {
      await navigator.clipboard.writeText(lastLink);
      setCopied(true);
      setTimeout(() => setCopied(false), 2000);
    } catch {
      // Clipboard blocked — the link is visible in the field for manual copy.
    }
  }

  async function handleRevoke(id: string) {
    if (!token) return;
    try {
      const res = await apiFetch(`/api/workspace/invites/${id}`, {
        token,
        method: "DELETE",
      });
      if (res.ok || res.status === 204) {
        setPending((prev) => prev.filter((p) => p.id !== id));
      }
    } catch {
      // Leave the row; the manager can retry.
    }
  }

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/30 p-4"
      role="dialog"
      aria-modal="true"
      aria-labelledby="invite-teammates-title"
      onMouseDown={(e) => {
        if (e.target === e.currentTarget) onClose();
      }}
    >
      <div className="w-full max-w-md rounded-xl border border-gray-200 bg-white shadow-xl">
        {/* Header */}
        <div className="flex items-start justify-between border-b border-gray-100 px-5 py-4">
          <div>
            <h2
              id="invite-teammates-title"
              className="text-[15px] font-semibold text-ink"
            >
              {t("title")}
            </h2>
            <p className="mt-0.5 text-[12px] text-gray-500">{t("subtitle")}</p>
          </div>
          <button
            type="button"
            onClick={onClose}
            aria-label={t("close")}
            className="ml-3 rounded-md p-1 text-gray-400 hover:bg-surface hover:text-gray-700"
          >
            <Xmark width={16} height={16} />
          </button>
        </div>

        {/* Create form */}
        <form onSubmit={handleCreate} className="px-5 py-4">
          <label
            htmlFor="invite-email"
            className="mb-1.5 block text-[12px] text-gray-600"
          >
            {t("emailLabel")}
          </label>
          <div className="flex gap-2">
            <input
              id="invite-email"
              type="email"
              required
              value={email}
              onChange={(e) => {
                setEmail(e.target.value);
                if (error) setError("");
              }}
              placeholder={t("emailPlaceholder")}
              autoComplete="off"
              className="min-w-0 flex-1 rounded-md border border-gray-200 bg-white px-3 py-2 text-[13px] text-ink placeholder:text-gray-400 focus:outline-none focus:ring-1 focus:ring-bronze"
            />
            <button
              type="submit"
              disabled={creating || !email.trim()}
              className="shrink-0 rounded-md bg-bronze-deep px-3 py-2 text-[13px] font-medium text-white transition-colors hover:bg-bronze disabled:cursor-not-allowed disabled:opacity-50"
            >
              {creating ? t("creating") : t("createButton")}
            </button>
          </div>

          {error && (
            <p className="mt-2 text-[12px] text-red-500" role="alert">
              {error}
            </p>
          )}

          {/* Copy-link result */}
          {lastLink && (
            <div className="mt-3 rounded-md border border-green-200 bg-green-50 p-2.5">
              <p className="mb-1.5 text-[11px] font-medium text-green-700">
                {t("linkReady")}
              </p>
              <div className="flex gap-2">
                <input
                  readOnly
                  value={lastLink}
                  onFocus={(e) => e.currentTarget.select()}
                  className="min-w-0 flex-1 rounded border border-green-200 bg-white px-2 py-1.5 font-mono text-[11px] text-gray-700"
                />
                <button
                  type="button"
                  onClick={handleCopy}
                  className="flex shrink-0 items-center gap-1 rounded bg-white px-2 py-1.5 text-[12px] font-medium text-green-700 ring-1 ring-green-200 hover:bg-green-100"
                >
                  {copied ? (
                    <Check width={13} height={13} />
                  ) : (
                    <Copy width={13} height={13} />
                  )}
                  {copied ? t("copied") : t("copyLink")}
                </button>
              </div>
              <p className="mt-1.5 text-[11px] text-green-700/80">
                {t("linkHint")}
              </p>
            </div>
          )}
        </form>

        {/* Pending list */}
        <div className="border-t border-gray-100 px-5 py-4">
          <h3 className="mb-2 text-[12px] font-medium text-gray-600">
            {t("pendingTitle")}
          </h3>
          {loadingList ? (
            <p className="text-[12px] text-gray-400">{t("loading")}</p>
          ) : pending.length === 0 ? (
            <p className="text-[12px] text-gray-400">{t("pendingEmpty")}</p>
          ) : (
            <ul className="space-y-1.5">
              {pending.map((inv) => (
                <li
                  key={inv.id}
                  className="flex items-center justify-between rounded-md border border-gray-100 bg-surface/40 px-2.5 py-1.5"
                >
                  <span className="min-w-0 flex-1 truncate text-[12px] text-gray-700">
                    {inv.email}
                  </span>
                  <button
                    type="button"
                    onClick={() => handleRevoke(inv.id)}
                    aria-label={t("revoke")}
                    title={t("revoke")}
                    className="ml-2 flex shrink-0 items-center gap-1 rounded p-1 text-gray-400 hover:bg-red-50 hover:text-red-500"
                  >
                    <Trash width={13} height={13} />
                  </button>
                </li>
              ))}
            </ul>
          )}
        </div>
      </div>
    </div>
  );
}

export { UserPlus as InviteTeammatesIcon };
