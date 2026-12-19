import { expect, test, type Page } from "@playwright/test";
import { closeSidePanel, findAlbum, login } from "./helpers";

interface TrackSummary {
  id: string;
  title: string;
}

interface LyricsPayload {
  status: string;
  source: string | null;
  offset_ms: number;
}

/** Five lines, three seconds apart (the test tracks are about 19 s long). */
const LRC = ["First test line", "Second test line", "Third test line", "Fourth test line", "Fifth test line"]
  .map((text, i) => `[00:${String(i * 3).padStart(2, "0")}.00]${text}`)
  .join("\n");

async function csrf(page: Page): Promise<string> {
  return (await page.context().cookies()).find((c) => c.name === "sonara_csrf")?.value ?? "";
}

async function lyricsOf(page: Page, trackId: string): Promise<LyricsPayload> {
  return (await (await page.request.get(`/api/v1/tracks/${trackId}/lyrics`)).json()) as LyricsPayload;
}

async function openLyrics(page: Page) {
  const toggle = page.getByTestId("player-lyrics-toggle");
  if ((await toggle.getAttribute("aria-pressed")) !== "true") await toggle.click();
  const panel = page.getByTestId("lyrics-panel");
  await expect(panel).toBeVisible();
  return panel;
}

async function pauseIfPlaying(page: Page) {
  const button = page.getByTestId("player-bar").getByTestId("player-play-pause");
  if ((await button.getAttribute("aria-label")) === "Pause") await button.click();
  await expect(button).toHaveAttribute("aria-label", "Play");
}

test.describe("lyrics", () => {
  test("synced lyrics light up with playback; editors seek, shift and reset them, with LRCLIB off", async ({ page }) => {
    await login(page);
    const headers = { "X-CSRF-Token": await csrf(page) };
    const album = await findAlbum(page.request, 2);
    test.skip(!album, "Needs an album with two tracks. Set E2E_LIBRARY_PATH when running the setup project.");

    // No network: LRCLIB stays off for the whole test and is restored afterwards.
    const original = await (await page.request.get("/api/v1/settings/lyrics")).json();
    expect((await page.request.put("/api/v1/settings/lyrics", { data: { ...original, lrclib_enabled: false }, headers })).ok()).toBeTruthy();
    let edited: string | null = null;
    try {
      const tracks = ((await (await page.request.get(`/api/v1/tracks?album_id=${album!.id}&sort=title&limit=100`)).json()) as { items: TrackSummary[] }).items;
      let bare: TrackSummary | null = null;
      for (const track of tracks) {
        if ((await lyricsOf(page, track.id)).status !== "found") {
          bare = track;
          break;
        }
      }
      const target = tracks.find((t) => t.id !== bare?.id)!;
      const lookups: string[] = [];
      page.on("request", (r) => {
        if (r.url().includes("/lyrics/fetch")) lookups.push(r.url());
      });

      // A track without lyrics says so honestly and never asks LRCLIB.
      if (bare) {
        await page.goto(`/albums/${album!.id}`);
        await page.getByTestId("track-row").filter({ hasText: bare.title }).first().dblclick();
        await expect(page.getByTestId("player-bar").getByTestId("now-playing")).toContainText(bare.title);
        const panel = await openLyrics(page);
        await expect(panel).toHaveAttribute("data-view", "disabled");
        await expect(panel).toContainText("No lyrics stored");
        await expect(panel.getByRole("button", { name: "Look up again" })).toHaveCount(0);
        expect(lookups).toEqual([]);
      }

      // An editor saves synced lyrics.
      const saved = await page.request.put(`/api/v1/tracks/${target.id}/lyrics`, { data: { lrc: LRC }, headers });
      expect(saved.ok()).toBeTruthy();
      edited = target.id;

      await page.goto(`/albums/${album!.id}`);
      await page.getByTestId("track-row").filter({ hasText: target.title }).first().dblclick();
      const bar = page.getByTestId("player-bar");
      await expect(bar.getByTestId("now-playing")).toContainText(target.title);
      const panel = await openLyrics(page);
      await expect(panel).toHaveAttribute("data-view", "synced");
      const lines = panel.getByTestId("synced-lyrics").getByRole("button");
      await expect(lines).toHaveCount(5);
      await expect(panel).toContainText("Edited");

      // Clicking a line seeks there and lights it.
      await pauseIfPlaying(page);
      await lines.nth(2).click();
      await expect(lines.nth(2)).toHaveAttribute("aria-current", "true");
      await expect(bar.getByRole("slider", { name: "Seek" })).toHaveAttribute("aria-valuetext", /^0:06 of /);

      // While it plays, the highlight moves on by itself.
      await bar.getByTestId("player-play-pause").click();
      await expect(lines.nth(3)).toHaveAttribute("aria-current", "true", { timeout: 10_000 });
      await pauseIfPlaying(page);

      // The offset shifts every line: at 12.05 s, +0.1 s puts the fourth line back.
      await lines.nth(4).click();
      await expect(lines.nth(4)).toHaveAttribute("aria-current", "true");
      await panel.getByRole("button", { name: "Show lines 0.1 s later" }).click();
      await expect(panel.getByTestId("lyrics-offset")).toContainText("Lines 0.1 s later");
      await expect(lines.nth(3)).toHaveAttribute("aria-current", "true");
      await expect.poll(async () => (await lyricsOf(page, target.id)).offset_ms).toBe(100);
      await panel.getByRole("button", { name: "Show lines 0.1 s earlier" }).click();
      await expect(panel.getByTestId("lyrics-offset")).toContainText("In sync");
      await expect(lines.nth(4)).toHaveAttribute("aria-current", "true");
      await expect.poll(async () => (await lyricsOf(page, target.id)).offset_ms).toBe(0);

      // Reset to file forgets the hand edit.
      await panel.getByRole("button", { name: "Reset to file" }).click();
      await page.getByRole("alertdialog").getByRole("button", { name: "Reset", exact: true }).click();
      await expect(panel).not.toHaveAttribute("data-view", "synced");
      expect((await lyricsOf(page, target.id)).source).not.toBe("user");
      edited = null;
      expect(lookups).toEqual([]);
    } finally {
      if (edited) await page.request.delete(`/api/v1/tracks/${edited}/lyrics`, { headers });
      await page.request.put("/api/v1/settings/lyrics", { data: original, headers });
      await closeSidePanel(page);
    }
  });
});
