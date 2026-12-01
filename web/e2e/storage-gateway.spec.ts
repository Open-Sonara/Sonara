import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page, type Route } from "@playwright/test";
import { login } from "./helpers";

/**
 * Phase 34: the cloud gateway on a location's Streaming tab. The storage API is answered here (no Worker or S3
 * service needed): setting the gateway up with its address and secret (the secret is sent once and never shown),
 * switching the streaming mode to it, rotating the secret, and axe on the tab.
 */

const json = (route: Route, body: unknown, status = 200) => route.fulfill({ status, contentType: "application/json", body: JSON.stringify(body) });

const NOW = new Date().toISOString();
const SECRET = "e2e-gateway-secret-0123456789abcdefghij";
const NEW_SECRET = "e2e-rotated-secret-0123456789abcdefghij";
const WORKER = "https://media.e2e.example";

type Location = Record<string, unknown> & { gateway: Record<string, unknown> | null; streaming_mode: string };

const locationOf = (): Location => ({
  id: "loc-r2",
  name: "Music on R2",
  purpose: "general",
  provider: { id: "prov-r2", name: "Cloudflare R2", kind: "s3", flavor: "r2" },
  bucket: "e2e-music",
  prefix: "library/",
  base_path: null,
  mode: "read_write",
  enabled: true,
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
  used_bytes: 1_073_741_824,
  object_count: 120,
  usage_checked_at: NOW,
  library_root: null,
  events: { enabled: false, configured: false },
  gateway: null,
  last_test_at: NOW,
  last_test_ok: true,
  created_at: NOW,
});

const secretOut = (id: string, fingerprint: string) => ({ id, fingerprint, set_at: NOW, last_used_at: null });

async function mockStorage(page: Page, location: Location, calls: { method: string; path: string; body: unknown }[]) {
  await page.route(/\/api\/v1\/(storage|settings\/storage|settings\/storage_cache)(\/|\?|$)/, async (route) => {
    const request = route.request();
    const path = new URL(request.url()).pathname.replace(/^\/api\/v1/, "");
    const method = request.method();
    let body: Record<string, unknown> | null = null;
    try {
      body = request.postDataJSON();
    } catch {
      body = null;
    }
    calls.push({ method, path, body });
    if (path === "/storage/flavors") return json(route, { items: [] });
    if (path === "/storage/media-origins") return json(route, { origins: location.gateway ? [WORKER] : [] });
    if (path === "/storage/locations/loc-r2/health") return json(route, { items: [] });
    if (path === "/storage/locations/loc-r2" && method === "GET") return json(route, location);
    if (path === "/storage/locations/loc-r2" && method === "PATCH" && body) {
      if ("streaming_mode" in body) location.streaming_mode = String(body.streaming_mode);
      if ("url_expiry_s" in body) location.url_expiry_s = body.url_expiry_s;
      const gateway = body.gateway as Record<string, unknown> | null | undefined;
      if (gateway === null) location.gateway = null;
      else if (gateway) {
        const current = location.gateway?.secret as { id: string } | undefined;
        const rotated = Boolean(gateway.secret && current);
        location.gateway = {
          url: gateway.url,
          secret: gateway.secret ? secretOut(rotated ? "cred-2" : "cred-1", rotated ? "sha256:22222222" : "sha256:11111111") : location.gateway?.secret,
          previous_secret: gateway.retire_previous ? null : rotated ? location.gateway?.secret : (location.gateway?.previous_secret ?? null),
          max_streams_per_user: gateway.max_streams_per_user ?? 0,
          worker: { location_id: "loc-r2", bucket: "e2e-music", key_prefix: "library/" },
        };
      }
      return json(route, location);
    }
    return json(route, { error: { code: "not_found", message: `Not mocked: ${method} ${path}`, details: null, request_id: "e2e" } }, 404);
  });
}

test.describe("cloud gateway (answered here)", () => {
  test.beforeEach(async ({ page }) => {
    await login(page);
  });
  test.afterEach(async ({ page }) => {
    await page.unrouteAll({ behavior: "ignoreErrors" });
  });

  test("set up the gateway, stream through it, rotate its secret", async ({ page }) => {
    const location = locationOf();
    const calls: { method: string; path: string; body: unknown }[] = [];
    await mockStorage(page, location, calls);
    await page.goto("/settings/storage/locations/loc-r2");
    await page.getByRole("tab", { name: "Streaming" }).click();
    const settings = page.getByTestId("gateway-settings");
    await expect(settings.getByRole("heading", { name: "Cloud gateway (strict limits)" })).toBeVisible();
    await expect(page.getByRole("radio", { name: /Through the cloud gateway/ })).toBeDisabled();

    await settings.getByLabel("Worker address").fill(WORKER);
    await settings.getByLabel("Shared secret").fill(SECRET);
    await expect(settings.getByLabel("Shared secret")).toHaveAttribute("type", "password");
    await settings.getByRole("button", { name: "Set up the gateway" }).click();
    await expect(settings.getByTestId("gateway-status")).toContainText("sha256:11111111");
    const setup = calls.find((c) => c.method === "PATCH" && (c.body as { gateway?: unknown }).gateway);
    expect(setup?.body).toEqual({ gateway: { url: WORKER, secret: SECRET, max_streams_per_user: 0 } });
    await expect(settings.getByLabel(/New shared secret/)).toHaveValue("");
    await expect(page.getByText(SECRET)).toHaveCount(0);
    await expect(settings.getByTestId("gateway-worker-settings")).toContainText('SONARA_LOCATION_ID = "loc-r2"');

    // the streaming mode can now be the gateway
    await page.getByRole("radio", { name: /Through the cloud gateway/ }).click();
    await page.getByRole("button", { name: "Save streaming settings" }).click();
    await expect.poll(() => location.streaming_mode).toBe("gateway");
    await expect(settings.getByTestId("gateway-remove")).toBeDisabled();

    // rotation: a new secret, the previous one accepted until it's retired
    await settings.getByLabel(/New shared secret/).fill(NEW_SECRET);
    await settings.getByRole("button", { name: "Save the gateway" }).click();
    const previous = settings.getByTestId("gateway-previous");
    await expect(previous).toContainText("sha256:11111111");
    await expect(settings.getByTestId("gateway-status")).toContainText("sha256:22222222");
    await previous.getByRole("button", { name: /Stop accepting the previous secret/ }).click();
    await expect(settings.getByTestId("gateway-previous")).toHaveCount(0);
  });

  for (const theme of ["dark", "light"] as const) {
    test(`the gateway settings have no serious or critical axe findings (${theme})`, async ({ page }) => {
      await page.emulateMedia({ colorScheme: theme });
      const location = locationOf();
      location.gateway = {
        url: WORKER,
        secret: secretOut("cred-1", "sha256:11111111"),
        previous_secret: secretOut("cred-0", "sha256:00000000"),
        max_streams_per_user: 2,
        worker: { location_id: "loc-r2", bucket: "e2e-music", key_prefix: "library/" },
      };
      await mockStorage(page, location, []);
      await page.goto("/settings/storage/locations/loc-r2");
      await page.getByRole("tab", { name: "Streaming" }).click();
      await expect(page.getByTestId("gateway-previous")).toBeVisible();
      await page.waitForTimeout(300);
      const result = await new AxeBuilder({ page }).withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"]).analyze();
      const findings = result.violations.filter((v) => v.impact === "serious" || v.impact === "critical").map((v) => `${v.id}: ${v.help}`);
      expect(findings, findings.join("\n")).toEqual([]);
    });
  }
});
