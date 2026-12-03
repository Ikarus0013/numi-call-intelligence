"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import { SidebarCollapse, SidebarExpand, LogOut } from "iconoir-react";
import { useAuth } from "@/app/context/AuthContext";
import { useSidebarCollapsed } from "@/app/hooks/useSidebarCollapsed";

interface NavItem {
  label: string;
  href: string;
}

interface SidebarProps {
  navItems: NavItem[];
}

export function Sidebar({ navItems }: SidebarProps) {
  // NUM-1409: persisted collapse (was ephemeral useState).
  const { collapsed, toggle } = useSidebarCollapsed("numi:appSidebarCollapsed");
  const pathname = usePathname();
  const { currentUser, logout } = useAuth();

  return (
    <aside
      className={`${
        collapsed ? "w-16" : "w-60"
      } bg-paper flex flex-col flex-shrink-0 transition-[width] duration-150`}
    >
      <div className="p-3 flex justify-end border-b border-gray-100">
        <button
          onClick={toggle}
          className="text-gray-400 hover:text-gray-900 p-1 rounded hover:bg-surface transition-colors"
          aria-label={collapsed ? "Expand sidebar" : "Collapse sidebar"}
        >
          {collapsed
            ? <SidebarExpand width={16} height={16} />
            : <SidebarCollapse width={16} height={16} />}
        </button>
      </div>

      {!collapsed && (
        <div className="px-4 py-3 border-b border-gray-100">
          <span className="text-gray-900 font-semibold text-sm tracking-wide">
            Numi
          </span>
        </div>
      )}

      <nav className="flex-1 px-2 py-3 space-y-0.5">
        {navItems.map((item) => {
          const isActive =
            pathname === item.href || pathname.startsWith(item.href + "/");
          return (
            <Link
              key={item.href}
              href={item.href}
              className={`flex items-center gap-3 px-3 py-2.5 rounded-lg text-sm transition-colors ${
                isActive
                  ? "border-l-2 border-blue-500 bg-blue-50 text-gray-900 pl-[10px]"
                  : "border-l-2 border-transparent text-gray-500 hover:text-gray-900 hover:bg-gray-50 pl-[10px]"
              }`}
            >
              {!collapsed && <span>{item.label}</span>}
            </Link>
          );
        })}
      </nav>

      <div className="p-3 border-t border-gray-200">
        {!collapsed && currentUser && (
          <div className="mb-3">
            <div className="text-sm text-gray-900 font-medium truncate">
              {currentUser.name}
            </div>
            <span
              className={`inline-block mt-1 text-xs px-2 py-0.5 rounded-full font-mono ${
                currentUser.role === "manager" || currentUser.role === "owner"
                  ? "bg-blue-500/20 text-blue-600"
                  : "bg-gray-100 text-gray-500"
              }`}
            >
              {currentUser.role === "manager" || currentUser.role === "owner" ? "Manager" : "Rep"}
            </span>
          </div>
        )}
        <button
          onClick={logout}
          className="flex items-center gap-1.5 text-xs text-gray-400 hover:text-gray-900 transition-colors"
        >
          <LogOut width={12} height={12} />
          {!collapsed && "Logout"}
        </button>
      </div>
    </aside>
  );
}
