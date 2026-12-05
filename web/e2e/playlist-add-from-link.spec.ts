import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page } from "@playwright/test";
import { login, unique } from "./helpers";

/**
 * Download a video link straight into a playlist from the playlist itself (no subscription). The composed stack can't
 * download from a source, so the download request is answered with page.route; the playlist is real and deleted
 * afterwards. Runs at desktop and phone (360 px) widths, with axe. Nothing depends on what other specs leave behind.
 */

const TAGS = ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"];
const URL = "https://www.youtube.com/watch?v=e2eFromLink";

async function csrf(page: Page): Promise<string> {
  return (await page.context().cookies()).find((c) => c.name === "sonara_csrf")?.value ?? "";
}

for (const width of [1280, 360]) {
  test.describe(`add from link on a playlist (${width}px)`, () => {
    test.use({ viewport: { width, height: width === 360 ? 780 : 900 } });

    test("downloads a video link into this playlist, split into tracks", async ({ page }) => {
      await login(page);
      const headers = { "X-CSRF-Token": await csrf(page) };
      const name = unique("E2E link playlist");
      const made = await page.request.post("/api/v1/playlists", { data: { name }, headers });
      expect(made.ok()).toBeTruthy();
      const playlistId = ((await made.json()) as { id: string }).id;
      let requested: Record<string, unknown> | null = null;
      try {
        await page.route(/\/api\/v1\/downloads(\?.*)?$/, async (route) => {
          if (route.request().method() !== "POST") return route.continue();
          requested = route.request().postDataJSON() as Record<string, unknown>;
          return route.fulfill({
            status: 201,
            json: {
              id: "01900000-0000-7000-8000-0000000a2c01", state: "queued", failure_kind: null, provider: "youtube",
              source_id: "e2eFromLink", source_url: URL, title: null, artist: null, uploader: null, duration_s: null,
              priority: 0, progress: null, bytes_done: null, bytes_total: null, speed_bps: null, eta_s: null, attempts: 0,
              max_attempts: 4, next_attempt_at: null, message: null, result_track_id: null, import_entry_id: null,
              target_playlist_id: playlistId,
              split: { replace_in_playlist: true, same_artist: false, import_id: null, message: null, state: "waiting" },
              created_at: new Date().toISOString(), started_at: null, finished_at: null,
            },
          });
        });

        await page.goto(`/playlists/${playlistId}`);
        await page.getByTestId("playlist-add-from-link").click();
        const dialog = page.getByRole("dialog", { name: "Add a download" });
        // Opened from the playlist, it's chosen already.
        await expect(dialog.getByRole("combobox", { name: /Add to playlist/ })).toContainText(name);
        await dialog.getByRole("textbox", { name: "Video link" }).fill(URL);
        await dialog.getByRole("switch", { name: "It’s a whole album or mix: split it into tracks" }).click();
        await expect(dialog.getByRole("switch", { name: "The tracks take its place in the playlist" })).toBeChecked();
        await page.waitForTimeout(300);
        const result = await new AxeBuilder({ page }).withTags(TAGS).include("[role=dialog]").analyze();
        expect(result.violations.filter((v) => v.impact === "serious" || v.impact === "critical").map((v) => `${v.id}: ${v.help}`)).toEqual([]);
        if (width === 360) {
          const box = await dialog.boundingBox();
          expect(box && box.x >= 0 && box.x + box.width <= 360).toBeTruthy();
        }
        await dialog.getByRole("button", { name: "Add download" }).click();
        await expect(dialog).toBeHidden();
        expect(requested).toEqual({ url: URL, playlist_id: playlistId, split: { replace_in_playlist: true, same_artist: false } });
      } finally {
        await page.request.delete(`/api/v1/playlists/${playlistId}`, { headers });
      }
    });
  });
}
