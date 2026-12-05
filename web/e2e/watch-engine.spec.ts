import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page } from "@playwright/test";
import { login, waitForLibrary } from "./helpers";

/**
 * Phase 37 (Sonara Watch), the engine: the provider status page and its API, following and monitoring an artist apart
 * from the artist page's Watch panel (with server monitoring switched on for the test and restored afterwards), the
 * release's monitoring on the album page, and automatic monitoring in Watch settings. The test stack has no catalog
 * access, so nothing here waits on a provider. Each test restores what it changed.
 */

const TAGS = ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"];

async function csrf(page: Page): Promise<string> {
  return (await page.context().cookies()).find((c) => c.name === "sonara_csrf")?.value ?? "";
}

async function noSeriousViolations(page: Page, include: string) {
  await page.waitForTimeout(300);
  const result = await new AxeBuilder({ page }).withTags(TAGS).include(include).analyze();
  const blocking = result.violations.filter((v) => v.impact === "serious" || v.impact === "critical");
  expect(blocking.map((v) => `${v.id}: ${v.help}`)).toEqual([]);
}

/** Turns Collections and server-wide monitoring on for one test; returns a function that puts the settings back. */
async function withMonitoring(page: Page): Promise<() => Promise<void>> {
  const headers = { "X-CSRF-Token": await csrf(page) };
  const before = (await (await page.request.get("/api/v1/settings/collections")).json()) as Record<string, unknown>;
  if (before.enabled === true && before.monitoring_enabled === true) return async () => {};
  const put = await page.request.put("/api/v1/settings/collections", { data: { ...before, enabled: true, monitoring_enabled: true }, headers });
  expect(put.ok(), await put.text()).toBeTruthy();
  return async () => {
    const current = (await (await page.request.get("/api/v1/settings/collections")).json()) as Record<string, unknown>;
    await page.request.put("/api/v1/settings/collections", { data: { ...current, enabled: before.enabled, monitoring_enabled: before.monitoring_enabled }, headers });
  };
}

interface FollowRow {
  id: string;
  followed: boolean;
  monitoring_state: "off" | "active" | "paused";
}

async function rowFor(page: Page, artistId: string): Promise<FollowRow | null> {
  const answer = (await (await page.request.get(`/api/v1/watch/artists?artist_id=${artistId}&limit=1`)).json()) as { items: FollowRow[] };
  return answer.items[0] ?? null;
}

test.describe("Sonara Watch engine", () => {
  test.beforeEach(async ({ page }) => {
    await login(page);
  });

  test("provider status lists each provider with its health and daily cap; the API needs a session", async ({ page, playwright }) => {
    const answer = await page.request.get("/api/v1/watch/providers");
    expect(answer.status()).toBe(200);
    const providers = ((await answer.json()) as { items: { provider: string; capabilities: string[] }[] }).items;
    expect(providers.map((p) => p.provider)).toEqual(expect.arrayContaining(["musicbrainz", "listenbrainz"]));
    // One row per provider (ListenBrainz's fresh releases, with future dates, are its upcoming releases).
    expect(new Set(providers.map((p) => p.provider)).size).toBe(providers.length);
    expect(providers.find((p) => p.provider === "listenbrainz")?.capabilities).toContain("upcoming_releases");
    expect((await page.request.get("/api/v1/watch/provider-usage?days=7")).status()).toBe(200);

    await page.goto("/watch/providers");
    await expect(page.getByTestId("watch-providers")).toBeVisible();
    await expect(page.getByRole("navigation", { name: "Watch" }).getByRole("link", { name: "Provider status" })).toHaveAttribute("aria-current", "page");
    await expect(page.locator('[data-testid="provider-card"][data-provider="musicbrainz"]')).toContainText("MusicBrainz");
    await expect(page.getByTestId("provider-usage")).toBeVisible();
    await noSeriousViolations(page, '[data-testid="watch-providers"]');

    const anonymous = await playwright.request.newContext({ baseURL: new URL(page.url()).origin });
    expect((await anonymous.get("/api/v1/watch/providers")).status()).toBe(401);
    expect((await anonymous.get("/api/v1/watch/artists")).status()).toBe(401);
    await anonymous.dispose();
  });

  test("follow and monitor an artist apart from its Watch panel", async ({ page }) => {
    const artists = (await (await page.request.get("/api/v1/artists?limit=1")).json()) as { items: { id: string; name: string }[] };
    const artist = artists.items[0];
    test.skip(!artist, "The test library has no artist.");
    const existing = await rowFor(page, artist.id);
    test.skip(existing !== null, "The admin already follows or monitors this artist; nothing is changed.");
    const restore = await withMonitoring(page);
    const headers = { "X-CSRF-Token": await csrf(page) };
    try {
      await page.goto(`/artists/${artist.id}`);
      const part = page.getByTestId("artist-follow");
      const state = page.getByTestId("artist-follow-state");
      await expect(state).toHaveText("Not following · not monitored");

      await part.getByTestId("watch-follow").click();
      await expect(state).toHaveText("Following · not monitored");
      await part.getByTestId("watch-monitor").click();
      await expect(state).toHaveText("Following · monitored");
      await noSeriousViolations(page, '[data-testid="artist-watch"]');

      // Unfollowing keeps monitoring.
      await part.getByTestId("watch-follow").click();
      await expect(state).toHaveText("Not following · monitored");
      expect(await rowFor(page, artist.id)).toMatchObject({ followed: false, monitoring_state: "active" });

      await part.getByTestId("watch-pause").click();
      await expect(state).toHaveText("Not following · monitoring paused");
      await part.getByTestId("watch-resume").click();
      await expect(state).toHaveText("Not following · monitored");

      // Stopping monitoring of an artist you don't follow leaves nothing behind.
      await part.getByTestId("watch-stop").click();
      await expect(page.getByRole("alertdialog")).toContainText("following doesn’t change");
      await page.getByRole("alertdialog").getByRole("button", { name: "Stop monitoring" }).click();
      await expect(state).toHaveText("Not following · not monitored");
      expect(await rowFor(page, artist.id)).toBeNull();
    } finally {
      const left = await rowFor(page, artist.id);
      if (left) await page.request.delete(`/api/v1/watch/artists/${left.id}`, { headers });
      await restore();
    }
  });

  test("the album page shows the release's monitoring in its Watch panel", async ({ page }) => {
    await waitForLibrary(page.request, 1);
    const albums = (await (await page.request.get("/api/v1/albums?limit=1")).json()) as { items: { id: string }[] };
    test.skip(albums.items.length === 0, "Needs an album on the stack.");
    await page.goto(`/albums/${albums.items[0].id}`);
    const panel = page.getByTestId("release-watch");
    await expect(panel).toBeVisible();
    await expect(panel.getByTestId("release-monitoring")).toBeVisible();
    await noSeriousViolations(page, '[data-testid="release-watch"]');
  });

  test("Watch settings show automatic monitoring with its own rules", async ({ page }) => {
    await page.goto("/watch/settings");
    const form = page.getByTestId("watch-engine-settings");
    await expect(form).toBeVisible();
    await expect(form.getByText("Artists I follow")).toBeVisible();
    await expect(form.getByRole("link", { name: "Collections settings" })).toHaveAttribute("href", "/collections/settings");
    await noSeriousViolations(page, '[data-testid="watch-engine-settings"]');
  });

  test("managers change the engine's server settings, and other sections' keys stay", async ({ page }) => {
    const headers = { "X-CSRF-Token": await csrf(page) };
    const before = (await (await page.request.get("/api/v1/settings/watch")).json()) as Record<string, unknown>;
    const jitter = before.jitter_pct === 20 ? 21 : 20;
    try {
      await page.goto("/watch/settings");
      const form = page.getByTestId("watch-engine-server");
      await expect(form).toBeVisible();
      await expect(form.getByTestId("watch-engine-provider-caps")).toContainText("MusicBrainz");
      await noSeriousViolations(page, '[data-testid="watch-engine-server"]');
      await form.getByRole("textbox", { name: "Spread checks by up to" }).fill(String(jitter));
      const saved = page.waitForResponse((r) => r.url().endsWith("/api/v1/settings/watch") && r.request().method() === "PUT");
      await form.getByRole("button", { name: "Save engine settings" }).click();
      expect((await saved).status()).toBe(200);
      await expect(page.getByText("Monitoring engine settings saved.")).toBeVisible();
      const after = (await (await page.request.get("/api/v1/settings/watch")).json()) as Record<string, unknown>;
      expect(after.jitter_pct).toBe(jitter);
      expect(after.radar_size).toBe(before.radar_size);
      expect(after.max_calendar_feeds_per_user).toBe(before.max_calendar_feeds_per_user);
    } finally {
      const current = (await (await page.request.get("/api/v1/settings/watch")).json()) as Record<string, unknown>;
      await page.request.put("/api/v1/settings/watch", { data: { ...current, jitter_pct: before.jitter_pct }, headers });
    }
  });
});
