"use client";

import { useLocale } from "next-intl";
import { useRouter } from "next/navigation";

function setLocaleCookie(locale: string) {
  document.cookie = `NEXT_LOCALE=${locale}; path=/; max-age=31536000; SameSite=Lax`;
  localStorage.setItem("cc_locale", locale);
}

export function AuthLocaleToggle() {
  const locale = useLocale();
  const router = useRouter();

  function switchLocale(next: string) {
    if (next === locale) return;
    setLocaleCookie(next);
    router.refresh();
  }

  return (
    <div className="flex items-center gap-0.5 bg-white border border-[#e8e2d6] rounded-lg p-0.5">
      {(["de", "en", "nl"] as const).map((lang) => (
        <button
          key={lang}
          type="button"
          onClick={() => switchLocale(lang)}
          className={`px-3 py-1 rounded text-xs font-mono font-semibold transition-colors ${
            locale === lang
              ? "bg-[#b07540] text-white"
              : "text-[#a09488] hover:text-[#1b1814]"
          }`}
        >
          {lang.toUpperCase()}
        </button>
      ))}
    </div>
  );
}
