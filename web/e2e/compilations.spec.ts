import { expect, test, type Page } from "@playwright/test";
import { login } from "./helpers";

/**
 * Phase 20: the compilation importer and virtual tracks. A smoke track becomes three chapters (one excluded) and
 * two virtual tracks; the parts play from their offsets. The import, its virtual tracks and its playlist are
 * removed afterwards. Split isn't tested here: the stack has no FFmpeg.
 */

async function csrf(page: Page): Promise<string> {
  return (await page.context().cookies()).find((c) => c.name === "sonara_csrf")?.value ?? "";
}

test.describe("compilations", () => {
  test("a tracklist, edited and saved, becomes virtual tracks and a playlist that play their spans", async ({ page }) => {
    test.setTimeout(150_000);
    await login(page);
    const headers = { "X-CSRF-Token": await csrf(page) };
    const { items } = (await (await page.request.get("/api/v1/tracks?limit=200&sort=title")).json()) as { items: { id: string; title: string; duration_ms: number; segment: unknown }[] };
    const source = items.filter((t) => !t.segment && t.duration_ms >= 30_000).sort((a, b) => b.duration_ms - a.duration_ms)[0];
    test.skip(!source, "needs a track of at least 30 s");
    const before = ((await (await page.request.get("/api/v1/compilations")).json()) as { items: { id: string }[] }).items.map((i) => i.id);
    let importId: string | null = null;
    let playlistId: string | null = null;
    try {
      // Start from a library track.
      await page.goto("/compilations");
      await page.getByTestId("new-compilation-button").click();
      const dialog = page.getByTestId("new-compilation");
      await dialog.getByLabel("Search your library").fill(source.title);
      await dialog.getByRole("button", { name: `Use ${source.title}` }).click();
      await expect(page).toHaveURL(/\/compilations\/[0-9a-f-]+$/);
      importId = page.url().split("/").pop()!;
      const editor = page.getByTestId("compilation-editor");
      await expect(editor).toContainText("Draft");

      // Paste a tracklist.
      await page.getByLabel("Tracklist, CUE sheet or JSON chapters").fill("0:00 First part\n0:11 Second part\n0:22 Third part");
      await page.getByRole("button", { name: "Use this tracklist" }).click();
      const rows = page.getByTestId("chapter-row");
      await expect(rows).toHaveCount(3);
      await expect(page.getByTestId("timeline-segment")).toHaveCount(3);

      // Keyboard on the timeline: the shared marker moves both chapters, and back.
      const marker = page.getByRole("slider", { name: /Boundary between chapter 1 “First part” and chapter 2 “Second part”/ });
      await marker.focus();
      await page.keyboard.press("ArrowRight");
      await expect(page.getByLabel("Chapter 2 start")).toHaveValue("0:12");
      await expect(page.getByLabel("Chapter 1 end")).toHaveValue("0:12");
      await page.keyboard.press("Shift+ArrowLeft");
      await expect(page.getByLabel("Chapter 2 start")).toHaveValue("0:11.9");
      await page.getByLabel("Chapter 2 start").fill("0:11");
      await page.getByLabel("Chapter 2 start").press("Enter");
      await expect(page.getByLabel("Chapter 1 end")).toHaveValue("0:11.9");
      await page.getByLabel("Chapter 1 end").fill("0:11");
      await page.getByLabel("Chapter 1 end").press("Enter");

      // Edit a title, exclude the short last part.
      await page.getByLabel("Chapter 1 title").fill("First (edited)");
      await page.getByLabel("Exclude chapter 3").check();
      await expect(page.getByTestId("timeline-segment").nth(2)).toHaveAttribute("data-excluded", "true");
      await expect(page.getByTestId("process-block")).toContainText("Save the chapters first.");

      // Unsaved changes: leaving asks first.
      page.once("dialog", (d) => void d.dismiss());
      await page.locator("a[href=\"/\"]").first().click();
      await expect(page).toHaveURL(new RegExp(`/compilations/${importId}$`));

      await page.getByTestId("save-chapters").click();
      await expect(page.getByText("Chapters saved.")).toBeVisible();
      await expect(page.getByLabel("Chapter 1 title")).toHaveValue("First (edited)");

      // Process as virtual tracks (the default).
      await page.getByTestId("process-button").click();
      const processDialog = page.getByTestId("process-dialog");
      await expect(processDialog.getByRole("radio", { name: /^Virtual tracks/ })).toBeChecked();
      await expect(processDialog.getByRole("radio", { name: /^Remove it/ })).toBeDisabled();
      await processDialog.getByRole("button", { name: "Make virtual tracks" }).click();
      const report = page.getByTestId("compilation-report");
      await expect(report).toBeVisible({ timeout: 60_000 });
      await expect(report).toContainText("Done");
      await expect(report.getByText("Made").locator("..")).toContainText("2");
      await expect(report.getByText("Excluded").locator("..")).toContainText("1");
      const detail = (await (await page.request.get(`/api/v1/compilations/${importId}`)).json()) as { playlist_id: string; chapters: { track_id: string | null; title: string }[] };
      playlistId = detail.playlist_id;
      const second = detail.chapters.find((c) => c.title === "Second part")!;

      // The playlist exists with both parts.
      await report.getByTestId("report-playlist").click();
      await expect(page).toHaveURL(new RegExp(`/playlists/${playlistId}$`));
      await expect(page.getByTestId("track-row").filter({ hasText: "First (edited)" })).toBeVisible();
      await expect(page.getByTestId("track-row").filter({ hasText: "Second part" })).toBeVisible();

      // A part plays the original from its start offset, and shows its own length.
      const partRow = page.getByTestId("track-row").filter({ hasText: "Second part" });
      await partRow.hover();
      await partRow.getByRole("button", { name: "Play Second part" }).click();
      await expect(page.getByTestId("player-bar")).toContainText("Second part");
      await expect
        .poll(
          () =>
            page.evaluate((id) => {
              const deck = [...document.querySelectorAll<HTMLAudioElement>("[data-testid=audio-deck]")].find((a) => a.src.includes(`/tracks/${id}/stream`));
              return deck ? deck.currentTime : -1;
            }, source.id),
          { timeout: 15_000 },
        )
        .toBeGreaterThanOrEqual(10.9);
      // Pause first: the part is only 11 seconds long, and once it ends the player moves on to the next track.
      const pause = page.getByTestId("player-bar").getByRole("button", { name: "Pause" });
      if (await pause.isVisible()) await pause.click();
      await expect(page.getByTestId("player-bar")).toContainText("Second part");
      await expect(page.getByTestId("player-bar")).toContainText("0:11");

      // The part's page names the original and its span.
      await page.goto(`/tracks/${second.track_id}`);
      await expect(page.getByTestId("segment-of")).toContainText(source.title);
      await expect(page.getByTestId("segment-of")).toContainText("0:11–0:22");

      // Delete from the list, with its virtual tracks.
      await page.goto("/compilations");
      const row = page.getByTestId("compilation-row").filter({ hasText: source.title }).first();
      await expect(row).toContainText("Completed");
      await row.getByRole("button", { name: /Delete/ }).click();
      await page.getByTestId("delete-compilation").getByLabel(/Also remove its virtual tracks/).check();
      await page.getByTestId("delete-compilation").getByRole("button", { name: "Delete import" }).click();
      await expect(page.getByText("Import deleted.")).toBeVisible();
      expect((await page.request.get(`/api/v1/tracks/${second.track_id}`)).status()).toBe(404);
      importId = null;
    } finally {
      const now = ((await (await page.request.get("/api/v1/compilations")).json()) as { items: { id: string; playlist_id: string | null }[] }).items;
      for (const i of now.filter((x) => !before.includes(x.id))) {
        if (i.playlist_id) playlistId = playlistId ?? i.playlist_id;
        await page.request.delete(`/api/v1/compilations/${i.id}?remove_virtual_tracks=true`, { headers });
      }
      if (importId) await page.request.delete(`/api/v1/compilations/${importId}?remove_virtual_tracks=true`, { headers });
      if (playlistId) await page.request.delete(`/api/v1/playlists/${playlistId}`, { headers });
    }
  });

  test("an album tracklist with lengths, uncertain boundaries, and who the songs are by", async ({ page }) => {
    await login(page);
    const headers = { "X-CSRF-Token": await csrf(page) };
    const { items } = (await (await page.request.get("/api/v1/tracks?limit=200&sort=title")).json()) as { items: { id: string; duration_ms: number; segment: unknown }[] };
    const source = items.filter((t) => !t.segment && t.duration_ms >= 30_000)[0];
    test.skip(!source, "needs a track of at least 30 s");
    const created = await page.request.post("/api/v1/compilations", { data: { track_id: source.id }, headers });
    expect(created.status()).toBe(201);
    const importId = ((await created.json()) as { id: string }).id;
    try {
      await page.goto(`/compilations/${importId}`);
      // "1. Title 0:10" lines: the times don't increase, so they are lengths.
      await page.getByLabel("Tracklist, CUE sheet or JSON chapters").fill("1. Intro 0:12\n2. Middle 0:10");
      await page.getByRole("button", { name: "Use this tracklist" }).click();
      await expect(page.getByTestId("chapter-row")).toHaveCount(2);
      await expect(page.getByTestId("chapter-messages")).toContainText("track lengths");
      await expect(page.getByLabel("Chapter 2 start")).toHaveValue("0:12");
      await expect(page.getByTestId("chapter-row").first()).toContainText("Uncertain");
      // Chosen explicitly, the same lines are start times.
      await page.getByLabel("Tracklist, CUE sheet or JSON chapters").fill("1. Intro 0:12\n2. Middle 0:20");
      await page.getByLabel("The times are").click();
      await page.getByRole("option", { name: "Start times" }).click();
      await page.getByRole("button", { name: "Use this tracklist" }).click();
      await expect(page.getByLabel("Chapter 1 start")).toHaveValue("0:12");
      // Songs without an artist are only the album artist's when that's ticked.
      const same = page.getByLabel("Every song is by the album artist");
      await expect(same).not.toBeChecked();
      // Transition detection is offered; the stack has no FFmpeg, which it says.
      await page.getByLabel("Changes in the sound").check();
      const options = (await (await page.request.get("/api/v1/compilations/options")).json()) as { ffmpeg: boolean };
      if (!options.ffmpeg) await expect(page.getByTestId("detect-needs-ffmpeg")).toBeVisible();
      else await expect(page.getByRole("button", { name: "Find transitions" })).toBeVisible();
    } finally {
      await page.request.delete(`/api/v1/compilations/${importId}`, { headers });
    }
  });
});
