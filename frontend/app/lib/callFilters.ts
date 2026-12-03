// NUM-782: extracted from app/(app)/calls/page.tsx so the "This week"
// filter is unit-testable. The shipped bug was that a NULL/Invalid-Date
// call_date silently disappeared from date-bounded views (.filter
// dropped them) while the KPI card counted them via a different
// week-boundary helper. Both rules now live here:
//   - isoWeekStart() defines the canonical "This week" cutoff.
//   - filterByPeriod() never drops a call for a missing/unparseable date.

export type FilterPeriod = "week" | "month" | "all";

export interface DatedCall {
  call_date: string | null | undefined;
}

export function isoWeekStart(now: Date): Date {
  const d = new Date(now);
  d.setHours(0, 0, 0, 0);
  const day = (d.getDay() + 6) % 7;
  d.setDate(d.getDate() - day);
  return d;
}

export function filterByPeriod<T extends DatedCall>(
  calls: T[],
  period: FilterPeriod,
  now: Date = new Date(),
): T[] {
  if (period === "all") return calls;
  const cutoff =
    period === "week"
      ? isoWeekStart(now)
      : (() => {
          const c = new Date(now);
          c.setMonth(now.getMonth() - 1);
          return c;
        })();
  return calls.filter((c) => {
    if (!c.call_date) return true;
    const d = new Date(c.call_date);
    if (isNaN(d.getTime())) return true;
    return d >= cutoff;
  });
}
