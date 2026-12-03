import type { ReactNode } from "react";

import NumiWordmark from "@/components/NumiWordmark";

interface AuthShellProps {
  children: ReactNode;
  align?: "left" | "center";
  topSlot?: ReactNode;
  // NUM-1544: dark brand panel rendered on the left half (lg+), mirroring the
  // Desktop onboarding screen. When present, the form sits on the right half.
  brandPanel?: ReactNode;
}

export default function AuthShell({
  children,
  align = "left",
  topSlot,
  brandPanel,
}: AuthShellProps) {
  const alignment = align === "center" ? "items-center" : "items-start";

  if (brandPanel) {
    return (
      <div className="min-h-screen bg-[#fafaf8] text-[#1b1814]">
        <div className="grid min-h-screen lg:grid-cols-[1fr_1.05fr]">
          <div className="relative hidden overflow-hidden bg-[#1b1814] lg:flex">
            {brandPanel}
          </div>
          <div className="flex flex-col px-6 py-8 sm:px-10 lg:px-14">
            <div className="numi-titlebar-inset flex items-center">
              <div className="lg:hidden">
                <NumiWordmark size="md" href="/" />
              </div>
              <div className="ml-auto">{topSlot}</div>
            </div>
            <div
              className={`mx-auto my-auto flex w-full max-w-sm flex-col py-6 ${alignment}`}
            >
              <div className="w-full">{children}</div>
            </div>
          </div>
        </div>
      </div>
    );
  }

  return (
    <div className="min-h-screen bg-[#fafaf8] px-4 py-12 flex items-center justify-center text-[#1b1814]">
      <div className={`w-full max-w-sm flex flex-col ${alignment}`}>
        <div className="numi-titlebar-inset w-full flex items-center justify-between mb-8">
          <NumiWordmark size="md" href="/" />
          {topSlot}
        </div>
        <div className="w-full">{children}</div>
      </div>
    </div>
  );
}
