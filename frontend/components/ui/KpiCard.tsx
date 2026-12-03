import { BentoCard } from "@/components/layout/BentoCard";

interface Props {
  title: string;
  value: string | number;
  subtitle?: string;
  colSpan?: number;
}

export function KpiCard({ title, value, subtitle, colSpan = 4 }: Props) {
  return (
    <BentoCard colSpan={colSpan}>
      <p className="text-xs text-gray-500 font-medium uppercase tracking-wider mb-2">
        {title}
      </p>
      <p className="text-3xl font-semibold text-gray-900 leading-none">{value}</p>
      {subtitle && (
        <p className="text-xs text-gray-500 mt-1">{subtitle}</p>
      )}
    </BentoCard>
  );
}
