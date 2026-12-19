/** "Data quality": what the checks found, counting again with how far it is, and what is known month by month. */
import { createRequire } from "node:module";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "@/lib/api/errors";
import type { InsightsJob } from "@/lib/insights/types";
import { checksText, foundHref, foundParts, knownByMonth, telling } from "@/lib/insights/w3/data";
import type { KnownField, NumbersCheck, YourData } from "@/lib/insights/w3/types";
import { MethodologyProvider } from "../methodology";
import { DataQuality } from "./data-quality-page";

const axe = createRequire(createRequire(import.meta.url).resolve("@axe-core/playwright"))("axe-core") as { run: (node: Element, options: object) => Promise<{ violations: { id: string; nodes: { html: string }[] }[] }> };

let search = "";
const { w3, insights, router, toast } = vi.hoisted(() => ({
  w3: { data: vi.fn(), checkNumbers: vi.fn(), recalculate: vi.fn() },
  insights: { job: vi.fn() },
  router: { push: vi.fn(), replace: vi.fn() },
  toast: { success: vi.fn(), error: vi.fn() },
}));
vi.mock("next/navigation", () => ({ useRouter: () => router, usePathname: () => "/insights/settings/data", useSearchParams: () => new URLSearchParams(search) }));
vi.mock("sonner", () => ({ toast }));
vi.mock("@/lib/auth/use-demo", () => ({ useGuestDemo: () => null }));
vi.mock("@/lib/insights/w3/api", async (original) => ({ ...(await original<typeof import("@/lib/insights/w3/api")>()), w3Api: w3 }));
vi.mock("@/lib/insights/api", async (original) => {
  const actual = await original<typeof import("@/lib/insights/api")>();
  return { ...actual, insightsApi: { ...actual.insightsApi, ...insights } };
});

const check = (over: Partial<NumbersCheck> = {}): NumbersCheck => ({
  key: "sums",
  label: "Sums per month",
  means: "Some months are counted again each time.",
  state: "good",
  text: "4 months were counted again and agree with the plays.",
  looked_at: 4,
  found: 0,
  repaired: 0,
  details: {},
  drill: null,
  checked_at: "2026-12-16T03:10:00Z",
  found_at: null,
  ...over,
});
const longDays = check({
  key: "long_days",
  label: "Days with more than 24 hours",
  means: "Several devices at once, or the same plays from two sources.",
  state: "found",
  text: "8 days have more than 24 hours of listening.",
  found: 8,
  details: { days: ["2026-11-20", "2026-11-19", "2026-11-18", "2026-11-17", "2026-11-16", "2026-11-15", "2026-11-14", "2026-11-13"] },
  drill: { any: [{ field: "day", op: "eq", value: "2026-11-20" }] },
  found_at: "2026-12-02T03:10:00Z",
});
const field = (over: Partial<KnownField> = {}): KnownField => ({
  key: "time",
  label: "Time of day",
  known: 30,
  total: 30,
  since: "2026-10-01",
  months: [
    { month: "2026-10-01", known: 10, total: 10 },
    { month: "2026-11-01", known: 20, total: 20 },
  ],
  ...over,
});
const device = field({ key: "device", label: "Device or app", known: 12, since: "2026-11-01", months: [{ month: "2026-10-01", known: 0, total: 10 }, { month: "2026-11-01", known: 12, total: 20 }] });
const job = (over: Partial<InsightsJob> = {}): InsightsJob => ({
  id: "j1",
  kind: "validate",
  label: "Checking the numbers",
  status: "running",
  origin: "user",
  step: null,
  waiting_for: null,
  percent: 38,
  result: {},
  has_result: false,
  error: null,
  cancel_requested: false,
  next_attempt_at: null,
  created_at: "2026-12-18T10:00:00Z",
  started_at: "2026-12-18T10:00:00Z",
  finished_at: null,
  ...over,
});
const data = (over: Partial<YourData> = {}): YourData => ({
  checks: [check(), longDays],
  checked_at: "2026-12-16T03:10:00Z",
  job: null,
  timezone: "Europe/Berlin",
  calculation_version: 1,
  coverage: { total: 30, fields: [field(), device] },
  kept: { summarized_before: null, details_before: null },
  ...over,
});

const show = () =>
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <MethodologyProvider>
        <h1>Insights</h1>
        <DataQuality />
      </MethodologyProvider>
    </QueryClientProvider>,
  );

beforeEach(() => {
  Element.prototype.hasPointerCapture ??= () => false;
  Element.prototype.scrollIntoView ??= () => {};
  search = "";
  for (const fn of [...Object.values(w3), ...Object.values(insights), ...Object.values(router), ...Object.values(toast)]) fn.mockReset();
  w3.data.mockResolvedValue(data());
  insights.job.mockResolvedValue(job());
});

describe("data quality", () => {
  it("says whether the numbers are right, what was found first, with nothing axe objects to", async () => {
    const { container } = show();
    expect(await screen.findByTestId("data-verdict")).toHaveTextContent("1 of 2 checks found something to look at.");
    const rows = within(screen.getByRole("list", { name: "What was checked" })).getAllByRole("heading", { level: 4 });
    expect(rows.map((r) => r.textContent)).toEqual(["Days with more than 24 hours", "Sums per month"]);
    const found = screen.getByTestId("numbers-long_days");
    expect(found).toHaveTextContent("Nov 20, 2026");
    expect(found).toHaveTextContent("and 2 more");
    expect(found).not.toHaveTextContent("Nov 14, 2026");
    const result = await axe.run(container, { runOnly: ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa", "best-practice"], rules: { "color-contrast": { enabled: false }, "target-size": { enabled: false }, region: { enabled: false }, "landmark-one-main": { enabled: false } } });
    expect(result.violations.map((v) => `${v.id}: ${v.nodes[0].html.slice(0, 200)}`)).toEqual([]);
  });

  it("checks now, says how far that is, and offers nothing else meanwhile", async () => {
    w3.checkNumbers.mockResolvedValue({ job: job() });
    show();
    const button = await screen.findByTestId("data-check");
    w3.data.mockResolvedValue(data({ job: job() }));
    await userEvent.click(button);
    await waitFor(() => expect(screen.getByRole("status")).toHaveTextContent("Checking the numbers: 38%"));
    await waitFor(() => expect(button).toBeDisabled());
    expect(screen.getByTestId("data-recalculate")).toBeDisabled();
  });

  it("asks before it counts everything again, and says what came of it", async () => {
    const done = job({ id: "j2", kind: "recount", label: "Counting plays again", status: "completed", percent: null, result: { events: 1204, changed: 12 } });
    w3.recalculate.mockResolvedValue({ job: { ...done, status: "queued", result: {} } });
    insights.job.mockResolvedValue(done);
    const user = userEvent.setup();
    show();
    await user.click(await screen.findByTestId("data-recalculate"));
    expect(w3.recalculate).not.toHaveBeenCalled();
    const dialog = await screen.findByRole("alertdialog");
    expect(dialog).toHaveTextContent("Your history stays as it is");
    await user.click(within(dialog).getByRole("button", { name: "Recalculate" }));
    await waitFor(() => expect(screen.queryByRole("alertdialog")).toBeNull());
    expect(w3.recalculate).toHaveBeenCalledOnce();
    await waitFor(() => expect(screen.getByRole("status")).toHaveTextContent("1,204 plays were looked at again, and 12 plays count differently now."));
    expect(screen.getByTestId("data-verdict")).toHaveFocus();
  });

  it("gives the focus back when nothing is counted, and says when starting failed", async () => {
    const user = userEvent.setup();
    w3.recalculate.mockRejectedValue(new ApiError({ status: 429, code: "rate_limited", message: "Too many requests.", details: {} }));
    show();
    const button = await screen.findByTestId("data-recalculate");
    await user.click(button);
    await user.click(within(await screen.findByRole("alertdialog")).getByRole("button", { name: "Recalculate" }));
    await waitFor(() => expect(toast.error).toHaveBeenCalled());
    await user.click(within(screen.getByRole("alertdialog")).getByRole("button", { name: "Cancel" }));
    await waitFor(() => expect(button).toHaveFocus());
  });

  it("shows the months of what isn't known of every play, and keeps the choice in the address", async () => {
    show();
    expect(await screen.findByRole("heading", { name: "Known by month: device or app" })).toBeInTheDocument();
    await userEvent.click(screen.getAllByRole("button", { name: /Time of day/ })[0]);
    expect(router.replace).toHaveBeenCalledWith("/insights/settings/data?field=time", { scroll: false });
  });

  it("says so when nothing was played, and since when single plays are kept", async () => {
    w3.data.mockResolvedValue(data({ checks: [check({ state: "unchecked", text: null, checked_at: null })], checked_at: null, coverage: { total: 0, fields: [] }, kept: { summarized_before: "2024-01-01", details_before: null } }));
    show();
    expect(await screen.findByText("Your numbers haven’t been checked yet.")).toBeInTheDocument();
    expect(screen.getByText(/You haven’t played anything yet/)).toBeInTheDocument();
    expect(screen.getByTestId("fact-plays")).toHaveTextContent("Since Jan 1, 2024");
    expect(screen.getByTestId("fact-details")).toHaveTextContent("All kept");
  });

  it("offers to turn Insights on while it is off", async () => {
    w3.data.mockRejectedValue(new ApiError({ status: 409, code: "insights_disabled", message: "Off.", details: { reason: "person" } }));
    show();
    expect(await screen.findByTestId("insights-turn-on")).toBeInTheDocument();
  });
});

describe("in words", () => {
  it("answers in a sentence", () => {
    const of = (...states: NumbersCheck["state"][]) => checksText(states.map((state) => check({ state })));
    expect(of("good", "good")).toBe("All 2 checks are fine.");
    expect(of("good", "unchecked")).toBe("Nothing wrong was found so far. 1 hasn’t run yet.");
    expect(of("repaired", "good")).toBe("1 of 2 checks found something wrong and put it right.");
    expect(of("found", "repaired", "unchecked")).toBe("1 of 3 checks found something to look at. 1 found something wrong and put it right. 1 hasn’t run yet.");
  });

  it("names what was found", () => {
    expect(foundParts(check({ details: { months: ["2026-10"], hours: [{ day: "2026-03-02", hour: 14, plays: 75 }], why: { "in the future": 1 } } }))).toEqual(["October 2026", "Mar 2, 2026, 2 PM: 75 plays", "1 play in the future"]);
    expect(foundParts(check({ details: { median_ms: 360_000, most_ms: 7_200_000 } }))[0]).toMatch(/^Off by 6 min .* 2 h at most$/);
    expect(foundParts(check())).toEqual([]);
  });

  it("leads to the plays over all years", () => {
    const url = new URL(foundHref(longDays)!, "http://x");
    expect(url.pathname).toBe("/insights/history");
    expect(url.searchParams.get("period")).toBe("lifetime");
    expect(JSON.parse(url.searchParams.get("filter")!)).toEqual(longDays.drill);
    expect(foundHref(check())).toBeNull();
  });

  it("makes no share of a month without plays", () => {
    const points = knownByMonth(field({ months: [{ month: "2026-10-01", known: 0, total: 0 }, { month: "2026-11-01", known: 5, total: 20 }] })).series[0].points;
    expect(points.map((p) => p.value)).toEqual([null, 25]);
    expect(telling([field(), device])?.key).toBe("device");
    expect(telling([field()])?.key).toBe("time");
    expect(telling([])).toBeUndefined();
  });
});
