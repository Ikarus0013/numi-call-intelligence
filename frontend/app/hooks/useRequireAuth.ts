"use client";

import { useEffect } from "react";
import { useRouter } from "next/navigation";
import { useAuth } from "@/app/context/AuthContext";

export function useRequireAuth(managerOnly = false) {
  const { currentUser, isManager } = useAuth();
  const router = useRouter();

  useEffect(() => {
    if (currentUser === null) {
      // Not yet loaded from localStorage — wait for hydration
      return;
    }
    if (!currentUser) {
      router.replace("/login");
      return;
    }
    if (managerOnly && !isManager) {
      router.replace("/calls");
    }
  }, [currentUser, isManager, managerOnly, router]);

  return { currentUser, isManager };
}
