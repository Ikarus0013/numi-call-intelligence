"use client";

import Image from "next/image";
import { useTranslations } from "next-intl";

// NUM-1544: dark brand panel for the auth split-screen, mirroring the Desktop
// app's onboarding screen (dog mark top-left, product headline low, a quiet
// "sovereign by default" footer). Flat ink — no gradient, no texture. Rendered
// only on lg+ by AuthShell; on mobile the form panel carries the wordmark.
export default function AuthBrandPanel() {
  const t = useTranslations("authBrand");

  return (
    <div className="relative z-10 flex h-full w-full flex-col px-12 py-12">
      <div className="numi-titlebar-inset flex items-center gap-3">
        <span
          aria-hidden="true"
          className="grid h-11 w-11 place-items-center rounded-2xl bg-white"
        >
          <Image
            src="/numi-dog-mark.png"
            alt=""
            width={30}
            height={30}
            className="h-[30px] w-[30px]"
          />
        </span>
        <span className="text-[19px] font-semibold tracking-tight text-white">
          Numi
        </span>
      </div>

      <h2 className="mt-auto max-w-[15ch] text-[38px] font-semibold leading-[1.08] tracking-tight text-white">
        {t("headline")}
      </h2>

      <div className="mt-14">
        <p className="text-[15px] font-semibold text-white">
          {t("footerTitle")}
        </p>
        <p className="mt-1.5 max-w-xs text-sm leading-relaxed text-white/55">
          {t("footerBody")}
        </p>
      </div>
    </div>
  );
}
