import { expect, test, type Page } from "@playwright/test";
import { findAlbum, login, titleFromRowLabel } from "./helpers";

/** Phase 34: buffering the next track, and the streaming cache (settings, the track menu, keeping a played file). */

async function offlineAllowed(page: Page): Promise<boolean> {
  const me = (await (await page.request.get("/api/v1/auth/me")).json()) as { features?: { offline_downloads?: boolean } };
  return Boolean(me.features?.offline_downloads);
}

async function choose(page: Page, field: string, option: string) {
  const saved = page.waitForResponse((r) => r.url().endsWith("/api/v1/me/preferences") && r.request().method() === "PUT");
  await page.getByRole("combobox", { name: field }).click();
  await page.getByRole("option", { name: option, exact: true }).click();
  expect((await saved).ok()).toBe(true);
}

test.describe("buffering and the streaming cache", () => {
  test("buffering the next track can be turned off, and says what that costs", async ({ page }) => {
    await login(page);
    await page.goto("/settings/playback");
    const field = page.getByRole("combobox", { name: "Buffer the next track" });
    await expect(field).toBeVisible();
    try {
      await choose(page, "Buffer the next track", "Never");
      await expect(page.getByText(/crossfades into the next track don’t happen/)).toBeVisible();
      await page.reload();
      await expect(page.getByRole("combobox", { name: "Buffer the next track" })).toContainText("Never");
    } finally {
      await choose(page, "Buffer the next track", "Automatically");
    }
    await expect(page.getByRole("combobox", { name: "Buffer the next track" })).toContainText("Automatically");
  });

  test("the streaming cache: settings, keeping a track by hand, and a played file kept on this device", async ({ page }) => {
    test.setTimeout(90_000);
    await login(page);
    test.skip(!(await offlineAllowed(page)), "Offline downloads (and with them the streaming cache) are turned off on this server.");
    await page.goto("/settings/playback");
    // The service worker must control the page for anything to be kept.
    await page.evaluate(() => navigator.serviceWorker.ready.then(() => true));
    if (!(await page.evaluate(() => Boolean(navigator.serviceWorker.controller)))) await page.reload();

    const section = page.locator("#streaming-cache");
    await expect(section.getByRole("heading", { name: "Streaming cache" })).toBeVisible();
    const toggle = section.getByRole("switch", { name: "Keep music you play" });
    await expect(toggle).not.toBeChecked();
    await toggle.click();
    const settings = page.getByTestId("stream-cache-settings");
    await expect(settings.getByRole("combobox", { name: "Maximum size" })).toContainText("1 GB");
    await expect(page.getByTestId("stream-cache-usage")).toContainText("0 tracks");
    await expect(settings.getByRole("switch", { name: "Liked Songs" })).toBeChecked();

    try {
      // Kept by hand from a track's menu (only offered while the cache is on).
      const album = await findAlbum(page.request, 1);
      test.skip(!album, "Needs an album.");
      await page.goto(`/albums/${album!.id}`);
      const row = page.getByRole("list", { name: "Tracks" }).getByTestId("track-row").first();
      const title = titleFromRowLabel(await row.getAttribute("aria-label"));
      await row.hover();
      await row.getByRole("button", { name: `More actions for ${title}` }).first().click();
      await page.getByRole("menuitem", { name: "Keep in streaming cache" }).click();
      await expect(page.getByText(`“${title}” stays in the streaming cache`)).toBeVisible();
      await row.getByRole("button", { name: `More actions for ${title}` }).first().click();
      await expect(page.getByRole("menuitem", { name: "Stop keeping in streaming cache" })).toBeVisible();
      await page.keyboard.press("Escape");

      // Played through the worker: the server's file is kept once the player has read all of it.
      const stream = page.waitForResponse((r) => new URL(r.url()).pathname.endsWith("/stream") && r.request().method() === "GET");
      await row.dblclick();
      const response = await stream;
      test.skip(!response.headers()["x-sonara-media-key"], "This server doesn't send media keys.");
      expect(response.fromServiceWorker()).toBe(true);
      await expect
        .poll(() => page.evaluate(async () => (await caches.keys()).filter((n) => n.startsWith("sonara-stream-v1-")).length), { timeout: 30_000 })
        .toBe(1);
      const pause = page.getByTestId("player-bar").getByTestId("player-play-pause");
      if ((await pause.getAttribute("aria-label")) === "Pause") await pause.click();

      await page.goto("/settings/playback");
      await expect(page.getByTestId("stream-cache-usage")).not.toContainText("0 tracks", { timeout: 15_000 });
      await page.getByRole("button", { name: "Clear streaming cache" }).click();
      await page.getByRole("alertdialog").getByRole("button", { name: "Clear" }).click();
      await expect(page.getByText("Streaming cache cleared")).toBeVisible();
      await expect(page.getByTestId("stream-cache-usage")).toContainText("0 tracks");
    } finally {
      await page.goto("/settings/playback");
      const off = page.locator("#streaming-cache").getByRole("switch", { name: "Keep music you play" });
      if (await off.isChecked()) await off.click();
    }
  });
});
