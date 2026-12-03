"use client";

import { useEffect } from "react";
import { useRouter } from "next/navigation";
import { useAuth } from "@/app/context/AuthContext";

export default function PracticeLayout({ children }: { children: React.ReactNode }) {
  const { currentUser, isManager, initializing } = useAuth();
  const router = useRouter();

  useEffect(() => {
    if (initializing) return;
    if (!currentUser) return;
    if (isManager) router.replace("/dashboard");
  }, [currentUser, isManager, initializing, router]);

  if (initializing) return null;
  if (currentUser && isManager) return null;
  return <>{children}</>;
}
