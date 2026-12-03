"use client";

import { useEffect, useMemo, useRef, useState, FormEvent } from "react";
import { useParams, useRouter } from "next/navigation";
import Link from "next/link";
import { useTranslations } from "next-intl";
import zxcvbn from "zxcvbn";
import { useAuth, homePathForUser } from "@/app/context/AuthContext";
import AuthShell from "@/components/AuthShell";
import { AuthLocaleToggle } from "@/components/AuthLocaleToggle";

const API = process.env.NEXT_PUBLIC_API_URL ?? "";

type LoadState = "loading" | "loaded" | "invalid" | "network-error";

type PreviewResponse = {
  email: string;
  role: string;
};

type ActivateResponse = {
  access_token: string;
  refresh_token: string;
  role: string;
  rep_id: string;
  name: string;
};

type FieldErrors = { name?: string; password?: string; confirm?: string };

const STRENGTH_COLORS = [
  "bg-red-500",
  "bg-red-500",
  "bg-orange-400",
  "bg-green-500",
  "bg-green-500",
];
const STRENGTH_TEXT_COLORS = [
  "text-red-500",
  "text-red-500",
  "text-orange-500",
  "text-green-600",
  "text-green-600",
];

export default function ActivatePage() {
  const t = useTranslations("activate");
  const router = useRouter();
  const { bootstrapSession } = useAuth();
  const { token } = useParams<{ token: string }>();

  const [loadState, setLoadState] = useState<LoadState>("loading");
  const [invite, setInvite] = useState<PreviewResponse | null>(null);

  const [name, setName] = useState("");
  const [password, setPassword] = useState("");
  const [confirm, setConfirm] = useState("");
  const [fieldErrors, setFieldErrors] = useState<FieldErrors>({});
  const [error, setError] = useState("");
  const [emailExists, setEmailExists] = useState(false);
  const [submitting, setSubmitting] = useState(false);

  const didFetch = useRef(false);

  const pwScore = useMemo(() => {
    if (!password) return 0;
    const inputs = [name, invite?.email].filter(Boolean) as string[];
    return zxcvbn(password, inputs).score;
  }, [password, name, invite?.email]);

  useEffect(() => {
    if (didFetch.current) return;
    didFetch.current = true;

    (async () => {
      try {
        const res = await fetch(
          `${API}/api/invites/preview/${encodeURIComponent(token)}`,
        );
        if (res.ok) {
          const data: PreviewResponse = await res.json();
          setInvite(data);
          setLoadState("loaded");
          return;
        }
        // Backend collapses invalid/expired/revoked/consumed into a single
        // 400 to avoid token enumeration. Show one "ask your manager" state
        // for all of them.
        setLoadState("invalid");
      } catch {
        setLoadState("network-error");
      }
    })();
  }, [token]);

  function validate(): FieldErrors {
    const errs: FieldErrors = {};
    if (!name.trim()) errs.name = t("nameRequired");
    if (!password) {
      errs.password = t("passwordRequired");
    } else if (pwScore < 3) {
      errs.password = t("passwordStrengthRequired");
    }
    if (password && confirm !== password) {
      errs.confirm = t("confirmMismatch");
    }
    return errs;
  }

  async function handleSubmit(e: FormEvent) {
    e.preventDefault();
    setError("");
    setEmailExists(false);

    const errs = validate();
    if (Object.keys(errs).length > 0) {
      setFieldErrors(errs);
      return;
    }
    setFieldErrors({});
    setSubmitting(true);

    try {
      const res = await fetch(`${API}/api/invites/activate`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ token, password, name: name.trim() }),
      });

      if (res.ok) {
        const data: ActivateResponse = await res.json();
        // NUM-1166: route by productMode of the workspace just activated into.
        const user = await bootstrapSession(data.access_token, data.refresh_token);
        router.push(homePathForUser(user));
        return;
      }

      const data = await res.json().catch(() => ({}));
      const detail: string = (data as { detail?: string }).detail ?? "";

      if (res.status === 422) {
        setFieldErrors({ password: detail || t("passwordStrengthRequired") });
      } else if (res.status === 409) {
        setEmailExists(true);
        setError(t("errorEmailExists"));
      } else if (res.status === 404) {
        // Token became invalid between preview and activate (revoked,
        // expired, or consumed in another tab). Drop the user back to the
        // single "ask your manager" state.
        setLoadState("invalid");
      } else if (res.status === 429) {
        setError(detail || t("errorRateLimited"));
      } else {
        setError(detail || t("errorGeneric"));
      }
    } catch {
      setError(t("errorGeneric"));
    } finally {
      setSubmitting(false);
    }
  }

  if (loadState === "loading") {
    return (
      <AuthShell align="center">
        <div className="w-full text-center">
          <div
            className="inline-block w-8 h-8 rounded-full border-2 border-blue-600 border-t-transparent animate-spin mb-4"
            role="status"
            aria-label={t("loadingTitle")}
          />
          <p className="text-gray-600 text-sm">{t("loadingTitle")}</p>
        </div>
      </AuthShell>
    );
  }

  if (loadState !== "loaded") {
    const isNetworkError = loadState === "network-error";
    return (
      <AuthShell align="center" topSlot={<AuthLocaleToggle />}>
        <div className="w-full text-center">
          <div
            className={`inline-flex items-center justify-center w-14 h-14 rounded-full mb-4 ${
              isNetworkError ? "bg-orange-50" : "bg-red-50"
            }`}
            aria-hidden="true"
          >
            <svg
              width="28"
              height="28"
              viewBox="0 0 24 24"
              fill="none"
              stroke="currentColor"
              strokeWidth="2"
              strokeLinecap="round"
              strokeLinejoin="round"
              className={isNetworkError ? "text-orange-500" : "text-red-500"}
            >
              <circle cx="12" cy="12" r="10" />
              <line x1="15" y1="9" x2="9" y2="15" />
              <line x1="9" y1="9" x2="15" y2="15" />
            </svg>
          </div>
          <h1 className="text-gray-900 text-xl font-semibold tracking-tight mb-2">
            {isNetworkError ? t("networkErrorTitle") : t("invalidTitle")}
          </h1>
          <p className="text-gray-500 text-sm mb-6">
            {isNetworkError ? t("networkErrorBody") : t("invalidBody")}
          </p>
          <Link
            href="/login"
            className="inline-block bg-blue-600 hover:bg-blue-500 text-white rounded-md px-4 py-2 text-sm font-medium transition-colors"
          >
            {t("signIn")}
          </Link>
        </div>
      </AuthShell>
    );
  }

  const pwFilled = password.length > 0;
  const strengthLabel = !pwFilled
    ? ""
    : pwScore <= 1
      ? t("passwordStrengthWeak")
      : pwScore === 2
        ? t("passwordStrengthFair")
        : pwScore === 3
          ? t("passwordStrengthGood")
          : t("passwordStrengthStrong");
  const strengthColor = pwFilled ? STRENGTH_COLORS[pwScore] : "bg-gray-200";
  const strengthTextColor = pwFilled ? STRENGTH_TEXT_COLORS[pwScore] : "";

  return (
    <AuthShell topSlot={<AuthLocaleToggle />}>
        <div className="mb-8">
          <h1 className="text-gray-900 text-2xl font-semibold tracking-tight">
            {t("title")}
          </h1>
          <p className="text-gray-500 text-sm mt-1">
            {t("subtitle", { email: invite!.email })}
          </p>
        </div>

        <form onSubmit={handleSubmit} noValidate className="space-y-4">
          <div>
            <label
              className="block text-sm text-gray-600 mb-1.5"
              htmlFor="name"
            >
              {t("nameLabel")}
            </label>
            <input
              id="name"
              type="text"
              value={name}
              onChange={(e) => {
                setName(e.target.value);
                if (fieldErrors.name)
                  setFieldErrors((p) => ({ ...p, name: undefined }));
              }}
              required
              autoComplete="name"
              aria-invalid={!!fieldErrors.name || undefined}
              aria-describedby={fieldErrors.name ? "name-error" : undefined}
              className={`w-full bg-white border text-gray-900 rounded-md px-3 py-2 text-sm placeholder:text-gray-400 focus:outline-none focus:ring-1 focus:ring-blue-500 ${
                fieldErrors.name ? "border-red-400" : "border-gray-200"
              }`}
              placeholder={t("namePlaceholder")}
            />
            {fieldErrors.name && (
              <p
                id="name-error"
                className="mt-1 text-xs text-red-500"
                role="alert"
              >
                {fieldErrors.name}
              </p>
            )}
          </div>

          <div>
            <label
              className="block text-sm text-gray-600 mb-1.5"
              htmlFor="email"
            >
              {t("emailLabel")}
            </label>
            <input
              id="email"
              type="email"
              value={invite!.email}
              readOnly
              disabled
              className="w-full bg-gray-100 border border-gray-200 text-gray-500 rounded-md px-3 py-2 text-sm cursor-not-allowed"
            />
          </div>

          <div>
            <label
              className="block text-sm text-gray-600 mb-1.5"
              htmlFor="password"
            >
              {t("passwordLabel")}
            </label>
            <input
              id="password"
              type="password"
              value={password}
              onChange={(e) => {
                setPassword(e.target.value);
                if (fieldErrors.password)
                  setFieldErrors((p) => ({ ...p, password: undefined }));
              }}
              required
              autoComplete="new-password"
              aria-invalid={!!fieldErrors.password || undefined}
              aria-describedby={
                [
                  pwFilled ? "pw-strength" : "",
                  fieldErrors.password ? "password-error" : "",
                ]
                  .filter(Boolean)
                  .join(" ") || undefined
              }
              className={`w-full bg-white border text-gray-900 rounded-md px-3 py-2 text-sm placeholder:text-gray-400 focus:outline-none focus:ring-1 focus:ring-blue-500 ${
                fieldErrors.password ? "border-red-400" : "border-gray-200"
              }`}
              placeholder={t("passwordPlaceholder")}
            />
            {pwFilled && (
              <div className="mt-2" id="pw-strength">
                <div
                  role="meter"
                  aria-valuenow={pwScore}
                  aria-valuemin={0}
                  aria-valuemax={4}
                  aria-label={`${t("passwordStrengthLabel")}: ${strengthLabel}`}
                  className="flex gap-1"
                >
                  {[0, 1, 2, 3].map((i) => (
                    <div
                      key={i}
                      className={`h-1 flex-1 rounded-full transition-colors ${
                        i < pwScore ? strengthColor : "bg-gray-200"
                      }`}
                    />
                  ))}
                </div>
                <p
                  className={`mt-1 text-xs ${strengthTextColor}`}
                  aria-hidden="true"
                >
                  {strengthLabel}
                </p>
              </div>
            )}
            {fieldErrors.password && (
              <p
                id="password-error"
                className="mt-1 text-xs text-red-500"
                role="alert"
              >
                {fieldErrors.password}
              </p>
            )}
          </div>

          <div>
            <label
              className="block text-sm text-gray-600 mb-1.5"
              htmlFor="confirm"
            >
              {t("confirmLabel")}
            </label>
            <input
              id="confirm"
              type="password"
              value={confirm}
              onChange={(e) => {
                setConfirm(e.target.value);
                if (fieldErrors.confirm)
                  setFieldErrors((p) => ({ ...p, confirm: undefined }));
              }}
              required
              autoComplete="new-password"
              aria-invalid={!!fieldErrors.confirm || undefined}
              aria-describedby={
                fieldErrors.confirm ? "confirm-error" : undefined
              }
              className={`w-full bg-white border text-gray-900 rounded-md px-3 py-2 text-sm placeholder:text-gray-400 focus:outline-none focus:ring-1 focus:ring-blue-500 ${
                fieldErrors.confirm ? "border-red-400" : "border-gray-200"
              }`}
              placeholder={t("confirmPlaceholder")}
            />
            {fieldErrors.confirm && (
              <p
                id="confirm-error"
                className="mt-1 text-xs text-red-500"
                role="alert"
              >
                {fieldErrors.confirm}
              </p>
            )}
          </div>

          {error && (
            <div role="alert">
              <p className="text-red-500 text-sm">{error}</p>
              {emailExists && (
                <p className="mt-1 text-sm text-gray-500">
                  <Link
                    href="/login"
                    className="text-blue-600 hover:text-blue-500 font-medium transition-colors"
                  >
                    {t("signIn")}
                  </Link>
                </p>
              )}
            </div>
          )}

          <button
            type="submit"
            disabled={submitting}
            className="w-full bg-blue-600 hover:bg-blue-500 disabled:opacity-50 disabled:cursor-not-allowed text-white rounded-md px-3 py-2 text-sm font-medium transition-colors"
          >
            {submitting ? t("activating") : t("activate")}
          </button>
        </form>

        <p className="mt-4 text-center text-sm text-gray-500">
          {t("alreadyHaveAccount")}{" "}
          <Link
            href="/login"
            className="text-blue-600 hover:text-blue-500 font-medium transition-colors"
          >
            {t("signIn")}
          </Link>
        </p>
    </AuthShell>
  );
}
