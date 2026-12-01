import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page, type Route } from "@playwright/test";
import { login } from "./helpers";

/**
 * Phase 31 (Sonara Storage): the storage settings pages. The storage API is answered here, so these tests don't need
 * an S3 service and leave nothing behind on the server: the wizard with a passing and a failing connection test,
 * credential rotation, pinning cache entries, the estimated costs page, and axe on every page.
 */

const json = (route: Route, body: unknown, status = 200) => route.fulfill({ status, contentType: "application/json", body: JSON.stringify(body) });

const NOW = new Date().toISOString();
const ACCOUNT = "0123456789abcdef0123456789abcdef";
const SECRET = "e2e-secret-access-key-never-shown";

const field = (key: string, label: string, over: Record<string, unknown> = {}) => ({ key, label, type: "string", required: false, placeholder: null, help: null, options: null, ...over });
const flavor = (kind: string, name: string, label: string, over: Record<string, unknown> = {}) => ({
  kind,
  flavor: name,
  label,
  description: `${label} storage.`,
  fields: [],
  defaults: { endpoint_url: null, region: null, addressing_style: null },
  capabilities: ["list", "head", "read", "range_read", "write", "delete"],
  storage_classes: [],
  notes: [],
  module: null,
  ...over,
});

const FLAVORS = [
  flavor("local", "disk", "This server"),
  flavor("s3", "aws", "Amazon S3", { fields: [field("region", "Region", { required: true }), field("endpoint_url", "Endpoint")] }),
  flavor("s3", "r2", "Cloudflare R2", { fields: [field("account_id", "Account ID", { required: true }), field("endpoint_url", "Endpoint")], defaults: { endpoint_url: null, region: "auto", addressing_style: "path" } }),
  flavor("s3", "b2", "Backblaze B2", { fields: [field("endpoint_url", "Endpoint", { required: true }), field("region", "Region")] }),
];

const credential = (id: string, state: string, over: Record<string, unknown> = {}) => ({
  id,
  label: "",
  kind: "static",
  state,
  key_hint: "…7QX2",
  reference: {},
  created_at: "2026-11-01T10:00:00Z",
  activated_at: state === "active" ? "2026-11-01T10:00:00Z" : null,
  last_used_at: null,
  ...over,
});

const providerOf = (over: Record<string, unknown>) => ({
  id: "prov-b2",
  name: "Backblaze",
  kind: "s3",
  flavor: "b2",
  builtin: false,
  endpoint_url: "https://s3.eu-central-003.backblazeb2.com",
  region: "eu-central-003",
  addressing_style: "auto",
  allow_private_network: false,
  has_ca_certificate: false,
  connect_timeout_s: 5,
  read_timeout_s: 30,
  max_attempts: 3,
  options: {},
  credential: null as unknown,
  credentials: [] as unknown[],
  locations: 1,
  last_test_at: null,
  last_test_ok: null,
  created_at: "2026-11-01T10:00:00Z",
  ...over,
});

const BUILTIN = providerOf({ id: "prov-builtin", name: "This server", kind: "local", flavor: "disk", builtin: true, endpoint_url: null, region: null });

const locationOf = (over: Record<string, unknown>) => ({
  id: "loc-r2",
  name: "Music on R2",
  purpose: "library",
  provider: { id: "prov-r2", name: "Cloudflare R2", kind: "s3", flavor: "r2" },
  bucket: "e2e-music",
  prefix: "",
  base_path: null,
  mode: "read_only",
  enabled: false,
  quota_bytes: null,
  priority: 100,
  tier: "hot",
  media_types: [],
  storage_class: null,
  streaming_mode: "proxied",
  url_expiry_s: 300,
  max_concurrency: 4,
  requests_per_second: null,
  cache_policy: "default",
  fetch_for_analysis: true,
  pricing: {},
  thresholds: {},
  background_restricted: false,
  restricted_reason: null,
  health: { status: "healthy", checked_at: NOW, error: null, unavailable_since: null },
  capabilities: { list: true, read: true, range_read: true, presigned_urls: true, cors_config: true },
  used_bytes: 21_474_836_480,
  object_count: 1204,
  usage_checked_at: NOW,
  library_root: null,
  events: { enabled: false, configured: false },
  last_test_at: null,
  last_test_ok: null,
  created_at: NOW,
  ...over,
});

const passing = {
  ok: true,
  latency_ms: 640,
  steps: [
    { key: "endpoint", label: "Reach the endpoint", ok: true, skipped: false, detail: null, duration_ms: 40 },
    { key: "credentials", label: "Check the credentials", ok: true, skipped: false, detail: null, duration_ms: 5 },
    { key: "list", label: "List the bucket", ok: true, skipped: false, detail: null, duration_ms: 120 },
    { key: "write", label: "Write a test file", ok: false, skipped: true, detail: "Read-only location", duration_ms: null },
  ],
  capabilities: { list: true, presigned_urls: true, cors_config: true },
  problems: [],
  warnings: [],
};

const failing = {
  ok: false,
  latency_ms: 200,
  steps: [
    { key: "endpoint", label: "Reach the endpoint", ok: true, skipped: false, detail: null, duration_ms: 40 },
    { key: "credentials", label: "Check the credentials", ok: true, skipped: false, detail: null, duration_ms: 5 },
    { key: "list", label: "List the bucket", ok: false, skipped: false, detail: "The secret key is wrong (AccessDenied)", duration_ms: 150 },
  ],
  capabilities: {},
  problems: [],
  warnings: [],
};

const STORAGE_SETTINGS = {
  allow_private_endpoints: false,
  default_url_expiry_s: 300,
  health_check_interval_s: 300,
  failure_threshold: 3,
  circuit_base_s: 30,
  circuit_max_s: 900,
  staging_max_gb: 10,
  background_fetch_daily_gb: 50,
  default_scan_rps: 20,
  integrity_daily_sample: 50,
  verify_by_readback: true,
  remote_backups_include_secret_key: false,
};
const CACHE_SETTINGS = { enabled: true, max_size_gb: 20, min_free_gb: 5, expiration_days: 30, eviction: "lru", cache_on_play: true, prefetch: true, prefetch_interval_minutes: 60, max_concurrent_downloads: 2, auto_cleanup: true, max_item_mb: 2048 };

interface Call {
  method: string;
  path: string;
  body: unknown;
}

interface Mock {
  calls: Call[];
  providers: ReturnType<typeof providerOf>[];
  locations: ReturnType<typeof locationOf>[];
  unsavedTest: unknown;
  entries: { id: string; pinned: boolean; track: { id: string; title: string; artists: string[]; album: string | null } }[];
}

function newMock(over: Partial<Mock> = {}): Mock {
  return {
    calls: [],
    providers: [BUILTIN, providerOf({ credential: credential("cred-old", "active", { label: "First key" }), credentials: [credential("cred-old", "active", { label: "First key" })] })],
    locations: [
      locationOf({ id: "loc-main", name: "Main", provider: { id: "prov-builtin", name: "This server", kind: "local", flavor: "disk" }, bucket: null, base_path: "/data/music", enabled: true, library_root: { id: "root-main", name: "Main" }, last_test_ok: true, last_test_at: NOW, capabilities: { list: true, read: true } }),
      locationOf({ id: "loc-b2", name: "Archive on B2", provider: { id: "prov-b2", name: "Backblaze", kind: "s3", flavor: "b2" }, purpose: "general", mode: "read_write", tier: "archive", enabled: true, quota_bytes: 107_374_182_400, last_test_ok: true, last_test_at: NOW }),
    ],
    unsavedTest: passing,
    entries: [
      { id: "entry-1", pinned: false, track: { id: "track-1", title: "Song One", artists: ["E2E Artist"], album: "E2E Album" } },
      { id: "entry-2", pinned: true, track: { id: "track-2", title: "Song Two", artists: ["E2E Artist"], album: null } },
    ],
    ...over,
  };
}

/** Answers the storage API (and the two storage settings groups) from `mock`, recording every call. */
async function mockStorage(page: Page, mock: Mock) {
  await page.route(/\/api\/v1\/(storage|settings\/storage|settings\/storage_cache)(\/|\?|$)/, async (route) => {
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
    mock.calls.push({ method, path, body });
    const provider = (id: string) => mock.providers.find((p) => p.id === id);
    const location = (id: string) => mock.locations.find((l) => l.id === id);

    if (path === "/settings/storage") return json(route, method === "PUT" ? body : STORAGE_SETTINGS);
    if (path === "/settings/storage_cache") return json(route, method === "PUT" ? body : CACHE_SETTINGS);
    if (path === "/storage/flavors") return json(route, { items: FLAVORS });
    if (path === "/storage/media-origins") return json(route, { origins: ["https://e2e.r2.cloudflarestorage.com"] });
    if (path === "/storage/test") return json(route, mock.unsavedTest);

    if (path === "/storage/providers" && method === "GET") return json(route, { items: mock.providers });
    if (path === "/storage/providers" && method === "POST") {
      const b = body as { name: string; kind: string; flavor: string; endpoint_url?: string };
      const created = providerOf({ id: "prov-r2", name: b.name, kind: b.kind, flavor: b.flavor, endpoint_url: b.endpoint_url ?? null, region: "auto", locations: 0, credential: credential("cred-r2", "active"), credentials: [credential("cred-r2", "active")] });
      mock.providers.push(created);
      return json(route, created, 201);
    }
    let m = path.match(/^\/storage\/providers\/([^/]+)$/);
    if (m && method === "GET") return provider(m[1]) ? json(route, provider(m[1])) : json(route, { error: { code: "not_found", message: "Not found." } }, 404);
    m = path.match(/^\/storage\/providers\/([^/]+)\/credentials$/);
    if (m && method === "POST") {
      const p = provider(m[1]);
      const b = body as { label?: string };
      const added = credential("cred-new", "pending", { label: b.label ?? "", key_hint: "…9ZZ1" });
      if (p) p.credentials = [...p.credentials, added];
      return json(route, added, 201);
    }
    m = path.match(/^\/storage\/providers\/([^/]+)\/credentials\/([^/]+)\/test$/);
    if (m) return json(route, { ...passing, steps: passing.steps.slice(0, 2) });
    m = path.match(/^\/storage\/providers\/([^/]+)\/credentials\/([^/]+)\/activate$/);
    if (m) {
      const p = provider(m[1]);
      if (p) {
        p.credentials = (p.credentials as ReturnType<typeof credential>[]).map((c) =>
          c.id === m?.[2] ? { ...c, state: "active", activated_at: NOW } : c.state === "active" ? { ...c, state: "retired" } : c,
        );
        p.credential = (p.credentials as ReturnType<typeof credential>[]).find((c) => c.state === "active") ?? null;
      }
      return json(route, p);
    }

    if (path === "/storage/locations" && method === "GET") return json(route, { items: mock.locations });
    if (path === "/storage/locations" && method === "POST") {
      const b = body as Record<string, unknown>;
      const created = locationOf({ ...b, id: "loc-new", provider: { id: "prov-r2", name: "Cloudflare R2", kind: "s3", flavor: "r2" }, enabled: false, used_bytes: null, object_count: null });
      mock.locations.push(created);
      return json(route, created, 201);
    }
    m = path.match(/^\/storage\/locations\/([^/]+)$/);
    if (m && method === "GET") return location(m[1]) ? json(route, location(m[1])) : json(route, { error: { code: "not_found", message: "Not found." } }, 404);
    m = path.match(/^\/storage\/locations\/([^/]+)\/test$/);
    if (m) {
      const l = location(m[1]);
      if (l) Object.assign(l, { last_test_ok: true, last_test_at: new Date().toISOString() });
      return json(route, passing);
    }
    m = path.match(/^\/storage\/locations\/([^/]+)\/enable$/);
    if (m) {
      const l = location(m[1]);
      if (l) l.enabled = true;
      return json(route, l);
    }
    m = path.match(/^\/storage\/locations\/([^/]+)\/health$/);
    if (m) return json(route, { items: [{ checked_at: NOW, ok: true, latency_ms: 140, error_kind: null, message: null }] });

    if (path === "/storage/cache") return json(route, { enabled: true, used_bytes: 2_147_483_648, max_bytes: 21_474_836_480, free_bytes: 107_374_182_400, entries: mock.entries.length, pinned: mock.entries.filter((e) => e.pinned).length, downloading: 0, hit_ratio_7d: 0.82 });
    if (path === "/storage/cache/policies") return json(route, { items: [] });
    if (path === "/storage/cache/entries") {
      const pinned = url.searchParams.get("pinned");
      const items = mock.entries
        .filter((e) => pinned === null || String(e.pinned) === pinned)
        .map((e) => ({ id: e.id, asset_type: "audio", asset_id: `${e.id}-file`, track: e.track, size_bytes: 8_388_608, state: "ready", pinned: e.pinned, reason: e.pinned ? "pinned" : "played", hits: 3, last_access_at: NOW, created_at: NOW, expires_at: null }));
      return json(route, { items, next_cursor: null });
    }
    if (path === "/storage/cache/pin" || path === "/storage/cache/unpin") {
      const ids = (body as { track_ids?: string[] }).track_ids ?? [];
      const on = path.endsWith("/pin");
      for (const e of mock.entries) if (ids.includes(e.track.id)) e.pinned = on;
      return json(route, on ? { pinned: ids.length, queued: 0 } : { unpinned: ids.length });
    }

    if (path === "/storage/usage") {
      const day = (d: string) => ({ day: d, stored_bytes: 21_474_836_480, uploaded_bytes: 1_073_741_824, downloaded_bytes: 5_368_709_120, requests_class_a: 120, requests_class_b: 5400, cache_hits: 80, cache_misses: 20, replication_bytes: 0, migration_bytes: 0, estimated_cost: 0.04 });
      return json(route, {
        currency: "USD",
        estimated: true,
        cache_hit_ratio: 0.8,
        locations: [
          {
            location: { id: "loc-b2", name: "Archive on B2", tier: "archive" },
            days: [day("2026-11-28"), day("2026-11-29"), day("2026-11-30")],
            totals: { ...day("x"), estimated_cost: 0.12 },
            month_to_date_estimate: 1.2,
            projected_month_estimate: 1.24,
            thresholds: { monthly_cost_warning: 5, daily_egress_gb_limit: null, restrict_background: true },
            background_restricted: false,
            restricted_reason: null,
          },
        ],
      });
    }
    return json(route, { error: { code: "not_found", message: `Not mocked: ${method} ${path}`, details: null, request_id: "e2e" } }, 404);
  });
}

async function fillWizardUntilTest(page: Page) {
  await page.goto("/settings/storage/locations/new");
  await expect(page.getByRole("heading", { name: "Choose where the files are stored" })).toBeVisible();
  await expect(page.getByTestId("wizard-next")).toBeDisabled();
  await page.getByRole("radio", { name: /Cloudflare R2/ }).click();
  await page.getByTestId("wizard-next").click();
  await expect(page.getByRole("heading", { name: "Connection and credentials" })).toBeVisible();
  await page.getByLabel("Account ID", { exact: true }).fill(ACCOUNT);
  await page.getByLabel("Access key ID", { exact: true }).fill("AKIAE2EEXAMPLE7QX2");
  await page.getByLabel("Secret access key", { exact: true }).fill(SECRET);
  await expect(page.getByLabel("Secret access key", { exact: true })).toHaveAttribute("type", "password");
  await page.getByTestId("wizard-next").click();
  await expect(page.getByRole("heading", { name: "Where in the storage" })).toBeVisible();
  await page.getByLabel("Location name", { exact: true }).fill("Music on R2");
  await page.getByLabel("Bucket", { exact: true }).fill("e2e-music");
  await page.getByTestId("wizard-next").click();
  await expect(page.getByRole("heading", { name: "Test the connection" })).toBeVisible();
}

test.describe("storage settings (answered here)", () => {
  test.beforeEach(async ({ page }) => {
    await login(page);
  });
  test.afterEach(async ({ page }) => {
    await page.unrouteAll({ behavior: "ignoreErrors" });
  });

  test("the wizard: test the connection, save the location switched off, enable it and add it as a music library", async ({ page }) => {
    const mock = newMock();
    await mockStorage(page, mock);
    const roots: unknown[] = [];
    await page.route("**/api/v1/library/roots", (route) => {
      if (route.request().method() !== "POST") return route.fallback();
      roots.push(route.request().postDataJSON());
      return json(route, { id: "root-new", name: "Music on R2", path: "storage://loc-new" }, 201);
    });

    await fillWizardUntilTest(page);
    await expect(page.getByTestId("wizard-next")).toBeDisabled();
    await expect(page.getByText("Run the connection test first.")).toBeVisible();
    await page.getByTestId("wizard-test").click();
    const report = page.getByTestId("test-report");
    await expect(report.getByTestId("test-summary")).toHaveText("All 3 checks passed in 640 ms.");
    await expect(report.getByTestId("test-step")).toHaveCount(4);
    await expect(report.locator("[data-testid=test-step][data-status=skipped]")).toContainText("Read-only location");
    const unsaved = mock.calls.find((c) => c.path === "/storage/test")?.body as { provider: Record<string, unknown>; location: Record<string, unknown> };
    expect(unsaved.provider).toMatchObject({ kind: "s3", flavor: "r2", endpoint_url: `https://${ACCOUNT}.r2.cloudflarestorage.com`, credential: { kind: "static", access_key_id: "AKIAE2EEXAMPLE7QX2" } });
    expect(unsaved.location).toMatchObject({ name: "Music on R2", bucket: "e2e-music", purpose: "library", mode: "read_only" });

    await page.getByTestId("wizard-next").click();
    await expect(page.getByRole("heading", { name: "Options" })).toBeVisible();
    await page.getByTestId("wizard-next").click();
    await expect(page.getByTestId("wizard-review")).toContainText("e2e-music/");
    await page.getByTestId("wizard-save").click();

    const done = page.getByTestId("wizard-done");
    await expect(done.getByRole("heading", { name: "Saved “Music on R2”" })).toBeVisible();
    await expect(done.getByTestId("saved-test-report").getByTestId("test-summary")).toHaveText("All 3 checks passed in 640 ms.");
    expect(mock.calls.filter((c) => c.method === "POST").map((c) => c.path)).toEqual(["/storage/test", "/storage/providers", "/storage/locations", "/storage/locations/loc-new/test"]);
    await expect(done.getByTestId("wizard-add-root")).toBeDisabled();
    await done.getByTestId("wizard-enable").click();
    await expect(done.getByText("Enabled", { exact: true })).toBeVisible();
    await done.getByTestId("wizard-add-root").click();
    await expect(page.getByText("Added “Music on R2” to your library folders.")).toBeVisible();
    expect(roots).toEqual([{ storage_location_id: "loc-new", name: "Music on R2" }]);
    // The secret never comes back into the page, and nothing about it is kept in the browser.
    expect(await page.content()).not.toContain(SECRET);
    expect(await page.evaluate(() => JSON.stringify({ ...window.localStorage }))).not.toContain(SECRET);
  });

  test("a failing connection test names the step and the reason, and the wizard waits", async ({ page }) => {
    const mock = newMock({ unsavedTest: failing });
    await mockStorage(page, mock);
    await fillWizardUntilTest(page);
    await page.getByTestId("wizard-test").click();
    const report = page.getByTestId("test-report");
    await expect(report).toHaveAttribute("data-ok", "false");
    await expect(report.getByTestId("test-summary")).toHaveText("Failed at “List the bucket”: The secret key is wrong (AccessDenied)");
    await expect(report.locator("[data-testid=test-step][data-status=failed]")).toContainText("The secret key is wrong (AccessDenied)");
    await expect(page.getByTestId("wizard-next")).toBeDisabled();
    await expect(page.getByText("The test failed. Fix the problem and test again.")).toBeVisible();
    expect(mock.calls.some((c) => c.path === "/storage/providers" && c.method === "POST")).toBe(false);
  });

  test("credential rotation: add a key, test it, activate it; the old one is retired", async ({ page }) => {
    const mock = newMock();
    await mockStorage(page, mock);
    await page.goto("/settings/storage/providers");
    await page.getByRole("list", { name: "Providers" }).getByRole("link", { name: "Backblaze" }).click();
    await expect(page).toHaveURL(/\/settings\/storage\/providers\/prov-b2$/);
    const section = page.getByRole("region", { name: "Credentials" });
    await expect(section.getByTestId("credential-hint")).toHaveText("…7QX2");

    await section.getByTestId("credential-add").click();
    const dialog = page.getByRole("dialog");
    await dialog.getByLabel("Label").fill("Second key");
    await dialog.getByLabel("Access key ID", { exact: true }).fill("AKIAE2ENEW9ZZ1");
    await dialog.getByLabel("Secret access key", { exact: true }).fill(SECRET);
    await dialog.getByTestId("credential-add-submit").click();
    await expect(page.getByText("Credential added. Test it, then activate it.")).toBeVisible();
    expect(mock.calls.find((c) => c.path === "/storage/providers/prov-b2/credentials")?.body).toEqual({ kind: "static", access_key_id: "AKIAE2ENEW9ZZ1", secret_access_key: SECRET, label: "Second key" });

    const pending = section.locator("[data-testid=credential][data-state=pending]");
    await expect(pending).toContainText("Second key");
    await expect(pending.getByTestId("credential-activate")).toBeDisabled();
    await pending.getByRole("button", { name: "Test Second key", exact: true }).click();
    await expect(pending.getByTestId("credential-test-report")).toHaveAttribute("data-ok", "true");
    await pending.getByTestId("credential-activate").click();
    const confirm = page.getByRole("alertdialog");
    await expect(confirm).toContainText("Activate this credential?");
    await confirm.getByRole("button", { name: "Activate", exact: true }).click();
    await expect(page.getByText("The new credential is active. The previous one is retired.")).toBeVisible();
    await expect(section.locator("[data-testid=credential][data-state=active]")).toContainText("Second key");
    const retired = section.locator("[data-testid=credential][data-state=retired]");
    await expect(retired).toContainText("First key");
    await expect(retired.getByRole("button", { name: "Delete First key", exact: true })).toBeVisible();
    expect(await page.content()).not.toContain(SECRET);
  });

  test("cache entries can be pinned and unpinned", async ({ page }) => {
    const mock = newMock();
    await mockStorage(page, mock);
    await page.goto("/settings/storage/cache");
    await expect(page.getByTestId("cache-summary")).toContainText("82%");
    const list = page.getByTestId("cache-entries");
    const one = list.getByTestId("cache-entry").filter({ hasText: "Song One" });
    await expect(one).toHaveAttribute("data-pinned", "false");
    await one.getByRole("button", { name: "Pin Song One", exact: true }).click();
    await expect(page.getByText("Pinned “Song One”. It stays in the cache.")).toBeVisible();
    await expect(one).toHaveAttribute("data-pinned", "true");
    expect(mock.calls.find((c) => c.path === "/storage/cache/pin")?.body).toEqual({ track_ids: ["track-1"] });
    await one.getByRole("button", { name: "Unpin Song One", exact: true }).click();
    await expect(one).toHaveAttribute("data-pinned", "false");
    expect(mock.calls.find((c) => c.path === "/storage/cache/unpin")?.body).toEqual({ track_ids: ["track-1"] });
    // The pinned filter asks the server for pinned entries only.
    await page.getByTestId("cache-filter").getByRole("radio", { name: "Pinned", exact: true }).click();
    await expect(list.getByTestId("cache-entry")).toHaveCount(1);
    await expect(list.getByTestId("cache-entry")).toContainText("Song Two");
  });

  test("usage and costs are labelled as estimates", async ({ page }) => {
    const mock = newMock();
    await mockStorage(page, mock);
    await page.goto("/settings/storage/usage");
    await expect(page.getByTestId("usage-estimated-note")).toContainText("Estimated costs use your prices; Sonara can’t see your bill.");
    const card = page.getByTestId("location-usage-card");
    await expect(card.getByTestId("usage-estimates")).toContainText("Estimated, this billing period");
    await expect(card.getByTestId("usage-estimates")).toContainText("$1.20");
    await expect(card.getByRole("figure", { name: "Estimated cost per day" })).toBeVisible();
    await page.getByTestId("usage-period").getByRole("radio", { name: "7 days", exact: true }).click();
    await expect.poll(() => mock.calls.some((c) => c.path === "/storage/usage" && c.method === "GET")).toBe(true);
  });
});

test.describe("storage settings accessibility (answered here)", () => {
  for (const theme of ["dark", "light"] as const) {
    test(`the storage pages have no serious or critical axe findings (${theme})`, async ({ page }) => {
      await page.emulateMedia({ colorScheme: theme });
      await login(page);
      await mockStorage(page, newMock());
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
      await audit("overview", "/settings/storage", () => expect(page.getByRole("list", { name: "Storage locations" })).toBeVisible());
      await audit("wizard", "/settings/storage/locations/new", () => expect(page.getByRole("radio", { name: /Cloudflare R2/ })).toBeVisible());
      await audit("location", "/settings/storage/locations/loc-b2", () => expect(page.getByTestId("health-chart")).toBeVisible());
      await audit("providers", "/settings/storage/providers", () => expect(page.getByRole("list", { name: "Providers" })).toBeVisible());
      await audit("provider", "/settings/storage/providers/prov-b2", () => expect(page.getByRole("region", { name: "Credentials" })).toBeVisible());
      await audit("cache", "/settings/storage/cache", () => expect(page.getByTestId("cache-entries")).toBeVisible());
      await audit("usage", "/settings/storage/usage", () => expect(page.getByTestId("location-usage-card")).toBeVisible());
      await page.unrouteAll({ behavior: "ignoreErrors" });
      expect(findings, findings.join("\n")).toEqual([]);
    });
  }
});
