"use client";

// NUM-1100 (SProj3 §11-A): the dedicated meeting-assistant shell.
//
// Same auth guard + consent gate as the sales (app) layout, but with the
// meeting-assistant chrome (MeetSidebar) and NO sales paywall/quota gate —
// meeting-assistant accounts are not on the free-tier sales funnel, so the
// useQuotaGate/PaywallModal path from app/(app)/layout.tsx is intentionally
// absent here. Re-homes /meetings + /meetings/[id] (NUM-1079) under this shell.

import { useEffect } from "react";
import { useRouter } from "next/navigation";
import { useAuth } from "@/app/context/AuthContext";
import { useBillingGate } from "@/app/lib/billing";
import MeetSidebar from "@/components/meet/MeetSidebar";
import { AttestationModal } from "@/components/consent/AttestationModal";
import { BillingGate } from "@/components/billing/BillingGate";

export default function MeetLayout({ children }: { children: React.ReactNode }) {
  const { currentUser, initializing } = useAuth();
  const router = useRouter();
  const billingGate = useBillingGate();

  useEffect(() => {
    // Wait for the silent refresh to complete before deciding to redirect.
    if (initializing) return;
    if (!currentUser) {
      router.replace("/login");
    }
  }, [currentUser, initializing, router]);

  // Show nothing while the silent refresh is in flight (prevents /login flash).
  if (initializing) return null;
  if (!currentUser) return null;

  // NUM-779: workspaces that have not attested consent must see the
  // AttestationModal before any /api/* call; the backend gate (NUM-583) 403s
  // every workspace-scoped route until they attest. This applies to
  // meeting-assistant accounts too, so the gate is kept here.
  const consentGated = currentUser.consentAttested === false;

  // NUM-1739: the hard Paddle subscription gate. Unlike the NUM-1100 note
  // above about the sales paywall, this one DOES apply to meeting-assistant
  // accounts — it is the product's billing gate, not the legacy sales
  // free-tier meter. The store is null whenever BILLING_ENFORCED=false or
  // the workspace is in good standing, so this is inert pre-launch.
  //
  // Consent wins when both apply, mirroring the backend middleware order:
  // we do not ask for a card before the user has consented to the
  // processing they would be paying for.
  const billingGated = !consentGated && billingGate !== null;
  const gated = consentGated || billingGated;

  // NUM-1409: the outer shell carries the darker "desk" (bg-surface); <main>
  // floats above it as a rounded white "workmat" with a margin gap on all
  // sides. The consent-gate blur/pointer-events branch is preserved verbatim.
  return (
    <div className="flex h-screen overflow-hidden bg-surface">
      <MeetSidebar />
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
    </div>
  );
}
