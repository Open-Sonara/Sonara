import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page, type Route } from "@playwright/test";
import { login, unique } from "./helpers";

/**
 * Phase 35: download a whole album into a playlist and split it into tracks. The composed stack can't download from
 * a source or run the worker, so the download and the compilation import it starts are answered with page.route;
 * the playlist is real and deleted afterwards. Runs at desktop and phone (360 px) widths, with axe. Nothing depends
 * on what other specs leave behind.
 */

const TAGS = ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"];
const JOB_ID = "01900000-0000-7000-8000-0000000a1b01";
const IMPORT_ID = "01900000-0000-7000-8000-0000000a1b02";
const TRACK_ID = "01900000-0000-7000-8000-0000000a1b03";
const URL = "https://www.youtube.com/watch?v=e2eSplitAlb";
const REVIEW = "Its chapters come from timestamps in the description, which may be start times or track lengths.";

async function csrf(page: Page): Promise<string> {
  return (await page.context().cookies()).find((c) => c.name === "sonara_csrf")?.value ?? "";
}

async function noSeriousViolations(page: Page, include: string) {
  await page.waitForTimeout(300);
  const result = await new AxeBuilder({ page }).withTags(TAGS).include(include).analyze();
  const blocking = result.violations.filter((v) => v.impact === "serious" || v.impact === "critical");
  expect(blocking.map((v) => `${v.id}: ${v.help}`)).toEqual([]);
}

function download(playlistId: string, split: Record<string, unknown>, state = "completed") {
  const now = new Date().toISOString();
  return {
    id: JOB_ID, state, failure_kind: null, provider: "youtube", source_id: "e2eSplitAlb", source_url: URL,
    title: "Night Album (Full Album)", artist: "Nova Lines", uploader: "Nova Lines", duration_s: 2400, priority: 0,
    progress: state === "completed" ? 1 : null, bytes_done: null, bytes_total: null, speed_bps: null, eta_s: null,
    attempts: 1, max_attempts: 4, next_attempt_at: null, message: null,
    result_track_id: state === "completed" ? TRACK_ID : null, import_entry_id: null, target_playlist_id: playlistId,
    split: { replace_in_playlist: true, same_artist: true, import_id: null, message: null, ...split },
    created_at: now, started_at: now, finished_at: state === "completed" ? now : null,
  };
}

function compilation(playlistId: string, status: "draft" | "processing") {
  const chapter = (n: number, title: string, start: number, end: number) => ({
    id: `01900000-0000-7000-8000-0000000c0${n}00`, position: n, start_ms: start, end_ms: end, title, artist: null,
    album: null, excluded: false, uncertain: false, status: "pending", track_id: null, error: null,
  });
  return {
    id: IMPORT_ID, name: "Night Album (Full Album)", album: "Night Album (Full Album)", album_artist: "Nova Lines",
    same_artist: true, chapter_origin: "description", mode: status === "processing" ? "virtual" : null, status,
    options: status === "draft" ? { download_job_id: JOB_ID, replace_in_playlists: [playlistId], create_playlist: false, review: REVIEW }
      : { download_job_id: JOB_ID, replace_in_playlists: [playlistId], create_playlist: false },
    playlist_id: null, report: {}, error: null,
    source: {
      kind: "url", track_id: TRACK_ID, url: URL, provider: "youtube", download_job_id: JOB_ID,
      title: "Night Album (Full Album)", duration_ms: 2_400_000, status: "ready", error: null, stream_url: null,
      has: { chapters: false, cue: false, description: true }, description: "0:00 Opening\n12:00 Middle\n25:00 Closing",
      removable: true,
    },
    chapters: [chapter(1, "Opening", 0, 720_000), chapter(2, "Middle", 720_000, 1_500_000), chapter(3, "Closing", 1_500_000, 2_400_000)],
    created_at: new Date().toISOString(), started_at: null, finished_at: null,
  };
}

const json = (route: Route, body: unknown, status = 200) => route.fulfill({ status, json: body });

for (const width of [1280, 360]) {
  test.describe(`download into a playlist and split it (${width}px)`, () => {
    test.use({ viewport: { width, height: width === 360 ? 780 : 900 } });

    test("asks for the split with the download, then reviews the tracks into the playlist", async ({ page }) => {
      test.setTimeout(120_000);
      await login(page);
      const headers = { "X-CSRF-Token": await csrf(page) };
      const name = unique("E2E album playlist");
      const made = await page.request.post("/api/v1/playlists", { data: { name }, headers });
      expect(made.ok()).toBeTruthy();
      const playlistId = ((await made.json()) as { id: string }).id;
      let requested: Record<string, unknown> | null = null;
      let processed: Record<string, unknown> | null = null;
      try {
        // The download is answered here; once asked, the list shows it waiting for review.
        await page.route(/\/api\/v1\/downloads(\?.*)?$/, async (route) => {
          if (route.request().method() === "POST") {
            requested = route.request().postDataJSON() as Record<string, unknown>;
            return json(route, download(playlistId, { state: "waiting" }, "queued"), 201);
          }
          const items = requested ? [download(playlistId, { state: "review", import_id: IMPORT_ID, message: REVIEW })] : [];
          return json(route, { items, counts: requested ? { completed: 1 } : {}, paused: false });
        });
        await page.route(`**/api/v1/compilations/${IMPORT_ID}`, (route) => json(route, compilation(playlistId, processed ? "processing" : "draft")));
        await page.route(`**/api/v1/compilations/${IMPORT_ID}/playlists`, (route) =>
          json(route, { items: [{ id: playlistId, name, kind: "custom", owned: true, entries: 1, replaceable: true, reason: null, suggested: true }] }),
        );
        await page.route(`**/api/v1/compilations/${IMPORT_ID}/process`, async (route) => {
          processed = route.request().postDataJSON() as Record<string, unknown>;
          return json(route, compilation(playlistId, "processing"), 202);
        });

        await page.goto("/downloads");
        await page.getByRole("button", { name: "Add download" }).first().click();
        const dialog = page.getByRole("dialog", { name: "Add a download" });
        await dialog.getByRole("textbox", { name: "Video link" }).fill(URL);
        await dialog.getByRole("combobox", { name: /Add to playlist/ }).click();
        await page.getByRole("option", { name }).click();
        const split = dialog.getByRole("switch", { name: "It’s a whole album or mix: split it into tracks" });
        await expect(split).not.toBeChecked();
        await split.click();
        await expect(dialog.getByRole("switch", { name: "The tracks take its place in the playlist" })).toBeChecked();
        await dialog.getByRole("switch", { name: "Every song is by the same artist" }).click();
        await expect(dialog).toContainText("anything else waits for you to check it");
        await noSeriousViolations(page, "[role=dialog]");
        if (width === 360) {
          const box = await dialog.boundingBox();
          expect(box && box.x >= 0 && box.x + box.width <= 360).toBeTruthy();
        }
        await dialog.getByRole("button", { name: "Add download" }).click();
        await expect(dialog).toBeHidden();
        expect(requested).toEqual({ url: URL, playlist_id: playlistId, split: { replace_in_playlist: true, same_artist: true } });

        // The chapters came from the description: nothing was cut, and the row links to the review.
        const row = page.getByTestId("download-row").filter({ hasText: "Night Album (Full Album)" });
        await expect(row.getByTestId("download-split-state")).toContainText("Review the tracks to split.");
        await row.getByRole("link", { name: "Review the tracks" }).click();
        await expect(page).toHaveURL(new RegExp(`/compilations/${IMPORT_ID}$`));
        await expect(page.getByTestId("split-review")).toContainText(REVIEW);
        await noSeriousViolations(page, "[data-testid=compilation-editor]");

        // Make the tracks: they take the album's place in the playlist, with no extra playlist.
        await page.getByTestId("process-button").click();
        const processDialog = page.getByTestId("process-dialog");
        const place = processDialog.getByRole("checkbox", { name: new RegExp(name) });
        await expect(place).toBeChecked();
        await expect(processDialog.getByRole("switch", { name: "Make a playlist" })).not.toBeChecked();
        await noSeriousViolations(page, "[data-testid=process-dialog]");
        await processDialog.getByRole("radio", { name: /^Virtual tracks/ }).click(); // whatever the server's default
        await processDialog.getByRole("button", { name: "Make virtual tracks" }).click();
        await expect(processDialog).toBeHidden();
        expect(processed).toMatchObject({ mode: "virtual", original: "keep", create_playlist: false, replace_in_playlists: [playlistId] });
      } finally {
        await page.unrouteAll({ behavior: "ignoreErrors" });
        await page.request.delete(`/api/v1/playlists/${playlistId}`, { headers });
      }
    });
  });
}
