"use client";

import { ReactNode, useEffect } from "react";
import { useRouter } from "next/navigation";
import { useAuth } from "@/app/context/AuthContext";
import { Sidebar } from "./Sidebar";

interface NavItem {
  label: string;
  href: string;
}

interface AppShellProps {
  children: ReactNode;
  navItems: NavItem[];
  requireManager?: boolean;
}

export function AppShell({ children, navItems, requireManager = false }: AppShellProps) {
  const { currentUser, accessToken, initializing } = useAuth();
  const router = useRouter();

  useEffect(() => {
    if (initializing) return;
    if (!accessToken) {
      router.push("/login");
    } else if (requireManager && currentUser?.role !== "manager" && currentUser?.role !== "owner") {
      router.push("/calls");
    }
  }, [accessToken, currentUser, requireManager, router, initializing]);

  if (initializing || !accessToken || !currentUser) return null;
  if (requireManager && currentUser.role !== "manager" && currentUser.role !== "owner") return null;

  // NUM-1409: shared "workmat" shell — darker desk (bg-surface) with <main>
  // floating as a rounded white card.
  return (
    <div className="flex h-screen bg-surface text-gray-900 overflow-hidden">
      <Sidebar navItems={navItems} />
      <main className="flex-1 overflow-y-auto rounded-2xl border border-line bg-white p-6 shadow-sm my-2 mr-2 ml-1 animate-fade-in">
        {children}
      </main>
    </div>
  );
}
