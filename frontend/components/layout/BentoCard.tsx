import { ReactNode } from "react";

interface Props {
  children: ReactNode;
  colSpan?: number;
  className?: string;
}

export function BentoCard({ children, colSpan = 4, className = "" }: Props) {
  return (
    <div
      className={`col-span-${colSpan} bg-white border border-gray-200 rounded-xl p-5 ${className}`}
    >
      {children}
    </div>
  );
}
