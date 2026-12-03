/**
 * NUM-782 unit eval for filterByPeriod.
 *
 * Pure-function test, no `page` use — Playwright runs the body in Node,
 * so it executes anywhere the e2e suite does (CI included) without
 * requiring a unit-test runner. The bug we're locking in:
 *   - Calls with `call_date = null | "" | <unparseable>` MUST NOT be
 *     dropped from a date-bounded view ("This week", "This month").
 *     Pre-fix they vanished and only appeared under "All".
 *   - "This week" cutoff is the ISO-week start (Monday 00:00 local),
 *     matching the KPI card on the same page.
 */

import { test, expect } from "@playwright/test";
import {
  filterByPeriod,
  isoWeekStart,
  type DatedCall,
} from "../app/lib/callFilters";

type Row = DatedCall & { id: string };

const NOW = new Date("2026-06-10T12:00:00Z"); // Wednesday

test.describe("filterByPeriod (NUM-782)", () => {
  test("does not drop a call with NULL call_date from 'week'", () => {
    const rows: Row[] = [{ id: "uploaded-null", call_date: null }];
    expect(filterByPeriod(rows, "week", NOW).map((r) => r.id)).toEqual([
      "uploaded-null",
    ]);
  });

  test("does not drop a call with empty-string call_date from 'week'", () => {
    const rows: Row[] = [{ id: "uploaded-empty", call_date: "" }];
    expect(filterByPeriod(rows, "week", NOW).map((r) => r.id)).toEqual([
      "uploaded-empty",
    ]);
  });

  test("does not drop a call with unparseable call_date from 'week'", () => {
    const rows: Row[] = [{ id: "uploaded-junk", call_date: "not-a-date" }];
    expect(filterByPeriod(rows, "week", NOW).map((r) => r.id)).toEqual([
      "uploaded-junk",
    ]);
  });

  test("'week' uses the ISO-week start (Monday 00:00), not a rolling 7-day window", () => {
    const weekStart = isoWeekStart(NOW); // Mon 2026-06-08 00:00 local
    const justBeforeWeekStart = new Date(weekStart.getTime() - 60_000); // Sun 23:59
    const insideWeek = new Date(weekStart.getTime() + 60_000); // Mon 00:01

    const rows: Row[] = [
      { id: "before-week", call_date: justBeforeWeekStart.toISOString() },
      { id: "inside-week", call_date: insideWeek.toISOString() },
    ];

    expect(filterByPeriod(rows, "week", NOW).map((r) => r.id)).toEqual([
      "inside-week",
    ]);
  });

  test("'month' still drops rows clearly outside the window but keeps NULL-date rows", () => {
    const twoMonthsAgo = new Date(NOW);
    twoMonthsAgo.setMonth(NOW.getMonth() - 2);

    const rows: Row[] = [
      { id: "old", call_date: twoMonthsAgo.toISOString() },
      { id: "uploaded-null", call_date: null },
    ];

    expect(filterByPeriod(rows, "month", NOW).map((r) => r.id)).toEqual([
      "uploaded-null",
    ]);
  });

  test("'all' returns every row regardless of call_date", () => {
    const rows: Row[] = [
      { id: "a", call_date: null },
      { id: "b", call_date: "2020-01-01T00:00:00Z" },
      { id: "c", call_date: NOW.toISOString() },
    ];
    expect(filterByPeriod(rows, "all", NOW).map((r) => r.id)).toEqual([
      "a",
      "b",
      "c",
    ]);
  });
});
