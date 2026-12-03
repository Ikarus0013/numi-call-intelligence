"use client";

import { useEffect } from "react";
import { useRouter } from "next/navigation";
import { useAuth } from "@/app/context/AuthContext";
import { useQuotaGate } from "@/app/lib/api";
import { useBillingGate } from "@/app/lib/billing";
import Sidebar from "@/components/Sidebar";
import { AttestationModal } from "@/components/consent/AttestationModal";
import { PaywallModal } from "@/components/paywall/PaywallModal";
import { BillingGate } from "@/components/billing/BillingGate";

export default function AppLayout({ children }: { children: React.ReactNode }) {
  const { currentUser, initializing, isMeetingMode } = useAuth();
  const router = useRouter();
  const gate = useQuotaGate();
  const billingGate = useBillingGate();

  // NUM-1520: the legacy sales shell is dead unless the backend still runs
  // with SALES_SURFACE_ENABLED=true AND the workspace is sales-mode. In every
  // other case (meeting-mode account, kill switch off) a direct nav to
  // /dashboard, /calls, … hard-redirects to /meetings — the sales code stays
  // in the tree, but its API routers are unmounted so rendering it would
  // just paint 404s.
  const salesSurfaceDead =
    !!currentUser &&
    (isMeetingMode || currentUser.salesSurfaceEnabled === false);

  useEffect(() => {
    // Wait for silent refresh to complete before deciding to redirect.
    if (initializing) return;
    if (!currentUser) {
      router.replace("/login");
      return;
    }
    if (salesSurfaceDead) {
      router.replace("/meetings");
    }
  }, [currentUser, initializing, router, salesSurfaceDead]);

  // Show nothing while the silent refresh is in flight (prevents /login flash).
  if (initializing) return null;
  if (!currentUser) return null;
  // NUM-1520: never paint the sales chrome while the redirect above lands.
  if (salesSurfaceDead) return null;

  // NUM-779: returning users whose active workspace has not attested
  // consent must see the AttestationModal before any /api/* call. The
  // backend gate (NUM-583) 403s every workspace-scoped route until
  // they attest; without this gate the page renders empty chrome.
  const consentGated = currentUser.consentAttested === false;
  // NUM-1100: meeting-assistant accounts are not on the sales free-tier funnel,
  // so they never see the sales paywall/quota modal.
  const quotaGated = !isMeetingMode && gate !== null;
  // NUM-1739: the hard Paddle subscription gate. Distinct from quotaGated
  // above: that is the free-tier usage meter cleared by booking a call,
  // this is the billing gate cleared by paying. Ordered after consent for
  // the same reason the backend middleware is (no card before consent),
  // and ahead of the quota paywall because a workspace with no
  // subscription has a more fundamental problem than a usage cap.
  const billingGated = !consentGated && billingGate !== null;
  const gated = consentGated || billingGated || quotaGated;

  // NUM-1409: shared "workmat" shell — darker desk (bg-surface) with <main>
  // floating as a rounded white card. Consent + quota gate branches preserved.
  return (
    <div className="flex h-screen overflow-hidden bg-surface">
      <Sidebar />
      <main
        className={`flex-1 overflow-y-auto rounded-2xl border border-line bg-white p-6 shadow-sm my-2 mr-2 ml-1 ${
          gated ? "pointer-events-none select-none blur-sm" : ""
        }`}
        aria-hidden={gated}
      >
        {children}
      </main>
      {consentGated && <AttestationModal />}
      {billingGated && billingGate && <BillingGate payload={billingGate} />}
      {!consentGated && !billingGated && quotaGated && gate && (
        <PaywallModal payload={gate} />
      )}
    </div>
  );
}
