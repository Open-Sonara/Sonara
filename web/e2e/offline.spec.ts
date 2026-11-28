import { expect, test, type Page } from "@playwright/test";
import { findAlbum, login, unique } from "./helpers";

async function csrf(page: Page): Promise<string> {
  return (await page.context().cookies()).find((c) => c.name === "sonara_csrf")?.value ?? "";
}

test.describe("offline listening", () => {
  test("a playlist saved for offline plays with the network off, then its copy is removed", async ({ page, context }) => {
    test.setTimeout(120_000);
    await login(page);
    const me = (await (await page.request.get("/api/v1/auth/me")).json()) as { features?: { offline_downloads?: boolean } };
    test.skip(!me.features?.offline_downloads, "Offline downloads are turned off on this server (audio.offline_downloads).");
    const headers = { "X-CSRF-Token": await csrf(page) };
    // Tracks that decode (the one-track fixture album holds a stub file).
    const album = await findAlbum(page.request, 2);
    test.skip(!album, "Needs an album with two tracks.");
    const tracks = ((await (await page.request.get(`/api/v1/tracks?album_id=${album!.id}&limit=2&sort=title`)).json()) as { items: { id: string; title: string }[] }).items;
    const name = unique("E2E offline");
    const playlist = (await (await page.request.post("/api/v1/playlists", { data: { name, track_ids: tracks.map((t) => t.id) }, headers })).json()) as { id: string };
    try {
      await page.goto(`/playlists/${playlist.id}`);
      // The service worker must control the page to answer from the offline copy.
      await page.evaluate(() => navigator.serviceWorker.ready.then(() => true));
      if (!(await page.evaluate(() => Boolean(navigator.serviceWorker.controller)))) await page.reload();
      expect(await page.evaluate(() => Boolean(navigator.serviceWorker.controller))).toBe(true);

      const toggle = page.getByRole("switch", { name: `Keep “${name}” available offline` });
      await toggle.click();
      await expect(page.getByTestId("offline-status")).toContainText("2 of 2 tracks", { timeout: 30_000 });
      await expect(page.getByTestId("offline-badge")).toBeVisible();

      // Offline: the banner says so, and a saved track plays from the copy on this device.
      await context.setOffline(true);
      await expect(page.getByTestId("offline-banner")).toBeVisible();
      const fromCache = page.waitForResponse((r) => /\/api\/v1\/tracks\/[^/]+\/stream/.test(r.url()) && r.fromServiceWorker());
      const row = page.getByTestId("playlist-entries").getByTestId("track-row").first();
      await row.hover();
      await row.getByRole("button", { name: `Play ${tracks[0].title}` }).click();
      expect([200, 206]).toContain((await fromCache).status());
      await expect
        .poll(() => page.evaluate(() => [...document.querySelectorAll<HTMLAudioElement>('[data-testid="audio-deck"]')].some((a) => Boolean(a.currentSrc) && a.error === null && a.readyState > 0)), {
          timeout: 15_000,
        })
        .toBe(true);
      const pause = page.getByTestId("player-bar").getByTestId("player-play-pause");
      if ((await pause.getAttribute("aria-label")) === "Pause") await pause.click();

      // Back online: remove the offline copy.
      await context.setOffline(false);
      await expect(page.getByTestId("offline-banner")).toHaveCount(0);
      await toggle.click();
      await expect(page.getByTestId("offline-status")).toContainText("Save to this device");
      await page.goto("/settings/playback");
      await expect(page.getByTestId("offline-settings")).toContainText("Nothing saved yet");
    } finally {
      await context.setOffline(false);
      await page.request.delete(`/api/v1/playlists/${playlist.id}`, { headers });
    }
  });
});
