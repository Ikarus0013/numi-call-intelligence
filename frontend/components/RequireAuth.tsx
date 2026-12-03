"use client";

import { useEffect, useState, ReactNode } from "react";
import { useRouter } from "next/navigation";
import { useAuth } from "@/app/context/AuthContext";

interface Props {
  children: ReactNode;
  managerOnly?: boolean;
}

export default function RequireAuth({ children, managerOnly = false }: Props) {
  const { currentUser, isManager } = useAuth();
  const router = useRouter();
  const [ready, setReady] = useState(false);

  useEffect(() => {
    // Defer until auth hydrates from localStorage
    const timeout = setTimeout(() => {
      if (!currentUser) {
        router.replace("/login");
      } else if (managerOnly && !isManager) {
        router.replace("/calls");
      } else {
        setReady(true);
      }
    }, 0);
    return () => clearTimeout(timeout);
  }, [currentUser, isManager, managerOnly, router]);

  if (!ready) return null;
  return <>{children}</>;
}
