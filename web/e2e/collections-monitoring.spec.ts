import AxeBuilder from "@axe-core/playwright";
import { readFileSync } from "node:fs";
import { expect, test, type Page } from "@playwright/test";
import { login, unique } from "./helpers";

/**
 * Phase 35 (Sonara Collections), monitoring: monitor an artist from its page (with monitoring switched on for the
 * test and restored afterwards), see it under Watch → Monitored artists (moved from Collections → Artists in
 * Phase 37; the old URL redirects) and stop monitoring (the artist stays listed as followed); create and export a
 * profile; upcoming releases (moved to Watch → Upcoming releases; mocked: the test stack has no catalog); the settings
 * page at phone width. Each test restores what it changed and depends on nothing other specs leave behind.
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

/** Turns server-wide monitoring on for one test; returns a function that puts the setting back. */
async function withMonitoring(page: Page): Promise<() => Promise<void>> {
  const headers = { "X-CSRF-Token": await csrf(page) };
  const before = (await (await page.request.get("/api/v1/settings/collections")).json()) as Record<string, unknown>;
  if (before.monitoring_enabled === true) return async () => {};
  const put = await page.request.put("/api/v1/settings/collections", { data: { ...before, monitoring_enabled: true }, headers });
  expect(put.ok(), await put.text()).toBeTruthy();
  return async () => {
    const current = (await (await page.request.get("/api/v1/settings/collections")).json()) as Record<string, unknown>;
    await page.request.put("/api/v1/settings/collections", { data: { ...current, monitoring_enabled: before.monitoring_enabled }, headers });
  };
}

test.describe("Sonara Collections monitoring", () => {
  test.beforeEach(async ({ page }) => {
    await login(page);
  });

  test("monitor an artist from its page, find it under Monitored artists, stop monitoring keeps the follow", async ({ page }) => {
    const artists = (await (await page.request.get("/api/v1/artists?limit=1")).json()) as { items: { id: string; name: string }[] };
    const artist = artists.items[0];
    test.skip(!artist, "The test library has no artist.");
    const restore = await withMonitoring(page);
    const headers = { "X-CSRF-Token": await csrf(page) };
    const before = (await (await page.request.get(`/api/v1/artists/${artist.id}/monitoring`)).json()) as { monitored: boolean; followed: boolean; followed_artist_id: string | null };
    try {
      if (before.monitored) await page.request.delete(`/api/v1/artists/${artist.id}/monitor`, { headers });
      await page.goto(`/artists/${artist.id}`);
      await page.getByTestId("monitor-artist").click();
      const dialog = page.getByTestId("monitor-artist-dialog");
      await expect(dialog).toBeVisible();
      await expect(dialog.getByTestId("monitor-catalog")).toBeVisible();
      await noSeriousViolations(page, '[data-testid="monitor-artist-dialog"]');
      await dialog.getByTestId("monitor-mode").click();
      await page.getByRole("option", { name: "Future releases" }).click();
      const monitored = page.waitForResponse((r) => r.url().endsWith(`/api/v1/artists/${artist.id}/monitor`) && r.request().method() === "POST");
      await dialog.getByTestId("monitor-save").click();
      const body = (await (await monitored).json()) as { monitored: boolean; settings: { mode: { value: string; source: string } } };
      expect(body.monitored).toBe(true);
      expect(body.settings.mode).toMatchObject({ value: "future", source: "artist" });
      await expect(page.getByTestId("monitor-artist")).toHaveText(/Monitoring/);

      // the old Collections URL redirects to the Watch center's page
      await page.goto("/collections/artists");
      await expect(page).toHaveURL(/\/watch\/artists$/);
      await expect(page.getByRole("navigation", { name: "Watch" }).getByRole("link", { name: "Monitored artists" })).toHaveAttribute("aria-current", "page");
      const row = page.getByTestId("monitored-artist").filter({ hasText: artist.name });
      await expect(row).toContainText("Future releases");
      await noSeriousViolations(page, '[data-testid="watch-monitored-artists"]');
      await row.getByRole("button", { name: `Stop monitoring ${artist.name}` }).click();
      await expect(page.getByRole("alertdialog")).toContainText("Your music, playlists and favorites stay");
      await page.getByRole("alertdialog").getByRole("button", { name: "Stop monitoring" }).click();
      // the page lists followed artists too: the row stays, as followed and not monitored
      await expect(row).toHaveAttribute("data-state", "off");
      await expect(row).toContainText("Not monitored");
      await expect(row.getByRole("button", { name: `Stop monitoring ${artist.name}` })).toHaveCount(0);
      const after = (await (await page.request.get(`/api/v1/artists/${artist.id}/monitoring`)).json()) as { monitored: boolean; followed: boolean };
      expect(after).toMatchObject({ monitored: false, followed: true });
    } finally {
      const now = (await (await page.request.get(`/api/v1/artists/${artist.id}/monitoring`)).json()) as { monitored: boolean; followed_artist_id: string | null };
      if (now.monitored && !before.monitored) await page.request.delete(`/api/v1/artists/${artist.id}/monitor`, { headers });
      if (!before.followed && now.followed_artist_id) await page.request.delete(`/api/v1/me/following/${now.followed_artist_id}`, { headers });
      await restore();
    }
  });

  test("create, export and delete a profile; official ones are read-only", async ({ page }) => {
    const name = unique("E2E profile");
    let id: string | null = null;
    try {
      await page.goto("/collections/profiles");
      await expect(page.getByTestId("profiles-page")).toBeVisible();
      const official = page.getByTestId("profile-row").filter({ hasText: "Official" }).first();
      await expect(official).toBeVisible();
      await expect(official.getByRole("button", { name: /^Edit/ })).toHaveCount(0);

      await page.getByTestId("profile-new").click();
      const form = page.getByTestId("profile-form");
      await form.getByTestId("profile-name").fill(name);
      await form.getByTestId("profile-mode").click();
      await page.getByRole("option", { name: "Studio albums" }).click();
      // "Leave out" (the exclusion presets); "Versions to include" may list a Karaoke version type too
      await form.getByTestId("profile-presets").getByLabel("Karaoke").check();
      await noSeriousViolations(page, '[data-testid="profile-dialog"]');
      const created = page.waitForResponse((r) => r.url().endsWith("/api/v1/collection-profiles") && r.request().method() === "POST");
      await form.getByTestId("profile-save").click();
      const profile = (await (await created).json()) as { id: string; settings: Record<string, unknown> };
      id = profile.id;
      expect(profile.settings).toMatchObject({ mode: "studio", exclusions: { presets: ["karaoke"] } });

      const row = page.getByTestId("profile-row").filter({ hasText: name });
      const downloading = page.waitForEvent("download");
      await row.getByRole("button", { name: `Export ${name}` }).click();
      const download = await downloading;
      expect(download.suggestedFilename()).toMatch(/\.sonara-profile\.json$/);
      const file = JSON.parse(readFileSync((await download.path())!, "utf8")) as Record<string, unknown>;
      expect(file).toMatchObject({ format: "sonara-collection-profile", format_version: 1, name });
      expect(JSON.stringify(file)).not.toMatch(/"id"\s*:/);

      await row.getByRole("button", { name: `Delete ${name}` }).click();
      await page.getByRole("alertdialog").getByRole("button", { name: "Delete profile" }).click();
      await expect(page.getByTestId("profile-row").filter({ hasText: name })).toHaveCount(0);
      id = null;
    } finally {
      if (id) await page.request.delete(`/api/v1/collection-profiles/${id}`, { headers: { "X-CSRF-Token": await csrf(page) } });
    }
  });

  test("upcoming releases moved to Watch and show their date at its precision", async ({ page }) => {
    // The test stack has no catalog: answer with one scheduled release (a ReleaseSummary, as GET /watch/upcoming does).
    await page.route("**/api/v1/watch/upcoming*", (route) =>
      route.fulfill({
        json: {
          items: [
            {
              release_group_id: "0193a2b4-0000-7000-8000-0000000000e2", title: "E2E Night Drive", artist_name: "Nova Lines", artist_id: null, musicbrainz_artist_id: null,
              musicbrainz_release_group_id: null, primary_type: "album", secondary_types: [], date: "2031-03-12", date_precision: "day", date_confidence: "official",
              release_timezone: null, lifecycle: "scheduled", lifecycle_changed_at: null, announced_at: null, released_at: null, checked_at: null, genres: [], album_id: null,
              artwork_url: null, followed: true, monitored: false, owned: false,
            },
          ],
        },
      }),
    );
    // the old Collections URL redirects to the Watch center's page
    await page.goto("/collections/upcoming");
    await expect(page).toHaveURL(/\/watch\/upcoming$/);
    const row = page.getByTestId("upcoming-release").filter({ hasText: "E2E Night Drive" });
    await expect(row.getByTestId("upcoming-date")).toHaveText("Expected 12 March 2031");
    // Collections' old badges are gone: Watch says what it knows, a confirmed day here
    await expect(row).not.toContainText("Announced");
    await expect(row).not.toContainText("Not available yet");
    await noSeriousViolations(page, '[data-testid="upcoming-releases-page"]');
  });

  test("the settings page works at phone width", async ({ page }) => {
    await page.setViewportSize({ width: 360, height: 760 });
    await page.goto("/collections/settings");
    await expect(page.getByTestId("collection-preferences")).toBeVisible();
    await expect(page.getByTestId("server-limits")).toBeVisible();
    // release news is Sonara Watch's: no Collections choice for upcoming releases, a link to Watch's instead
    await expect(page.getByTestId("preferences-events").getByLabel("Upcoming releases announced")).toHaveCount(0);
    await expect(page.getByTestId("preferences-release-news").getByRole("link", { name: "Watch notifications" })).toHaveAttribute("href", "/watch/notifications");
    const overflow = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
    expect(overflow).toBeLessThanOrEqual(1);
    const box = await page.getByTestId("preferences-save").boundingBox();
    expect(box && box.height).toBeGreaterThanOrEqual(24);
    await noSeriousViolations(page, '[data-testid="collection-settings-page"]');
  });
});
