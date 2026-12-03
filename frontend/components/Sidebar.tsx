"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import { useState, useRef, useEffect } from "react";
import {
  Dashboard,
  Phone,
  LogOut,
  Community,
  StatsReport,
  ChatLines,
  OpenBook,
  Settings,
  NavArrowDown,
  NavArrowRight,
  Check,
  ListSelect,
  SidebarCollapse,
  SidebarExpand,
} from "iconoir-react";
import type { ReactNode } from "react";
import { useAuth } from "@/app/context/AuthContext";
import { useTranslations } from "next-intl";
import NumiWordmark from "@/components/NumiWordmark";
import { UsageCard } from "@/components/sidebar/UsageCard";
import { useSidebarCollapsed } from "@/app/hooks/useSidebarCollapsed";

interface NavItem {
  label: string;
  href?: string;
  icon?: ReactNode;
  badgeCount?: number;
  children?: NavItem[];
}

function matchesSection(pathname: string, href: string): boolean {
  return pathname === href || pathname.startsWith(href + "/");
}

function findActiveChild(children: NavItem[], pathname: string): NavItem | null {
  let best: NavItem | null = null;
  let bestLen = -1;
  for (const child of children) {
    if (!child.href) continue;
    if (matchesSection(pathname, child.href) && child.href.length > bestLen) {
      best = child;
      bestLen = child.href.length;
    }
  }
  return best;
}

// ---------------------------------------------------------------------------
// WorkspaceSwitcher
// ---------------------------------------------------------------------------
function WorkspaceSwitcher() {
  const { currentUser, switchWorkspace } = useAuth();
  const [open, setOpen] = useState(false);
  const [switching, setSwitching] = useState(false);
  const ref = useRef<HTMLDivElement>(null);

  // Close on outside click
  useEffect(() => {
    function handler(e: MouseEvent) {
      if (ref.current && !ref.current.contains(e.target as Node)) {
        setOpen(false);
      }
    }
    if (open) document.addEventListener("mousedown", handler);
    return () => document.removeEventListener("mousedown", handler);
  }, [open]);

  if (!currentUser) return null;

  const workspaces = currentUser.workspaces ?? [];
  const activeWorkspace = workspaces.find((w) => w.id === currentUser.workspace_id);
  const otherWorkspaces = workspaces.filter((w) => w.id !== currentUser.workspace_id);

  // Only show switcher if user has more than one workspace
  if (workspaces.length <= 1) {
    return (
      <div className="px-4 pb-2 pt-1">
        <p className="text-[10px] text-gray-400 font-medium uppercase tracking-widest truncate">
          {activeWorkspace?.name ?? "Workspace"}
        </p>
      </div>
    );
  }

  async function handleSwitch(workspaceId: string) {
    setSwitching(true);
    setOpen(false);
    try {
      await switchWorkspace(workspaceId);
    } finally {
      setSwitching(false);
    }
  }

  return (
    <div ref={ref} className="relative px-2 pb-2 pt-1">
      <button
        onClick={() => setOpen((v) => !v)}
        disabled={switching}
        className="flex items-center gap-1.5 w-full px-2 py-1 rounded-md text-[12px] text-gray-600 hover:text-gray-900 hover:bg-white/70 transition-colors disabled:opacity-50"
      >
        <span className="flex-1 truncate text-left font-medium">
          {activeWorkspace?.name ?? "Workspace"}
        </span>
        <NavArrowDown width={10} height={10} className={`shrink-0 transition-transform ${open ? "rotate-180" : ""}`} />
      </button>

      {open && (
        <div className="absolute left-2 right-2 top-full z-50 mt-1 rounded-lg border border-gray-200 bg-white shadow-lg py-1">
          {workspaces.map((ws) => (
            <button
              key={ws.id}
              onClick={() => ws.id !== currentUser.workspace_id && handleSwitch(ws.id)}
              className={`flex items-center gap-2 w-full px-3 py-1.5 text-[12px] text-left transition-colors ${
                ws.id === currentUser.workspace_id
                  ? "text-gray-900 font-medium cursor-default"
                  : "text-gray-500 hover:text-gray-900 hover:bg-gray-50 cursor-pointer"
              }`}
            >
              <span className="flex-1 truncate">{ws.name}</span>
              {ws.id === currentUser.workspace_id && (
                <Check width={11} height={11} className="shrink-0 text-bronze" />
              )}
            </button>
          ))}
        </div>
      )}
    </div>
  );
}

// ---------------------------------------------------------------------------
// NavLink — one top-level nav entry (shared by main nav and pinned Settings)
// ---------------------------------------------------------------------------
function NavLink({
  item,
  pathname,
  collapsed = false,
}: {
  item: NavItem;
  pathname: string;
  collapsed?: boolean;
}) {
  const hasChildren = !!item.children && item.children.length > 0;
  const parentHref = item.href ?? item.children?.[0]?.href ?? "#";
  const sectionActive = item.href
    ? matchesSection(pathname, item.href)
    : !!item.children?.some((c) => c.href && matchesSection(pathname, c.href));
  const activeChild =
    hasChildren && sectionActive ? findActiveChild(item.children!, pathname) : null;
  const parentVisuallyActive = sectionActive && !activeChild;

  return (
    <div>
      <Link
        href={parentHref}
        title={collapsed ? item.label : undefined}
        className={`flex items-center rounded-md text-[13px] transition-colors ${
          collapsed ? "justify-center px-0 py-2" : "gap-2.5 px-3 py-1.5"
        } ${
          parentVisuallyActive
            ? "bg-white text-ink font-medium shadow-sm"
            : sectionActive
            ? "text-gray-800 font-medium hover:bg-white/60"
            : "text-gray-500 hover:text-gray-800 hover:bg-white/60"
        }`}
      >
        {item.icon && (
          <span
            className={`w-4 flex items-center justify-center shrink-0 ${
              sectionActive ? "text-bronze" : "text-gray-400"
            }`}
          >
            {item.icon}
          </span>
        )}
        {!collapsed && <span className="flex-1 truncate">{item.label}</span>}
        {!collapsed && item.badgeCount != null && item.badgeCount > 0 && (
          <span className="text-[10px] font-mono text-gray-400 tabular-nums shrink-0">
            {item.badgeCount}
          </span>
        )}
        {!collapsed && hasChildren && (
          <span
            className={`shrink-0 ${
              sectionActive ? "text-gray-500" : "text-gray-300"
            }`}
            aria-hidden="true"
          >
            {sectionActive ? (
              <NavArrowDown width={12} height={12} />
            ) : (
              <NavArrowRight width={12} height={12} />
            )}
          </span>
        )}
      </Link>

      {!collapsed && hasChildren && sectionActive && (
        <div className="mt-px mb-1 ml-[22px] border-l border-gray-300/60 space-y-px animate-fade-in">
          {item.children!.map((child) => {
            if (!child.href) return null;
            const active = activeChild?.href === child.href;
            return (
              <Link
                key={child.href}
                href={child.href}
                className={`flex items-center pl-[15px] pr-3 py-1.5 rounded-md text-[12.5px] transition-colors ${
                  active
                    ? "bg-bronze/10 text-bronze-deep font-medium"
                    : "text-gray-500 hover:text-gray-800 hover:bg-white/60"
                }`}
              >
                <span className="flex-1 truncate">{child.label}</span>
                {child.badgeCount != null && child.badgeCount > 0 && (
                  <span
                    className={`text-[10px] font-mono tabular-nums shrink-0 ${
                      active ? "text-bronze" : "text-gray-400"
                    }`}
                  >
                    {child.badgeCount}
                  </span>
                )}
              </Link>
            );
          })}
        </div>
      )}
    </div>
  );
}

// ---------------------------------------------------------------------------
// Sidebar
// ---------------------------------------------------------------------------
export default function Sidebar() {
  const { currentUser, isManager, logout } = useAuth();
  const pathname = usePathname() ?? "";
  const t = useTranslations("nav");
  // NUM-1409: reversible, persisted collapse. Collapsed = icon rail.
  const { collapsed, toggle } = useSidebarCollapsed("numi:sidebarCollapsed");

  const practiceChildren: NavItem[] = [
    { label: t("practiceSessions"), href: "/practice" },
    { label: t("practiceInsights"), href: "/practice/insights" },
  ];

  // Settings is pinned to the bottom group (NUM-813), not part of main nav.
  const MANAGER_NAV: NavItem[] = [
    { label: t("dashboard"), href: "/dashboard", icon: <Dashboard width={15} height={15} /> },
    { label: t("allCalls"), href: "/calls", icon: <Phone width={15} height={15} /> },
    { label: t("triage"), href: "/triage", icon: <ListSelect width={15} height={15} /> },
    { label: t("team"), href: "/team", icon: <Community width={15} height={15} /> },
    { label: t("training"), href: "/training", icon: <OpenBook width={15} height={15} /> },
  ];

  const REP_NAV: NavItem[] = [
    { label: t("myCalls"), href: "/calls", icon: <Phone width={15} height={15} /> },
    { label: t("myPerformance"), href: "/performance", icon: <StatsReport width={15} height={15} /> },
    {
      label: t("practice"),
      href: "/practice",
      icon: <ChatLines width={15} height={15} />,
      children: practiceChildren,
    },
    { label: t("training"), href: "/training", icon: <OpenBook width={15} height={15} /> },
  ];

  const settingsItem: NavItem = {
    label: t("settings"),
    href: "/settings",
    icon: <Settings width={15} height={15} />,
  };

  const nav = isManager ? MANAGER_NAV : REP_NAV;

  return (
    <aside
      className={`flex flex-col h-full shrink-0 bg-surface transition-[width] duration-150 ${
        collapsed ? "w-14" : "w-56"
      }`}
    >
      {/* Header: wordmark + collapse toggle */}
      <div
        className={`numi-titlebar-inset pt-4 pb-1 flex items-center gap-2 ${
          collapsed ? "px-2 justify-center" : "px-4 justify-between"
        }`}
      >
        {!collapsed && <NumiWordmark size="sm" />}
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

      {!collapsed && <WorkspaceSwitcher />}

      {/* Nav */}
      <nav className="flex-1 px-2 pt-1 pb-3 space-y-px overflow-y-auto">
        {!collapsed && (
          <p className="px-3 pb-1.5 pt-2 text-[10px] font-medium text-gray-400 uppercase tracking-widest select-none">
            {isManager ? t("management") : t("myWork")}
          </p>
        )}
        {nav.map((item) => (
          <NavLink
            key={item.href ?? item.label}
            item={item}
            pathname={pathname}
            collapsed={collapsed}
          />
        ))}
      </nav>

      {/* Bottom group: Settings, trial usage, profile (NUM-813) */}
      <div className="border-t border-gray-200/60 pt-2">
        <div className="px-2 pb-2">
          <NavLink item={settingsItem} pathname={pathname} collapsed={collapsed} />
        </div>

        {isManager && !collapsed && <UsageCard />}

        {collapsed ? (
          <div className="py-2.5 border-t border-gray-200/60 flex flex-col items-center gap-1.5">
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
          <div className="px-3 py-2.5 border-t border-gray-200/60 flex items-center gap-2">
            <div className="w-6 h-6 rounded-full bg-white border border-gray-200/70 flex items-center justify-center text-[11px] text-bronze-deep font-medium shrink-0">
              {currentUser?.name?.[0]?.toUpperCase() ?? "?"}
            </div>
            <div className="min-w-0 flex-1">
              <p className="text-gray-800 text-[12px] font-medium truncate leading-tight">
                {currentUser?.name ?? "—"}
              </p>
              <span className="text-[10px] text-gray-400 leading-tight">
                {isManager ? t("manager") : t("rep")}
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
    </aside>
  );
}
