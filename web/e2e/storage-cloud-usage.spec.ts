import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page, type Route } from "@playwright/test";
import { login } from "./helpers";

/**
 * Phase 34 (metering): the Cloud Usage page and a provider's pricing profile. The storage API is answered here, so
 * nothing needs an S3 service and nothing is left behind: measured figures with their badges, provider costs with a
 * billed charge, the budget editor, a report with chosen dimensions, the pricing editor from a dated preset, and axe.
 */

const json = (route: Route, body: unknown, status = 200) => route.fulfill({ status, contentType: "application/json", body: JSON.stringify(body) });
const GB = 1024 ** 3;

const group = (dim: string, key: string | null, label: string | null, exact: number, estimated = 0) => ({
  keys: { [dim]: key },
  labels: { [dim]: label },
  exact_bytes: exact,
  estimated_bytes: estimated,
  requests: 1,
  presigns: estimated ? 1 : 0,
  measurement: estimated && exact ? "mixed" : estimated ? "estimated" : "exact",
});

const BUDGET_SETTINGS = {
  billing_cycle_day: 1,
  currency: "USD",
  monthly_allowance: 20,
  provider_allowances: {},
  warning_percents: [50, 75, 90, 100],
  emergency_suspend_percent: null,
  max_replication_storage_gb: null,
  max_background_requests: null,
  transfer_alerts: [],
  request_alerts: [],
  cache_hit_rate_floor: null,
  cache_hit_rate_days: 7,
  cache_hit_rate_min_lookups: 100,
};

const PROVIDER = {
  id: "prov-r2",
  name: "Cloudflare R2",
  kind: "s3",
  flavor: "r2",
  builtin: false,
  endpoint_url: null,
  region: "auto",
  addressing_style: "path",
  allow_private_network: false,
  has_ca_certificate: false,
  connect_timeout_s: 5,
  read_timeout_s: 30,
  max_attempts: 3,
  options: { account_id: "0123456789abcdef0123456789abcdef" },
  pricing: {},
  credential: null,
  credentials: [],
  locations: 1,
  last_test_at: null,
  last_test_ok: null,
  created_at: "2026-11-01T10:00:00Z",
};

const PRESET = {
  key: "r2_standard",
  label: "Cloudflare R2 (Standard storage)",
  flavors: ["r2"],
  as_of: "2025-06-01",
  url: "https://developers.cloudflare.com/r2/pricing/",
  notes: ["Downloads are free. The free tier counts per account each month."],
  notice: "Prices copied from the provider's published price list on the date shown. Providers change prices and add conditions Sonara doesn't model, so check your provider's current prices.",
  pricing: { currency: "USD", per_gb_month: 0.015, per_gb_egress: 0, per_1k_write: 0.0045, per_1k_list: 0.0045, per_1k_read: 0.00036, free_storage_gb: 10 },
};

function usageReport() {
  const day = { stored_bytes: 50 * GB, uploaded_bytes: 0, downloaded_bytes: 2 * GB, requests_class_a: 40, requests_class_b: 900, cache_hits: 30, cache_misses: 10, replication_bytes: 0, migration_bytes: 0, requests_list: 10, direct_estimated_bytes: GB, estimated_cost: 0.03 };
  return {
    currency: "USD",
    estimated: true,
    cache_hit_ratio: 0.75,
    days: 30,
    period: { kind: "month", start: "2026-11-02", end: "2026-12-01" },
    notice: "Estimated from Sonara's own counts.",
    locations: [
      {
        location: { id: "loc-r2", name: "Music on R2", tier: "hot", provider_id: "prov-r2" },
        currency: "USD",
        days: [{ day: "2026-11-30", ...day }, { day: "2026-12-01", ...day }],
        totals: { ...day, estimated_cost: 0.06 },
        breakdown: { storage: 0.05, read: 0.01 },
        month_to_date_estimate: 0.03,
        projected_month_estimate: 0.93,
        billing_period: { start: "2026-12-01", end: "2026-12-31" },
        pricing_source: "provider",
        thresholds: { daily_egress_gb_limit: 10 },
        background_restricted: false,
        restricted_reason: null,
        notes: [],
      },
    ],
    measurements: {
      exact: "Counted by Sonara as the bytes or requests passed through it.",
      estimated: "Calculated by Sonara, not measured: direct links, costs and savings.",
      reported: "Counted by the managed gateway and reported to Sonara.",
      billed: "Entered from the provider's bill.",
    },
    transfer: {
      totals: { exact_bytes: 6 * GB, estimated_bytes: 2 * GB, requests: 40, presigns: 6 },
      cloud: { exact_bytes: 4 * GB, estimated_bytes: 2 * GB },
      by_provider: [group("provider", "prov-r2", "Cloudflare R2", 4 * GB, 2 * GB), group("provider", "builtin", "This server", 2 * GB)],
      by_location: [group("location", "loc-r2", "Music on R2", 4 * GB, 2 * GB)],
      by_user: [group("user", "u-admin", "admin", 5 * GB, 2 * GB), group("user", null, null, GB)],
      by_device: [group("device", "d-1", "Living room", 3 * GB), group("device", null, null, 3 * GB, 2 * GB)],
      by_media_type: [group("media_type", "audio", "audio", 5 * GB, GB), group("media_type", "video", "video", GB, GB)],
      by_delivery: [group("delivery", "proxied", "proxied", 4 * GB), group("delivery", "direct", "direct", 0, 2 * GB), group("delivery", "local", "local", 2 * GB)],
      by_network: [group("network", "local", "local", 2 * GB), group("network", "remote", "remote", 4 * GB, 2 * GB)],
      by_traffic_class: [group("traffic_class", "interactive", "interactive", 5 * GB, 2 * GB), group("traffic_class", "offline", "offline", GB)],
      daily: [
        { day: "2026-11-30", exact_bytes: 3 * GB, estimated_bytes: GB },
        { day: "2026-12-01", exact_bytes: 3 * GB, estimated_bytes: GB },
      ],
    },
    cache: { hits: 60, misses: 20, hit_ratio: 0.75, served_bytes: GB, estimated_bytes_saved: GB },
    operations: { write: 60, list: 20, read: 1800, restore: 0, background: 12, signed_links: 6 },
    replication: { replication_bytes: 0, migration_bytes: 0 },
    providers: [
      {
        id: "prov-r2", name: "Cloudflare R2", kind: "s3", flavor: "r2", currency: "USD", pricing_source: "preset", preset: "r2_standard", preset_as_of: "2025-06-01", locations: ["loc-r2"],
        billing_period: { start: "2026-12-01", end: "2026-12-31" }, estimated_to_date: 0.03, projected: 0.93, estimated_in_range: 0.06, breakdown: { storage: 0.05, read: 0.01 },
        billed_current_period: null, billed: [], comparison: [],
      },
    ],
    budget: { settings: BUDGET_SETTINGS, notice: "An estimate, not a spending cap: your provider's bill can differ and arrive later.", suspended: false, states: [
      { scope: "installation", provider_id: null, name: null, period_start: "2026-12-01", period_end: "2026-12-31", estimated_cost: 0.03, allowance: 20, currency: "USD", percent: 0.15, suspended: false, suspended_at: null, background_paused: false, replication_paused: false, checked_at: "2026-12-01T10:00:00Z", measurement: "estimated" },
    ] },
    allowances: { available: false, items: [] },
    active_streams: { available: false, total: null, remote: null },
    abnormal: { available: false, items: [] },
    enforcement: [
      {
        location_id: "loc-r2", name: "Music on R2", provider: "Cloudflare R2", kind: "s3", mode: "direct", effective: "estimated",
        capabilities: {
          direct: { available: true, enforcement: "estimated", metering: "estimated", revocable: false, single_use: false, uses_server_bandwidth: false, active: true, note: "Direct links are estimated: Sonara signs a short-lived link and never sees the bytes. Anyone who has a link can use it again until it expires; it can't be revoked. CORS settings aren't access control." },
          proxied: { available: true, enforcement: "strict", metering: "exact", revocable: true, single_use: false, uses_server_bandwidth: true, active: false, note: "Every byte passes through Sonara." },
          gateway: null, mode: "direct", effective: "estimated",
        },
      },
    ],
  };
}

interface Call {
  method: string;
  path: string;
  query: string;
  body: unknown;
}

async function mockCloud(page: Page, calls: Call[]) {
  let provider = { ...PROVIDER };
  await page.route(/\/api\/v1\/(storage|settings\/storage_budget)(\/|\?|$)/, async (route) => {
    const request = route.request();
    const url = new URL(request.url());
    const path = url.pathname.replace(/^\/api\/v1/, "");
    const method = request.method();
    let body: unknown = null;
    try {
      body = request.postDataJSON();
    } catch {
      body = null;
    }
    calls.push({ method, path, query: url.search, body });
    if (path === "/storage/usage") return json(route, usageReport());
    if (path === "/storage/locations") return json(route, { items: [] });
    if (path === "/storage/providers") return json(route, { items: [provider] });
    if (path === `/storage/providers/${PROVIDER.id}` && method === "GET") return json(route, provider);
    if (path === `/storage/providers/${PROVIDER.id}` && method === "PATCH") {
      provider = { ...provider, ...(body as Record<string, unknown>) };
      return json(route, provider);
    }
    if (path === "/storage/flavors") return json(route, { items: [] });
    if (path === "/storage/pricing-presets") return json(route, { items: [PRESET], notice: PRESET.notice, formula: { variables: [{ key: "stored_gb", label: "GB-months stored" }, { key: "prices", label: "What the other prices of the profile come to" }], functions: [{ key: "max", label: "The largest of its values" }], max_length: 500 } });
    if (path === "/storage/billing-periods") return json(route, { items: [{ start: "2026-12-01", end: "2026-12-31" }, { start: "2026-11-01", end: "2026-11-30" }] });
    if (path === "/storage/billed-charges" && method === "POST") return json(route, { id: "c1", provider_id: PROVIDER.id, period_start: "2026-11-01", period_end: "2026-11-30", amount: 1.4, currency: "USD", note: null, created_at: null, measurement: "billed" }, 201);
    if (path === "/settings/storage_budget" && method === "GET") return json(route, BUDGET_SETTINGS);
    if (path === "/settings/storage_budget" && method === "PUT") return json(route, body);
    if (path === "/storage/budget/check") return json(route, usageReport().budget);
    if (path === "/storage/reports" && method === "POST") {
      return json(route, { id: "report-e2e-0123456789", url: "/api/v1/storage/reports/report-e2e-0123456789", csv_url: "/api/v1/storage/reports/report-e2e-0123456789?format=csv", transfers_csv_url: "/api/v1/storage/reports/report-e2e-0123456789?format=csv&table=transfers", created_at: new Date().toISOString(), period: { kind: "month", start: "2026-11-02", end: "2026-12-01" }, dimensions: (body as { dimensions: string[] }).dimensions }, 201);
    }
    if (path.startsWith("/storage/reports/")) return route.fulfill({ status: 200, contentType: "application/json", body: "{}" });
    return json(route, { error: { code: "not_found", message: `Not mocked: ${method} ${path}`, details: null, request_id: "e2e" } }, 404);
  });
}

test.describe("Cloud Usage (answered here)", () => {
  test.beforeEach(async ({ page }) => {
    await login(page);
  });
  test.afterEach(async ({ page }) => {
    await page.unrouteAll({ behavior: "ignoreErrors" });
  });

  test("measured figures, provider costs with a billed charge, the budget and a report", async ({ page }) => {
    const calls: Call[] = [];
    await mockCloud(page, calls);
    await page.goto("/settings/storage/usage");
    await expect(page.getByRole("heading", { name: "Cloud Usage" })).toBeVisible();
    await expect(page.getByTestId("storage-nav").getByRole("link", { name: "Cloud Usage" })).toHaveAttribute("aria-current", "page");
    const totals = page.getByTestId("usage-totals");
    await expect(totals.getByTestId("usage-total-exact")).toContainText("Exact");
    await expect(totals.getByTestId("usage-total-estimated")).toContainText("Estimated");
    await expect(page.getByTestId("usage-by-user").getByRole("rowheader", { name: "admin" })).toBeVisible();
    await expect(page.getByTestId("usage-by-media").getByRole("rowheader", { name: "Video" })).toBeVisible();
    await expect(page.getByTestId("usage-by-network").getByRole("rowheader", { name: "Local network" })).toBeVisible();
    await expect(page.getByTestId("enforcement-table")).toContainText("until it expires");
    // a billed charge for last period
    const costs = page.getByTestId("provider-costs");
    await expect(costs).toContainText("Published prices from 2025-06-01");
    await costs.getByLabel("Amount", { exact: true }).fill("1.40");
    await costs.getByTestId("billed-charge-add").click();
    await expect.poll(() => calls.find((c) => c.path === "/storage/billed-charges" && c.method === "POST")?.body).toEqual({ provider_id: "prov-r2", period_start: "2026-11-01", amount: "1.4", currency: "USD", note: null });
    // the budget editor saves, then evaluates
    await page.getByRole("button", { name: "Change the budget and alerts" }).click();
    const editor = page.getByTestId("budget-editor");
    await expect(editor).toContainText("not a spending cap");
    await editor.getByLabel("Suspend cloud playback at (optional)").fill("150");
    await editor.getByTestId("budget-save").click();
    await expect.poll(() => (calls.find((c) => c.path === "/settings/storage_budget" && c.method === "PUT")?.body as { emergency_suspend_percent?: number } | undefined)?.emergency_suspend_percent).toBe(150);
    await expect.poll(() => calls.some((c) => c.path === "/storage/budget/check")).toBe(true);
    // a report grouped by device as well
    const exporter = page.getByTestId("usage-export");
    await exporter.getByLabel("Device", { exact: true }).check();
    await exporter.getByTestId("usage-report").click();
    await expect.poll(() => (calls.find((c) => c.path === "/storage/reports" && c.method === "POST")?.body as { dimensions?: string[] } | undefined)?.dimensions).toEqual(["provider", "user", "delivery", "device"]);
    await expect(page.getByRole("link", { name: "Transfers CSV" })).toBeVisible();
    // another period asks the server for it
    await page.getByTestId("usage-period").getByRole("radio", { name: "Billing period", exact: true }).click();
    await expect.poll(() => calls.some((c) => c.path === "/storage/usage" && c.query.includes("period=billing"))).toBe(true);
  });

  test("a provider's prices start from a dated price list, labelled to check the provider's current prices", async ({ page }) => {
    const calls: Call[] = [];
    await mockCloud(page, calls);
    await page.goto(`/settings/storage/providers/${PROVIDER.id}`);
    const editor = page.getByTestId("pricing-editor");
    await expect(editor).toBeVisible();
    await editor.getByRole("combobox", { name: /published prices/ }).click();
    await page.getByRole("option", { name: "Cloudflare R2 (Standard storage) (2025-06-01)" }).click();
    await editor.getByTestId("pricing-apply-preset").click();
    await expect(editor.getByTestId("pricing-preset-notice")).toContainText("check your provider's current prices");
    await editor.getByLabel("Billing period starts on day (optional)").fill("15");
    await editor.getByTestId("pricing-save").click();
    await expect
      .poll(() => (calls.find((c) => c.method === "PATCH" && c.path === `/storage/providers/${PROVIDER.id}`)?.body as { pricing?: Record<string, unknown> } | undefined)?.pricing)
      .toMatchObject({ currency: "USD", source: "preset", preset: "r2_standard", preset_as_of: "2025-06-01", per_gb_month: 0.015, billing_cycle_day: 15 });
  });

  test("a provider's prices can have a fee, a formula and a first day", async ({ page }) => {
    const calls: Call[] = [];
    await mockCloud(page, calls);
    await page.goto(`/settings/storage/providers/${PROVIDER.id}`);
    const editor = page.getByTestId("pricing-editor");
    await editor.getByLabel("Currency").fill("EUR");
    await editor.getByRole("combobox", { name: "A gigabyte on the bill is" }).click();
    await page.getByRole("option", { name: "GB (1,000,000,000 bytes)" }).click();
    await editor.getByLabel("Storage per GB-month (optional)").fill("0.01");
    await editor.getByLabel("Fixed fee (optional)").fill("2");
    await expect(editor.getByTestId("pricing-from")).toHaveCount(0); // the first prices apply to every day
    await editor.getByTestId("pricing-save").click();
    await expect(editor.getByTestId("pricing-from")).toBeVisible();
    await editor.getByText("What a formula can use").click();
    await expect(editor.getByText("stored_gb", { exact: true })).toBeVisible();
    await editor.getByLabel("Formula").fill("max(6.99, prices)");
    await editor.getByRole("combobox", { name: "These prices apply" }).click();
    await page.getByRole("option", { name: "From another day" }).click();
    await editor.getByLabel("First day").fill("2026-03-01");
    await editor.getByTestId("pricing-save").click();
    await expect
      .poll(() => (calls.filter((c) => c.method === "PATCH" && c.path === `/storage/providers/${PROVIDER.id}`)[1]?.body as { pricing?: Record<string, unknown> } | undefined)?.pricing)
      .toEqual({ currency: "EUR", source: "manual", unit: "gb", per_gb_month: 0.01, fixed_monthly: 2, formula: "max(6.99, prices)", valid_from: "2026-03-01" });
  });

  for (const theme of ["dark", "light"] as const) {
    test(`Cloud Usage and the pricing editor have no serious or critical axe findings (${theme})`, async ({ page }) => {
      await page.emulateMedia({ colorScheme: theme });
      await mockCloud(page, []);
      const findings: string[] = [];
      const audit = async (label: string, url: string, ready: () => Promise<void>) => {
        await page.goto(url);
        await ready();
        await page.waitForTimeout(400);
        const result = await new AxeBuilder({ page }).withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"]).analyze();
        for (const v of result.violations.filter((x) => x.impact === "serious" || x.impact === "critical")) {
          findings.push(`${label}: ${v.id} (${v.impact}) ${v.help} → ${v.nodes.slice(0, 3).map((n) => n.target.join(" ")).join(" | ")}`);
        }
      };
      await audit("cloud usage", "/settings/storage/usage", () => expect(page.getByTestId("usage-totals")).toBeVisible());
      await audit("pricing", `/settings/storage/providers/${PROVIDER.id}`, () => expect(page.getByTestId("pricing-editor")).toBeVisible());
      expect(findings, findings.join("\n")).toEqual([]);
    });
  }
});
