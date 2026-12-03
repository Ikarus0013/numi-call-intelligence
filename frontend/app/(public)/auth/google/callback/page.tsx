"use client";

import { Suspense, useEffect, useRef, useState } from "react";
import { useRouter, useSearchParams } from "next/navigation";
import Link from "next/link";
import { useTranslations } from "next-intl";

import { useAuth, homePathForUser } from "@/app/context/AuthContext";

type State = "exchanging" | "error";

function GoogleCallbackInner() {
  const t = useTranslations("googleCallback");
  const router = useRouter();
  const searchParams = useSearchParams();
  const { bootstrapSession } = useAuth();

  const [state, setState] = useState<State>("exchanging");
  const [errorCode, setErrorCode] = useState<string>("");
  const didRun = useRef(false);

  useEffect(() => {
    if (didRun.current) return;
    didRun.current = true;

    const oauthError = searchParams.get("error");
    if (oauthError) {
      setErrorCode(oauthError);
      setState("error");
      return;
    }

    // NUM-667: backend mints an onboarding_token for Google users without a
    // workspace (brand-new signups, or returning OAuth users who abandoned
    // the wizard). Branch on which token is present.
    const onboardingToken = searchParams.get("onboarding_token");
    if (onboardingToken) {
      sessionStorage.setItem("onboarding_token", onboardingToken);
      router.replace("/onboarding");
      return;
    }

    const accessToken = searchParams.get("access_token");
    const refreshToken = searchParams.get("refresh_token");

    if (!accessToken || !refreshToken) {
      setErrorCode("missing_tokens");
      setState("error");
      return;
    }

    (async () => {
      try {
        // NUM-1166: route by productMode so meeting-mode accounts land in the
        // (meet) shell instead of the sales dashboard.
        const user = await bootstrapSession(accessToken, refreshToken);
        router.replace(homePathForUser(user));
      } catch {
        setErrorCode("bootstrap_failed");
        setState("error");
      }
    })();
  }, [searchParams, router, bootstrapSession]);

  return (
    <div className="min-h-screen bg-gray-50 flex items-center justify-center px-4">
      <div className="w-full max-w-sm text-center">
        {state === "exchanging" && (
          <>
            <div
              className="inline-block w-8 h-8 rounded-full border-2 border-blue-600 border-t-transparent animate-spin mb-4"
              role="status"
              aria-label={t("signingIn")}
            />
            <p className="text-gray-600 text-sm">{t("signingIn")}</p>
          </>
        )}

        {state === "error" && (
          <>
            <div
              className="inline-flex items-center justify-center w-14 h-14 rounded-full bg-red-50 mb-4"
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
                className="text-red-500"
              >
                <circle cx="12" cy="12" r="10" />
                <line x1="15" y1="9" x2="9" y2="15" />
                <line x1="9" y1="9" x2="15" y2="15" />
              </svg>
            </div>
            <h1 className="text-gray-900 text-xl font-semibold tracking-tight mb-2">
              {t("errorTitle")}
            </h1>
            <p className="text-gray-500 text-sm mb-6">
              {errorCode === "access_denied"
                ? t("errorAccessDenied")
                : t("errorGeneric")}
            </p>
            <Link
              href="/signup"
              className="inline-block bg-blue-600 hover:bg-blue-500 text-white rounded-md px-4 py-2 text-sm font-medium transition-colors"
            >
              {t("backToSignup")}
            </Link>
          </>
        )}
      </div>
    </div>
  );
}

function ExchangingFallback() {
  return (
    <div className="min-h-screen bg-gray-50 flex items-center justify-center px-4">
      <div className="text-center">
        <div className="inline-block w-8 h-8 rounded-full border-2 border-blue-600 border-t-transparent animate-spin mb-4" />
      </div>
    </div>
  );
}

export default function GoogleCallbackPage() {
  return (
    <Suspense fallback={<ExchangingFallback />}>
      <GoogleCallbackInner />
    </Suspense>
  );
}
