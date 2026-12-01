import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page, type Route } from "@playwright/test";
import { login } from "./helpers";

/**
 * Phase 34 (spec §50.21.12): the background transfer manager's page (limits per kind, pauses, what may run now) and
 * a replication job that waits for its transfer window. The storage API is answered here (no remote storage on the
 * test stack).
 */

const json = (route: Route, body: unknown, status = 200) => route.fulfill({ status, contentType: "application/json", body: JSON.stringify(body) });
const LIMITS = { mbps: null, max_jobs: null, window_start: null, window_end: null, pause_during_remote_streams: false };
const JOB = "44444444-4444-4444-8444-444444444444";

interface Mock {
  settings: Record<string, unknown>;
  paused: boolean;
  calls: { method: string; path: string; body: unknown }[];
}

function status(mock: Mock) {
  const kinds = [
    ["replication", "Library replication", ["mbps", "max_jobs", "window", "pause_streams"]],
    ["migration", "Storage migration", ["mbps", "max_jobs", "window", "pause_streams"]],
    ["scanning", "Remote library scanning", ["mbps", "window", "pause_streams"]],
    ["metadata", "Metadata extraction", ["mbps"]],
    ["fingerprinting", "Fingerprinting and recognition", ["mbps", "window", "pause_streams"]],
    ["analysis", "Audio analysis and waveforms", ["mbps", "window", "pause_streams"]],
    ["backups", "Backups", ["mbps"]],
    ["cache_warming", "Cache warming (prefetching)", ["mbps", "window", "pause_streams"]],
  ] as const;
  return {
    enabled: Boolean(mock.settings.enabled),
    timezone: "UTC",
    total_mbps: null,
    kinds: kinds.map(([kind, label, options]) => ({
      kind,
      label,
      options,
      limits: LIMITS,
      blocked: mock.paused && kind === "replication" ? "Waiting: background transfers are paused (Monthly budget)." : null,
      in_window: true,
    })),
    pauses: mock.paused ? [{ kind: "replication", until: null, reason: "Monthly budget", at: "2026-12-01T10:00:00Z" }] : [],
    remote_streams: 1,
    waiting_jobs: mock.paused ? 1 : 0,
    next_billing_period: "2027-01-01T00:00:00+00:00",
  };
}

const replicationJob = {
  id: JOB,
  name: "Overnight copy",
  state: "paused",
  selection: { kind: "all", ids: [], filters: null, all_files: false, media: ["audio", "video"] },
  destination: { id: "11111111-1111-4111-8111-111111111111", name: "Cloud", tier: "warm" },
  verify: "checksum",
  schedule_at: null,
  trigger: "manual",
  rule: null,
  items_total: 12,
  items_done: 4,
  items_failed: 0,
  items_skipped: 0,
  bytes_total: 120_000_000,
  bytes_done: 40_000_000,
  estimate: {
    items: 12,
    bytes: 120_000_000,
    by_source: [{ location: { id: null, name: "Videos folder" }, items: 2, bytes: 20_000_000 }],
    destination: { free_bytes: null, quota_left: null, ok: true },
    already_there: 1,
    identical: 1,
    problems: [],
    sample: [],
    media: { audio: 10, video: 2, variant: 0 },
    more: false,
    cost: { currency: "USD", upload: 0, download: 0, requests: 0.0001, requests_class_a: 12, requests_class_b: 24, one_time: 0.0001, storage_per_month: 0.0017, estimated: true, notice: "Estimated from the prices entered for the locations and this job's size; the provider's bill can differ.", notes: [] },
    duration_s: 121,
    rate_mbps: 8,
  },
  error: "Waiting: Library replication runs between 22:00 and 06:00 (UTC).",
  created_by: null,
  started_at: "2026-12-01T09:00:00Z",
  finished_at: null,
  created_at: "2026-12-01T08:59:00Z",
  role: "replica",
};

async function mockBackground(page: Page, mock: Mock) {
  await page.route(/\/api\/v1\/(storage\/background|settings\/storage_background|storage\/replications)(\/|\?|$)/, async (route) => {
    const request = route.request();
    const url = new URL(request.url());
    const path = url.pathname.replace("/api/v1", "");
    const body = request.postData() ? JSON.parse(request.postData() as string) : null;
    mock.calls.push({ method: request.method(), path, body });
    if (path === "/settings/storage_background") {
      if (request.method() === "PUT") mock.settings = body;
      return json(route, mock.settings);
    }
    if (path === "/storage/background") return json(route, status(mock));
    if (path === "/storage/background/pause") {
      mock.paused = true;
      return json(route, status(mock));
    }
    if (path === "/storage/background/resume") {
      mock.paused = false;
      return json(route, { resumed: 1 });
    }
    if (path === `/storage/replications/${JOB}`) return json(route, replicationJob);
    if (path === `/storage/replications/${JOB}/items`) return json(route, { items: [], next_cursor: null });
    return route.continue();
  });
}

const newMock = (): Mock => ({ settings: { enabled: false, timezone: "UTC", total_mbps: null, kinds: {} }, paused: false, calls: [] });

test.describe("background transfers (answered here)", () => {
  test("limits are off by default; turning them on saves per-kind limits and a window", async ({ page }) => {
    const mock = newMock();
    await login(page);
    await mockBackground(page, mock);
    await page.goto("/settings/storage/transfers");
    await expect(page.getByRole("heading", { name: "Background transfers" })).toBeVisible();
    await expect(page.getByTestId("transfers-status")).toContainText("The background transfer manager is off");
    await page.getByRole("switch", { name: "Limit background transfers" }).click();
    const replication = page.getByTestId("transfer-kind-replication");
    await replication.getByLabel(/Bandwidth/).fill("10");
    await replication.getByLabel(/Jobs at once/).fill("2");
    await replication.getByLabel(/Runs from/).fill("22:00");
    await replication.getByLabel(/^Until/).fill("06:00");
    await page.getByRole("button", { name: "Save changes" }).click();
    await expect.poll(() => mock.calls.some((c) => c.method === "PUT" && c.path === "/settings/storage_background")).toBe(true);
    expect(mock.settings).toMatchObject({ enabled: true, kinds: { replication: { mbps: 10, max_jobs: 2, window_start: "22:00", window_end: "06:00" } } });
  });

  test("pausing and resuming replication", async ({ page }) => {
    const mock = newMock();
    await login(page);
    await mockBackground(page, mock);
    await page.goto("/settings/storage/transfers");
    await page.getByText("Pause background transfers").click();
    await page.getByLabel("Library replication").check();
    await page.getByLabel("Reason").fill("Monthly budget");
    await page.getByRole("button", { name: "Pause", exact: true }).click();
    await expect(page.getByRole("list", { name: "Pauses" })).toContainText("Monthly budget");
    const pause = mock.calls.find((c) => c.path === "/storage/background/pause");
    expect(pause?.body).toMatchObject({ kinds: ["replication"], reason: "Monthly budget", until_next_billing_period: false });
    await page.getByRole("button", { name: "Resume" }).click();
    await expect.poll(() => mock.calls.some((c) => c.path === "/storage/background/resume")).toBe(true);
  });

  test("a job waiting for its window says so, with the estimate's time and cost", async ({ page }) => {
    await login(page);
    await mockBackground(page, newMock());
    await page.goto(`/settings/storage/replications/${JOB}`);
    await expect(page.getByTestId("job-waiting")).toContainText("runs between 22:00 and 06:00");
    await page.getByText("Estimate", { exact: true }).click();
    await expect(page.getByTestId("estimate-cost")).toContainText("About 3 min at 8 Mbps.");
    await expect(page.getByTestId("estimate-cost")).toContainText("provider's bill can differ");
    await expect(page.getByTestId("estimate-media")).toContainText("2 music videos");
  });

  for (const theme of ["dark", "light"] as const) {
    test(`the background transfers page has no serious or critical axe findings (${theme})`, async ({ page }) => {
      await page.emulateMedia({ colorScheme: theme });
      await login(page);
      await mockBackground(page, { ...newMock(), paused: true });
      await page.goto("/settings/storage/transfers");
      await expect(page.getByTestId("transfers-settings")).toBeVisible();
      await page.waitForTimeout(400);
      const result = await new AxeBuilder({ page }).withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"]).analyze();
      const serious = result.violations.filter((v) => v.impact === "serious" || v.impact === "critical");
      expect(serious.map((v) => `${v.id}: ${v.help}`), serious.map((v) => v.id).join("\n")).toEqual([]);
    });
  }
});
