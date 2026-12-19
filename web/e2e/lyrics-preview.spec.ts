import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page } from "@playwright/test";
import { closeSidePanel, findAlbum, login } from "./helpers";

/**
 * Phase 32a: changing a track's lyrics. The candidates come from `page.route` (the stack has no LRCLIB to ask): the
 * stored hand edit and an LRCLIB record timed a second late. Picking the record previews it against the song, the
 * timing is nudged, and confirming sends the candidate and the offset. Then the stored lyrics are confirmed with a
 * new offset through the real server.
 */

interface TrackSummary {
  id: string;
  title: string;
}

interface LyricsPayload {
  status: string;
  source: string | null;
  offset_ms: number;
  locked: boolean;
  lines: { time_ms: number; text: string; words: unknown[] }[];
  plain: string | null;
  lrc: string | null;
}

const TEXTS = ["First test line", "Second test line", "Third test line", "Fourth test line", "Fifth test line"];
/** Five lines, three seconds apart (the test tracks are about 19 s long). */
const LRC = TEXTS.map((text, i) => `[00:${String(i * 3).padStart(2, "0")}.00]${text}`).join("\n");
/** The same lines a second late, as LRCLIB might have them for another recording. */
const LATE = TEXTS.map((text, i) => ({ time_ms: i * 3000 + 1000, text, words: [] }));

async function csrf(page: Page): Promise<string> {
  return (await page.context().cookies()).find((c) => c.name === "sonara_csrf")?.value ?? "";
}

async function lyricsOf(page: Page, trackId: string): Promise<LyricsPayload> {
  return (await (await page.request.get(`/api/v1/tracks/${trackId}/lyrics`)).json()) as LyricsPayload;
}

async function pauseIfPlaying(page: Page) {
  const button = page.getByTestId("player-bar").getByTestId("player-play-pause");
  if ((await button.getAttribute("aria-label")) === "Pause") await button.click();
  await expect(button).toHaveAttribute("aria-label", "Play");
}

test.describe("changing lyrics", () => {
  test("pick lyrics, preview them against the song, nudge the timing and confirm", async ({ page }) => {
    await login(page);
    const headers = { "X-CSRF-Token": await csrf(page) };
    const album = await findAlbum(page.request, 1);
    test.skip(!album, "Needs an album. Set E2E_LIBRARY_PATH when running the setup project.");

    // No network: LRCLIB stays off for the whole test and is restored afterwards.
    const original = await (await page.request.get("/api/v1/settings/lyrics")).json();
    expect((await page.request.put("/api/v1/settings/lyrics", { data: { ...original, lrclib_enabled: false }, headers })).ok()).toBeTruthy();
    let edited: string | null = null;
    try {
      const tracks = ((await (await page.request.get(`/api/v1/tracks?album_id=${album!.id}&sort=title&limit=100`)).json()) as { items: TrackSummary[] }).items;
      const target = tracks[0];
      expect((await page.request.put(`/api/v1/tracks/${target.id}/lyrics`, { data: { lrc: LRC }, headers })).ok()).toBeTruthy();
      edited = target.id;
      const stored = await lyricsOf(page, target.id);
      const base = { provider_id: null, title: null, artist: null, album: null, duration_ms: null, duration_match: null, signature: false, synced: true, word_synced: false, instrumental: false, offset_ms: 0, locked: false };
      const current = { ...base, id: "current", source: "user", current: true, kind: "synced", lines: stored.lines, plain: stored.plain, lrc: stored.lrc, locked: true };
      const record = {
        ...base,
        id: "lrclib:9001",
        source: "lrclib",
        current: false,
        provider_id: "9001",
        title: target.title,
        artist: "Test Artist",
        album: album!.title,
        duration_ms: 19_000,
        duration_match: true,
        signature: true,
        kind: "synced",
        lines: LATE,
        plain: TEXTS.join("\n"),
        lrc: LATE.map((l) => `[00:${String(l.time_ms / 1000).padStart(2, "0")}.00]${l.text}`).join("\n"),
      };
      await page.route(`**/api/v1/tracks/${target.id}/lyrics/candidates*`, (route) =>
        route.fulfill({ json: { track_id: target.id, duration_ms: 19_000, items: [current, record], lrclib: "ok", lrclib_error: null } }),
      );
      let chosen: unknown = null;
      await page.route(`**/api/v1/tracks/${target.id}/lyrics/choose`, async (route) => {
        chosen = route.request().postDataJSON();
        await route.fulfill({ json: { ...stored, source: "lrclib", lines: LATE, lrc: record.lrc, offset_ms: -1000, locked: true, lookup: "not_needed", share: "disabled", share_reason: null, can_report: false } });
      });

      await page.goto(`/albums/${album!.id}`);
      await page.getByTestId("track-row").filter({ hasText: target.title }).first().dblclick();
      const bar = page.getByTestId("player-bar");
      await expect(bar.getByTestId("now-playing")).toContainText(target.title);
      await pauseIfPlaying(page);
      const toggle = page.getByTestId("player-lyrics-toggle");
      if ((await toggle.getAttribute("aria-pressed")) !== "true") await toggle.click();
      const panel = page.getByTestId("lyrics-panel");
      await expect(panel).toHaveAttribute("data-view", "synced");

      // The chooser lists the candidates without changing anything.
      await panel.getByTestId("lyrics-change-open").click();
      const chooser = page.getByTestId("lyrics-chooser");
      const cards = chooser.getByTestId("lyrics-candidate");
      await expect(cards).toHaveCount(2);
      await expect(cards.nth(0)).toContainText("In use now");
      await expect(cards.nth(1)).toContainText("Exact match");
      await expect(cards.nth(1)).toContainText("Matches the song’s length");
      const axe = await new AxeBuilder({ page }).withTags(["wcag2a", "wcag2aa", "wcag21aa", "wcag22aa"]).include("[data-testid='lyrics-chooser']").analyze();
      expect(axe.violations.filter((v) => v.impact === "serious" || v.impact === "critical")).toEqual([]);

      // Picking the record previews it in the panel, following the song; the stored lyrics stay as they were.
      await cards.nth(1).click();
      await expect(chooser).toHaveCount(0);
      await expect(panel).toHaveAttribute("data-view", "preview");
      const preview = panel.getByTestId("lyrics-preview");
      await expect(preview).toContainText("Preview");
      await expect(preview.getByTestId("lyrics-preview-offset")).toHaveText("As timed");
      const lines = panel.getByTestId("synced-lyrics").getByRole("button");
      await expect(lines).toHaveCount(5);
      // At 4.05 s the second line (timed 4 s here) is lit; a second earlier puts the third line (7 s → 6 s) at 6.05 s.
      await lines.nth(1).click();
      await expect(lines.nth(1)).toHaveAttribute("aria-current", "true");
      await preview.getByRole("button", { name: "Show lines 1 s earlier" }).click();
      await expect(preview.getByTestId("lyrics-preview-offset")).toHaveText("Lines 1 s earlier");
      await expect(lines.nth(1)).toHaveAttribute("aria-current", "true"); // 4.05 s is still within line 2 (3 s–6 s)
      await lines.nth(2).click();
      await expect(bar.getByRole("slider", { name: "Seek" })).toHaveAttribute("aria-valuetext", /^0:06 of /);
      await expect(lines.nth(2)).toHaveAttribute("aria-current", "true");
      // Keys nudge too: ] is 0.1 s later, [ back.
      await page.keyboard.press("BracketRight");
      await expect(preview.getByTestId("lyrics-preview-offset")).toHaveText("Lines 0.9 s earlier");
      await page.keyboard.press("BracketLeft");
      await expect(preview.getByTestId("lyrics-preview-offset")).toHaveText("Lines 1 s earlier");
      expect((await lyricsOf(page, target.id)).source).toBe("user");

      // Confirming says what changes, then sends the candidate with the offset.
      await preview.getByTestId("lyrics-preview-use").click();
      const confirm = page.getByRole("alertdialog");
      await expect(confirm).toContainText("Replaces the lyrics edited by hand.");
      await expect(confirm).toContainText("Timing: lines 1 s earlier.");
      await confirm.getByRole("button", { name: "Use these lyrics" }).click();
      await expect.poll(() => chosen).toEqual({ candidate: "lrclib:9001", offset_ms: -1000 });
      await expect(panel).toHaveAttribute("data-view", "synced");
      await expect(panel).toContainText("From LRCLIB · Chosen");

      // The stored lyrics with a new offset, through the real server.
      await page.unroute(`**/api/v1/tracks/${target.id}/lyrics/choose`);
      await panel.getByTestId("lyrics-change-open").click();
      await chooser.getByTestId("lyrics-candidate").nth(0).click();
      await preview.getByRole("button", { name: "Show lines 0.1 s later" }).click();
      await preview.getByTestId("lyrics-preview-use").click();
      await expect(confirm).toContainText("keeps them with this timing");
      await confirm.getByRole("button", { name: "Use these lyrics" }).click();
      await expect.poll(async () => (await lyricsOf(page, target.id)).offset_ms).toBe(100);
      const kept = await lyricsOf(page, target.id);
      expect([kept.source, kept.locked, kept.lrc]).toEqual(["user", true, stored.lrc]);
    } finally {
      if (edited) await page.request.delete(`/api/v1/tracks/${edited}/lyrics`, { headers });
      await page.request.put("/api/v1/settings/lyrics", { data: original, headers });
      await closeSidePanel(page);
    }
  });
});
