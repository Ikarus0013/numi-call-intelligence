"use client";

/**
 * PaywallModal — full-screen paywall shown when the API returns 402.
 *
 * Mounted from (app)/layout when `useQuotaGate()` returns a non-null
 * payload. The underlying app is blurred (the layout does that), and
 * this overlay renders a two-column dialog: copy on the left, Cal.com
 * inline embed on the right. NUM-405 §4 / NUM-672.
 */

import Cal, { getCalApi } from "@calcom/embed-react";
import { useEffect, useRef } from "react";

import type { QuotaGatePayload } from "@/app/lib/api";
import { capture } from "@/app/lib/posthog";

const SUPPORT_EMAIL = "ron@numigtm.com";

const VALUE_BULLETS = [
  "Pilot covers up to 25 calls/week per rep",
  "Direct line to the founder during onboarding",
  "Cancel anytime — we'll never auto-charge you",
];

function headline(reason: QuotaGatePayload["reason"]): string {
  if (reason === "trial_expired") return "Your 7-day trial is up.";
  return "You've reviewed 3 calls. Ready for the full pilot?";
}

function calLinkSlug(calLink: string): string {
  // `https://cal.com/ronjunior/meet-greet` → `ronjunior/meet-greet`.
  // The embed component takes the slug only; the full URL would 404.
  try {
    const u = new URL(calLink);
    return u.pathname.replace(/^\//, "");
  } catch {
    return calLink.replace(/^https?:\/\/cal\.com\//, "");
  }
}

export function PaywallModal({ payload }: { payload: QuotaGatePayload }) {
  // NUM-693: paywall_viewed fires once per mount. The Cal embed wires
  // cal_embed_loaded + cal_booking_started off PostHog's namespaced
  // Cal events.
  const viewedRef = useRef(false);
  useEffect(() => {
    if (viewedRef.current) return;
    viewedRef.current = true;
    capture("paywall_viewed", {
      reason: payload.reason,
      calls_processed: payload.quota.calls_processed,
      calls_limit: payload.quota.calls_limit,
      trial_ends_at: payload.quota.trial_ends_at,
    });
  }, [payload.reason, payload.quota.calls_processed, payload.quota.calls_limit, payload.quota.trial_ends_at]);

  // Track whether the user booked while the modal was open so unmount
  // can fire the right disposition: dismissed (closed without booking)
  // vs. a non-dismiss flow when booking succeeded.
  const bookingStartedRef = useRef(false);

  useEffect(() => {
    let cancelled = false;
    (async () => {
      const cal = await getCalApi();
      // Light theme matches the rest of the app shell; safe default.
      cal("ui", { theme: "light", hideEventTypeDetails: false });
      // Cal's namespaced event bus mirrors the iframe lifecycle. We
      // forward the two we care about to PostHog and ignore the rest.
      cal("on", {
        action: "linkReady",
        callback: () => {
          if (cancelled) return;
          capture("cal_embed_loaded", { reason: payload.reason });
        },
      });
      cal("on", {
        action: "bookingSuccessful",
        callback: () => {
          if (cancelled) return;
          bookingStartedRef.current = true;
          capture("paywall_cta_clicked", {
            reason: payload.reason,
            source: "cal_embed",
          });
          capture("cal_booking_started", { reason: payload.reason });
        },
      });
    })();
    return () => {
      cancelled = true;
      if (!bookingStartedRef.current) {
        capture("paywall_dismissed", { reason: payload.reason });
      }
    };
  }, [payload.reason]);

  const slug = calLinkSlug(payload.paywall.cal_link);

  return (
    <div
      role="dialog"
      aria-modal="true"
      aria-labelledby="paywall-headline"
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/40 p-4"
    >
      <div className="grid w-full max-w-5xl grid-cols-1 overflow-hidden rounded-2xl bg-white shadow-2xl md:grid-cols-2">
        {/* Left column — pitch */}
        <div className="flex flex-col justify-between gap-8 p-8 md:p-10">
          <div>
            <h2
              id="paywall-headline"
              className="text-2xl font-semibold leading-tight text-gray-900"
            >
              {headline(payload.reason)}
            </h2>
            <p className="mt-3 text-sm text-gray-600">
              Book a 20-minute pilot call with the founder. We'll wire
              your team up and you keep reviewing calls without limits.
            </p>
            <ul className="mt-6 space-y-3">
              {VALUE_BULLETS.map((b) => (
                <li
                  key={b}
                  className="flex items-start gap-2 text-sm text-gray-700"
                >
                  <span
                    aria-hidden="true"
                    className="mt-1.5 inline-block h-1.5 w-1.5 flex-shrink-0 rounded-full bg-gray-900"
                  />
                  <span>{b}</span>
                </li>
              ))}
            </ul>
            <p className="mt-6 text-xs text-gray-500">
              We'll never auto-charge you. Pilot pricing is set together
              after the call.
            </p>
          </div>

          <div className="border-t border-gray-100 pt-4 text-xs text-gray-500">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <span>
                Already booked?{" "}
                <button
                  type="button"
                  onClick={() => {
                    capture("paywall_cta_clicked", {
                      reason: payload.reason,
                      source: "refresh",
                    });
                    window.location.reload();
                  }}
                  className="font-medium text-gray-900 underline underline-offset-2 hover:text-black"
                >
                  Refresh
                </button>
              </span>
              <a
                href={`mailto:${SUPPORT_EMAIL}`}
                className="font-medium text-gray-900 underline underline-offset-2 hover:text-black"
              >
                {SUPPORT_EMAIL}
              </a>
            </div>
          </div>
        </div>

        {/* Right column — Cal embed */}
        <div className="min-h-[520px] border-t border-gray-100 bg-gray-50 md:border-l md:border-t-0">
          <Cal
            calLink={slug}
            style={{ width: "100%", height: "100%", overflow: "scroll" }}
            config={{ layout: "month_view" }}
          />
        </div>
      </div>
    </div>
  );
}
