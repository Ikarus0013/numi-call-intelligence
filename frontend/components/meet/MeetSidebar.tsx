"use client";

// NUM-1100 (SProj3 §11-A): sidebar for the dedicated meeting-assistant shell.
// Deliberately minimal vs the sales Sidebar — only the surfaces a meeting
// account needs, a "Numi Meeting Assistant" wordmark, and profile/sign-out.
//
// NUM-1414 (Whispr-style reorg): the top nav is now just the working surfaces
// (Meetings · Chat · Integrations · Pilot). Invite, the perks tab, Language and
// Settings live in a quiet bottom cluster directly above the profile block. The
// EU Compliancy link is intentionally hidden for everyone (route + page kept,
// only the nav link removed) — this is cosmetic nav only and does NOT touch the
// consent/attestation gate in (meet)/layout.tsx, which stays.
//
// NUM-1365: "Invite a colleague" (manager/owner only) opens InviteTeammatesModal
// and is the top item of the bottom cluster (was a standalone button above the
// profile block before this reorg).

import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import {
  Microphone,
  ChatLines,
  Code,
  Download,
  Settings,
  Gift,
  UserPlus,
  LogOut,
  Activity,
  SidebarCollapse,
  SidebarExpand,
} from "iconoir-react";
import { useEffect, useState, type ReactNode } from "react";
import { useAuth } from "@/app/context/AuthContext";
import { useTranslations, useLocale } from "next-intl";
import { useSidebarCollapsed } from "@/app/hooks/useSidebarCollapsed";
import { capture } from "@/app/lib/posthog";
import InviteTeammatesModal from "@/components/meet/InviteTeammatesModal";

const LOCALES = ["de", "en", "nl"] as const;

// NUM-1101: compact DE/EN/NL switch for the meeting shell. Sets the same
// NEXT_LOCALE cookie the auth toggle uses (i18n/request.ts reads it), then
// refreshes so the server components re-render in the chosen language.
// NUM-1414: also renders a single-key icon-rail variant when the sidebar is
// collapsed, so every bottom item stays reachable as an icon with a tooltip.
function MeetLocaleToggle({ collapsed }: { collapsed: boolean }) {
  const locale = useLocale();
  const router = useRouter();
  const t = useTranslations("meetNav");

  function switchLocale(next: string) {
    if (next === locale) return;
    document.cookie = `NEXT_LOCALE=${next}; path=/; max-age=31536000; SameSite=Lax`;
    try {
      localStorage.setItem("cc_locale", next);
    } catch {
      // storage disabled — the cookie above is what actually drives i18n.
    }
    router.refresh();
  }

  if (collapsed) {
    // Cycle to the next locale on click; the current locale shows as the label.
    const idx = LOCALES.indexOf(locale as (typeof LOCALES)[number]);
    const next = LOCALES[(idx + 1) % LOCALES.length];
    return (
      <button
        type="button"
        onClick={() => switchLocale(next)}
        aria-label={t("language")}
        title={`${t("language")}: ${locale.toUpperCase()}`}
        className="flex w-full items-center justify-center rounded-md py-2 text-[11px] font-mono font-semibold text-gray-400 hover:bg-white/60 hover:text-gray-800 transition-colors"
      >
        {locale.toUpperCase()}
      </button>
    );
  }

  return (
    <div className="flex items-center gap-0.5 rounded-lg border border-gray-200/70 bg-white p-0.5">
      {LOCALES.map((lang) => (
        <button
          key={lang}
          type="button"
          onClick={() => switchLocale(lang)}
          className={`flex-1 rounded px-2 py-0.5 text-[11px] font-mono font-semibold transition-colors ${
            locale === lang
              ? "bg-bronze-deep text-white"
              : "text-gray-400 hover:text-gray-800"
          }`}
        >
          {lang.toUpperCase()}
        </button>
      ))}
    </div>
  );
}

// NUM-1545: self-healing latest-DMG alias (0.2.3 today); a plain click
// downloads directly per NUM-1502 — no landing page in between.
const MAC_DMG_URL = "https://updates.numigtm.com/desktop/mac/Numi-latest.dmg";

// NUM-1545: persistent "Download the Mac app" card in the bottom cluster,
// directly above the DE/EN/NL toggle. Not dismissible in v1. Hidden for
// non-macOS user agents and inside the desktop app itself (its Electron UA
// is tagged NumiDesktop/<version>, see desktop/main.js). Known caveat,
// accepted in the NUM-1543 spec: the build is arm64-only and the UA cannot
// reveal CPU arch. The free-month subline carries claim-inventory fine
// print ("credited when paid plans launch").
function DownloadMacAppCard({ collapsed }: { collapsed: boolean }) {
  const t = useTranslations("meetNav");
  // UA sniff runs client-side only; SSR renders nothing, so hydration matches.
  const [visible, setVisible] = useState(false);

  useEffect(() => {
    const ua = navigator.userAgent;
    setVisible(ua.includes("Macintosh") && !ua.includes("NumiDesktop"));
  }, []);

  if (!visible) return null;

  const onClick = () =>
    capture("desktop_download_clicked", { surface: "meet_sidebar", collapsed });

  if (collapsed) {
    return (
      <a
        href={MAC_DMG_URL}
        onClick={onClick}
        aria-label={t("downloadMacApp")}
        title={`${t("downloadMacApp")} · ${t("downloadFreeMonth")}`}
        className="flex w-full items-center justify-center rounded-md py-2 text-bronze hover:bg-white/60 hover:text-bronze-deep transition-colors"
      >
        <Download width={15} height={15} />
      </a>
    );
  }

  return (
    <div className="px-1 py-1">
      <a
        href={MAC_DMG_URL}
        onClick={onClick}
        className="flex items-start gap-2.5 rounded-lg border border-gray-200/70 bg-white px-3 py-2.5 hover:border-bronze/50 transition-colors"
      >
        <span className="w-4 pt-0.5 flex items-center justify-center shrink-0 text-bronze">
          <Download width={15} height={15} />
        </span>
        <span className="flex flex-col min-w-0 leading-snug">
          <span className="text-[13px] text-gray-800 font-medium">
            {t("downloadMacApp")}
          </span>
          <span className="text-[11px] text-bronze-deep">
            {t("downloadFreeMonth")}
          </span>
          <span className="text-[10px] text-gray-400">
            {t("downloadFinePrint")}
          </span>
        </span>
      </a>
    </div>
  );
}

interface NavItem {
  label: string;
  href: string;
  icon: ReactNode;
}

function matchesSection(pathname: string, href: string): boolean {
  return pathname === href || pathname.startsWith(href + "/");
}

function NavLink({
  item,
  pathname,
  collapsed,
}: {
  item: NavItem;
  pathname: string;
  collapsed: boolean;
}) {
  const active = matchesSection(pathname, item.href);
  return (
    <Link
      href={item.href}
      title={collapsed ? item.label : undefined}
      className={`flex items-center rounded-md text-[13px] transition-colors ${
        collapsed ? "justify-center px-0 py-2" : "gap-2.5 px-3 py-1.5"
      } ${
        active
          ? "bg-white text-ink font-medium shadow-sm"
          : "text-gray-500 hover:text-gray-800 hover:bg-white/60"
      }`}
    >
      <span
        className={`w-4 flex items-center justify-center shrink-0 ${
          active ? "text-bronze" : "text-gray-400"
        }`}
      >
        {item.icon}
      </span>
      {!collapsed && <span className="flex-1 truncate">{item.label}</span>}
    </Link>
  );
}

// NUM-1414: a NavLink-styled button (opens a modal rather than navigating), used
// for the manager-only "Invite a colleague" item at the top of the cluster.
function NavButton({
  label,
  icon,
  onClick,
  collapsed,
}: {
  label: string;
  icon: ReactNode;
  onClick: () => void;
  collapsed: boolean;
}) {
  return (
    <button
      type="button"
      onClick={onClick}
      aria-label={collapsed ? label : undefined}
      title={collapsed ? label : undefined}
      className={`flex w-full items-center rounded-md text-[13px] text-gray-500 transition-colors hover:bg-white/60 hover:text-gray-800 ${
        collapsed ? "justify-center px-0 py-2" : "gap-2.5 px-3 py-1.5"
      }`}
    >
      <span className="w-4 flex items-center justify-center shrink-0 text-gray-400">
        {icon}
      </span>
      {!collapsed && <span className="flex-1 truncate text-left">{label}</span>}
    </button>
  );
}

export default function MeetSidebar() {
  const { currentUser, logout, isManager } = useAuth();
  const pathname = usePathname() ?? "";
  const t = useTranslations("meetNav");
  const [inviteOpen, setInviteOpen] = useState(false);
  // NUM-1409: reversible, persisted collapse. Collapsed = icon rail.
  const { collapsed, toggle } = useSidebarCollapsed("numi:meetSidebarCollapsed");

  const activeWorkspace = currentUser?.workspaces?.find(
    (w) => w.id === currentUser.workspace_id,
  );

  // Top nav — the working surfaces only. NUM-1414 moved Settings to the bottom
  // cluster and hid EU Compliancy (route/page kept, link removed for everyone).
  const nav: NavItem[] = [
    { label: t("meetings"), href: "/meetings", icon: <Microphone width={15} height={15} /> },
    // NUM-1368: Chat is a first-class surface (Otter-style), named exactly "Chat".
    { label: t("chat"), href: "/meet/chat", icon: <ChatLines width={15} height={15} /> },
    { label: t("integrations"), href: "/meet/integrations", icon: <Code width={15} height={15} /> },
    // NUM-1329: pilot observability board. Manager/owner-only — it aggregates
    // the whole workspace's pipeline health, not one user's meetings.
    ...(isManager
      ? [{ label: t("pilot"), href: "/meet/pilot", icon: <Activity width={15} height={15} /> }]
      : []),
  ];

  return (
    <aside
      className={`flex flex-col h-full shrink-0 bg-surface transition-[width] duration-150 ${
        collapsed ? "w-14" : "w-56"
      }`}
    >
      {/* Header: wordmark + collapse toggle */}
      <div
        className={`numi-titlebar-inset pt-4 pb-3 flex items-center gap-2 ${
          collapsed ? "px-2 justify-center" : "px-4 justify-between"
        }`}
      >
        {!collapsed && (
          <Link href="/meetings" className="inline-flex items-center gap-2 min-w-0">
            {/* NUM-1183: the dog mark is the header logo, never a letter avatar. */}
            <img
              src="/numi-dog-mark.png"
              alt=""
              aria-hidden="true"
              width={24}
              height={24}
              className="w-6 h-6 shrink-0"
            />
            <span className="flex flex-col leading-none min-w-0">
              <span className="text-gray-800 font-medium text-[13px] tracking-tight">
                Numi
              </span>
              <span className="text-[10px] text-gray-400 tracking-wide truncate">
                {t("product")}
              </span>
            </span>
          </Link>
        )}
        <button
          type="button"
          onClick={toggle}
          aria-label={collapsed ? "Expand sidebar" : "Collapse sidebar"}
          title={collapsed ? "Expand sidebar" : "Collapse sidebar"}
          className="p-1.5 rounded-md text-gray-400 hover:text-gray-700 hover:bg-white/70 transition-colors shrink-0"
        >
          {collapsed ? (
            <SidebarExpand width={16} height={16} />
          ) : (
            <SidebarCollapse width={16} height={16} />
          )}
        </button>
      </div>

      {!collapsed && activeWorkspace && (
        <p className="px-4 pb-2 text-[10px] text-gray-400 font-medium uppercase tracking-widest truncate">
          {activeWorkspace.name}
        </p>
      )}

      {/* Nav */}
      <nav className="flex-1 px-2 pt-1 pb-3 space-y-px overflow-y-auto">
        {nav.map((item) => (
          <NavLink key={item.href} item={item} pathname={pathname} collapsed={collapsed} />
        ))}
      </nav>

      {/* Bottom cluster (NUM-1414, Whispr-style) — a quiet group separated from
          the main nav. Order top->bottom:
          Invite a colleague · Get a month free · Mac-app download (NUM-1545,
          macOS browsers only) · Language · Settings · profile. */}
      <div className="border-t border-gray-200/60 px-2 pt-2 pb-1 space-y-px">
        {/* NUM-1365: manager/owner-only invite — opens the copy-link modal. */}
        {isManager && (
          <NavButton
            label={t("inviteColleague")}
            icon={<UserPlus width={15} height={15} />}
            onClick={() => setInviteOpen(true)}
            collapsed={collapsed}
          />
        )}
        <NavLink
          item={{
            label: t("getMonthFree"),
            href: "/meet/perks",
            icon: <Gift width={15} height={15} />,
          }}
          pathname={pathname}
          collapsed={collapsed}
        />
        {/* NUM-1545: Mac-app download card (macOS browsers only, never in-app). */}
        <DownloadMacAppCard collapsed={collapsed} />
        {/* Language — meeting-assistant accounts span DE/EN/NL (Zaandata is NL). */}
        <div className={collapsed ? "" : "px-1 py-1"}>
          <MeetLocaleToggle collapsed={collapsed} />
        </div>
        <NavLink
          item={{
            label: t("settings"),
            href: "/meet/settings",
            icon: <Settings width={15} height={15} />,
          }}
          pathname={pathname}
          collapsed={collapsed}
        />
      </div>

      {/* Bottom: profile + sign out */}
      <div className="border-t border-gray-200/60">
        {collapsed ? (
          <div className="py-2.5 flex flex-col items-center gap-1.5">
            <div
              className="w-7 h-7 rounded-full bg-white border border-gray-200/70 flex items-center justify-center text-[11px] text-bronze-deep font-medium"
              title={currentUser?.name ?? ""}
            >
              {currentUser?.name?.[0]?.toUpperCase() ?? "?"}
            </div>
            <button
              onClick={logout}
              aria-label={t("signOut")}
              title={t("signOut")}
              className="p-1.5 rounded-md text-gray-400 hover:text-gray-700 hover:bg-white/70 transition-colors"
            >
              <LogOut width={13} height={13} />
            </button>
          </div>
        ) : (
          <div className="px-3 py-2.5 flex items-center gap-2">
            <div className="w-6 h-6 rounded-full bg-white border border-gray-200/70 flex items-center justify-center text-[11px] text-bronze-deep font-medium shrink-0">
              {currentUser?.name?.[0]?.toUpperCase() ?? "?"}
            </div>
            <div className="min-w-0 flex-1">
              <p className="text-gray-800 text-[12px] font-medium truncate leading-tight">
                {currentUser?.name ?? "—"}
              </p>
              <span className="text-[10px] text-gray-400 leading-tight truncate block">
                {currentUser?.email ?? ""}
              </span>
            </div>
            <button
              onClick={logout}
              aria-label={t("signOut")}
              title={t("signOut")}
              className="p-1.5 rounded-md text-gray-400 hover:text-gray-700 hover:bg-white/70 transition-colors shrink-0"
            >
              <LogOut width={13} height={13} />
            </button>
          </div>
        )}
      </div>

      {isManager && (
        <InviteTeammatesModal open={inviteOpen} onClose={() => setInviteOpen(false)} />
      )}
    </aside>
  );
}
