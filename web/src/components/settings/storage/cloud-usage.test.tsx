import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import { DEFAULT_BUDGET } from "@/lib/storage/metering";
import type { BudgetOverview, TransferGroup, UsageReport } from "@/lib/storage/types";
import { UsagePage } from "./usage-page";

const api = vi.hoisted(() => ({
  locations: vi.fn(),
  providers: vi.fn(),
  usage: vi.fn(),
  createReport: vi.fn(),
  billingPeriods: vi.fn(),
  addBilledCharge: vi.fn(),
  deleteBilledCharge: vi.fn(),
  budgetSettings: vi.fn(),
  saveBudgetSettings: vi.fn(),
  checkBudget: vi.fn(),
}));
const toasts = vi.hoisted(() => ({ success: vi.fn(), error: vi.fn() }));

// Its own tests are in components/insights
vi.mock("@/components/insights/insights-link", () => ({ InsightsLink: () => null }));
vi.mock("sonner", () => ({ toast: toasts }));
vi.mock("next/navigation", () => ({ useRouter: () => ({ push: vi.fn() }), usePathname: () => "/settings/storage/usage" }));
vi.mock("@/lib/storage/api", async (importOriginal) => ({ ...(await importOriginal<typeof import("@/lib/storage/api")>()), storageApi: api }));

beforeAll(() => {
  Element.prototype.hasPointerCapture ??= () => false;
  Element.prototype.releasePointerCapture ??= () => undefined;
  Element.prototype.scrollIntoView ??= () => undefined;
});

const GB = 1024 ** 3;

function group(dim: string, key: string | null, label: string | null, exact: number, estimated = 0): TransferGroup {
  return { keys: { [dim]: key }, labels: { [dim]: label }, exact_bytes: exact, estimated_bytes: estimated, requests: 1, presigns: estimated ? 1 : 0, measurement: estimated && exact ? "mixed" : estimated ? "estimated" : "exact" };
}

const BUDGET: BudgetOverview = {
  settings: { ...DEFAULT_BUDGET, currency: "USD", monthly_allowance: 10, emergency_suspend_percent: 100 },
  notice: "An estimate, not a spending cap: your provider's bill can differ and arrive later.",
  suspended: true,
  states: [
    { scope: "installation", provider_id: null, name: null, period_start: "2026-12-01", period_end: "2026-12-31", estimated_cost: 12, allowance: 10, currency: "USD", percent: 120, suspended: true, suspended_at: "2026-12-01T10:00:00Z", background_paused: false, replication_paused: false, checked_at: "2026-12-01T10:00:00Z", measurement: "estimated" },
  ],
};

function report(over: Partial<UsageReport> = {}): UsageReport {
  const day = { stored_bytes: GB, uploaded_bytes: 0, downloaded_bytes: GB, requests_class_a: 10, requests_class_b: 500, cache_hits: 9, cache_misses: 1, replication_bytes: 0, migration_bytes: 0, requests_list: 4, estimated_cost: 0.05 };
  return {
    currency: "USD",
    estimated: true,
    cache_hit_ratio: 0.9,
    days: 30,
    period: { kind: "month", start: "2026-11-02", end: "2026-12-01" },
    locations: [
      {
        location: { id: "loc1", name: "Music on R2", tier: "hot", provider_id: "prov1" },
        currency: "USD",
        days: [{ day: "2026-12-01", ...day }],
        totals: { ...day },
        month_to_date_estimate: 1.5,
        projected_month_estimate: 45,
        pricing_source: "provider",
        thresholds: { daily_egress_gb_limit: 5 },
        background_restricted: false,
        restricted_reason: null,
      },
    ],
    measurements: { exact: "Counted by Sonara.", estimated: "Calculated by Sonara.", reported: "Counted by the gateway.", billed: "Entered from the bill." },
    transfer: {
      totals: { exact_bytes: 3 * GB, estimated_bytes: 2 * GB, requests: 10, presigns: 4 },
      cloud: { exact_bytes: 2 * GB, estimated_bytes: 2 * GB },
      by_provider: [group("provider", "prov1", "Cloudflare R2", 2 * GB, 2 * GB)],
      by_location: [],
      by_user: [group("user", "u1", "zoey", 2 * GB, 2 * GB), group("user", null, null, GB)],
      by_device: [group("device", null, null, 3 * GB)],
      by_media_type: [group("media_type", "audio", "audio", 3 * GB), group("media_type", "video", "video", 0, 2 * GB)],
      by_delivery: [group("delivery", "proxied", "proxied", 2 * GB), group("delivery", "direct", "direct", 0, 2 * GB), group("delivery", "cached", "cached", GB)],
      by_network: [group("network", null, null, 3 * GB)],
      by_traffic_class: [group("traffic_class", "interactive", "interactive", 3 * GB)],
      daily: [{ day: "2026-12-01", exact_bytes: 3 * GB, estimated_bytes: 2 * GB }],
    },
    cache: { hits: 9, misses: 1, hit_ratio: 0.9, served_bytes: GB, estimated_bytes_saved: GB },
    operations: { write: 6, list: 4, read: 500, restore: 0, background: 3, signed_links: 4 },
    replication: { replication_bytes: 0, migration_bytes: 0 },
    providers: [
      {
        id: "prov1", name: "Cloudflare R2", kind: "s3", flavor: "r2", currency: "USD", pricing_source: "preset", preset: "r2_standard", preset_as_of: "2025-06-01", locations: ["loc1"],
        billing_period: { start: "2026-12-01", end: "2026-12-31" }, estimated_to_date: 1.5, projected: 45, estimated_in_range: 3, breakdown: { storage: 1, egress: 2 },
        billed_current_period: null,
        billed: [{ id: "c1", provider_id: "prov1", period_start: "2026-11-01", period_end: "2026-11-30", amount: 2.75, currency: "USD", note: "November", created_at: null, measurement: "billed" }],
        comparison: [{ period_start: "2026-11-01", period_end: "2026-11-30", estimated: 2.5, billed: 2.75, currency: "USD" }],
      },
    ],
    budget: BUDGET,
    allowances: { available: false, items: [] },
    active_streams: { available: false, total: null, remote: null },
    abnormal: { available: false, items: [] },
    enforcement: [
      {
        location_id: "loc1", name: "Music on R2", provider: "Cloudflare R2", kind: "s3", mode: "direct", effective: "estimated",
        capabilities: {
          direct: { available: true, enforcement: "estimated", metering: "estimated", revocable: false, single_use: false, uses_server_bandwidth: false, active: true, note: "Direct links are estimated. Anyone who has a link can use it again until it expires. CORS settings aren't access control." },
          proxied: { available: true, enforcement: "strict", metering: "exact", revocable: true, single_use: false, uses_server_bandwidth: true, active: false, note: "Every byte passes through Sonara." },
          gateway: null, mode: "direct", effective: "estimated",
        },
      },
    ],
    ...over,
  };
}

function wrap(children: ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={client}>{children}</QueryClientProvider>);
}

beforeEach(() => {
  for (const fn of Object.values(api)) fn.mockReset();
  api.locations.mockResolvedValue({ items: [] });
  api.providers.mockResolvedValue({ items: [{ id: "prov1", name: "Cloudflare R2", kind: "s3", pricing: { currency: "USD" } }] });
  api.billingPeriods.mockResolvedValue({ items: [{ start: "2026-12-01", end: "2026-12-31" }, { start: "2026-11-01", end: "2026-11-30" }] });
  api.budgetSettings.mockResolvedValue(BUDGET.settings);
});

describe("Cloud Usage", () => {
  it("shows every figure with how it was measured", async () => {
    api.usage.mockResolvedValue(report());
    wrap(<UsagePage />);
    expect(await screen.findByRole("heading", { name: "Cloud Usage" })).toBeInTheDocument();
    const totals = await screen.findByTestId("usage-totals");
    expect(within(totals).getByTestId("usage-total-exact")).toHaveTextContent(/3(\.0)? GB.*Exact/);
    expect(within(totals).getByTestId("usage-total-estimated")).toHaveTextContent(/2(\.0)? GB.*Estimated/);
    expect(within(totals).getByTestId("usage-saved")).toHaveTextContent("Estimated");
    const users = screen.getByTestId("usage-by-user");
    expect(within(users).getByRole("rowheader", { name: "zoey" })).toBeInTheDocument();
    expect(within(users).getByRole("rowheader", { name: "No user (shared links, background, deleted accounts)" })).toBeInTheDocument();
    expect(within(users).getAllByText("Exact and estimated")[0]).toBeInTheDocument();
    const mediaTable = screen.getByTestId("usage-by-media");
    expect(within(mediaTable).getByRole("rowheader", { name: "Video" })).toBeInTheDocument();
    expect(within(screen.getByTestId("usage-by-delivery")).getByRole("rowheader", { name: "Direct links" })).toBeInTheDocument();
    // provider costs: estimated this period, billed, and estimated against billed
    const costs = screen.getByTestId("provider-costs");
    expect(costs).toHaveTextContent("Published prices from 2025-06-01");
    expect(within(costs).getByTestId("estimated-vs-billed")).toHaveTextContent("$2.50");
    expect(within(costs).getByTestId("estimated-vs-billed")).toHaveTextContent("$2.75");
    expect(within(costs).getAllByText("Billed").length).toBeGreaterThan(0);
    // budget: suspended, with the wording
    expect(screen.getByTestId("budget-suspended")).toHaveTextContent("Files stay in the library");
    expect(screen.getByTestId("budget-summary")).toHaveTextContent("not a spending cap");
    // enforcement per location, and nothing shown for what this server doesn't have
    expect(within(screen.getByTestId("enforcement-table")).getByText("Estimated")).toBeInTheDocument();
    expect(screen.getByTestId("enforcement-table")).toHaveTextContent("until it expires");
    expect(screen.queryByTestId("enforcement-sections")).not.toBeInTheDocument();
    expect(api.usage).toHaveBeenCalledWith({ period: "month", location_id: undefined, start: undefined, end: undefined });
  });

  it("asks for both days of a custom period before loading it", async () => {
    const user = userEvent.setup();
    api.usage.mockResolvedValue(report());
    wrap(<UsagePage />);
    await screen.findByTestId("usage-totals");
    await user.click(screen.getByRole("radio", { name: "Custom" }));
    expect(await screen.findByText("Choose a first and last day to see that period.")).toBeInTheDocument();
    api.usage.mockClear();
    await user.type(screen.getByTestId("usage-start"), "2026-11-01");
    await user.type(screen.getByTestId("usage-end"), "2026-11-07");
    await waitFor(() => expect(api.usage).toHaveBeenCalledWith({ period: "custom", location_id: undefined, start: "2026-11-01", end: "2026-11-07" }));
  });

  it("adds a billed charge and exports a report with the chosen dimensions", async () => {
    const user = userEvent.setup();
    api.usage.mockResolvedValue(report());
    api.addBilledCharge.mockResolvedValue({});
    api.createReport.mockResolvedValue({ id: "r1", url: "/api/v1/storage/reports/r1", csv_url: "/x.csv", transfers_csv_url: "/t.csv", created_at: "2026-12-01T10:00:00Z" });
    wrap(<UsagePage />);
    const charges = await screen.findByTestId("billed-charges");
    await user.type(within(charges).getByLabelText("Amount"), "3.10");
    await user.click(within(charges).getByTestId("billed-charge-add"));
    await waitFor(() => expect(api.addBilledCharge).toHaveBeenCalledWith({ provider_id: "prov1", period_start: "2026-11-01", amount: "3.1", currency: "USD", note: null }));
    const exporter = screen.getByTestId("usage-export");
    await user.click(within(exporter).getByLabelText("Device"));
    await user.click(within(exporter).getByLabelText("Delivery"));
    await user.click(within(exporter).getByTestId("usage-report"));
    await waitFor(() => expect(api.createReport).toHaveBeenCalledWith({ period: "month", start: undefined, end: undefined, dimensions: ["provider", "user", "device"] }));
    expect(await screen.findByRole("link", { name: "Transfers CSV" })).toHaveAttribute("href", "/t.csv");
  });

  it("saves the budget and alerts, then evaluates them", async () => {
    const user = userEvent.setup();
    api.usage.mockResolvedValue(report());
    api.saveBudgetSettings.mockImplementation(async (body) => body);
    api.checkBudget.mockResolvedValue(BUDGET);
    wrap(<UsagePage />);
    await user.click(await screen.findByRole("button", { name: "Change the budget and alerts" }));
    const editor = await screen.findByTestId("budget-editor");
    expect(editor).toHaveTextContent("not a spending cap");
    const percents = within(editor).getByLabelText("Warn at these percentages");
    await user.clear(percents);
    await user.type(percents, "80, 50, nope");
    await user.click(within(editor).getByTestId("budget-save"));
    expect(await within(editor).findByText(/List whole percentages/)).toBeInTheDocument();
    expect(api.saveBudgetSettings).not.toHaveBeenCalled();
    await user.clear(percents);
    await user.type(percents, "80, 50");
    await user.click(within(editor).getByTestId("transfer-alert-add"));
    await user.click(within(editor).getByTestId("budget-save"));
    await waitFor(() => expect(api.saveBudgetSettings).toHaveBeenCalled());
    const saved = api.saveBudgetSettings.mock.calls[0][0];
    expect(saved.warning_percents).toEqual([50, 80]);
    expect(saved.transfer_alerts).toEqual([{ scope: "installation", scope_id: null, period: "month", limit_gb: 100, count_estimated: false }]);
    await waitFor(() => expect(api.checkBudget).toHaveBeenCalled());
  });
});
