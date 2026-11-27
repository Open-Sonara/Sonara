import { expect, test, type Page } from "@playwright/test";
import { login, waitForLibrary } from "./helpers";

interface TrackSummary {
  id: string;
  title: string;
  album: { id: string; title: string } | null;
}

async function api<T>(page: Page, path: string): Promise<T> {
  const response = await page.request.get(`/api/v1${path}`);
  expect(response.ok(), `GET ${path}`).toBeTruthy();
  return (await response.json()) as T;
}

/** The last track by title on the biggest album (the same one the metadata spec uses and restores). */
async function pickTrack(page: Page): Promise<TrackSummary | null> {
  const albums = await api<{ items: { id: string; track_count: number }[] }>(page, "/albums?sort=title&limit=100");
  const album = [...albums.items].sort((a, b) => b.track_count - a.track_count)[0];
  if (!album) return null;
  const tracks = await api<{ items: TrackSummary[] }>(page, `/tracks?album_id=${album.id}&sort=title&limit=100`);
  return tracks.items.at(-1) ?? null;
}

async function trackMenu(page: Page, title: string) {
  const row = page.getByTestId("track-row").filter({ hasText: title }).first();
  await row.getByRole("button", { name: `More actions for ${title}` }).click();
}

test.describe("enrichment, analysis, moods and review", () => {
  test.beforeEach(async ({ page }) => {
    await login(page);
    const tracks = await waitForLibrary(page.request, 1);
    test.skip(tracks < 1, "Needs a library. Set E2E_LIBRARY_PATH when running the setup project.");
  });

  test("shows tool status, review counts and the duplicates page", async ({ page }) => {
    // Settings → Audio analysis reflects whether FFmpeg (and fpcalc) exist where the server runs.
    const analysis = await api<{ ffmpeg_available: boolean; fpcalc_available?: boolean }>(page, "/metadata/analysis");
    await page.goto("/settings/analysis");
    const status = page.getByTestId("analysis-status");
    await expect(status).toBeVisible();
    await expect(status.getByTestId("tool-ffmpeg")).toContainText(analysis.ffmpeg_available ? "available" : "not installed");
    if (analysis.fpcalc_available !== undefined) {
      await expect(status.getByTestId("tool-chromaprint")).toContainText(analysis.fpcalc_available ? "available" : "not installed");
    }
    await expect(status).toContainText("Not available in this build");

    // The review dashboard shows the server's counts and an empty state where nothing waits.
    const counts = await api<{ enrichment: number; genres: number; moods: number; unknown_language: number }>(page, "/metadata/review");
    await page.goto("/review");
    await expect(page.getByRole("heading", { level: 1, name: "Review" })).toBeVisible();
    for (const [id, n] of [
      ["enrichment", counts.enrichment],
      ["genres", counts.genres],
      ["moods", counts.moods],
      ["languages", counts.unknown_language],
    ] as const) {
      await expect(page.getByTestId(`review-${id}-count`)).toHaveText(n.toLocaleString("en-US"));
      if (n === 0) await expect(page.getByTestId(`review-${id}`).getByTestId("review-empty")).toBeVisible();
    }

    // Duplicates: the e2e files have none; scanning starts in the background without an error.
    const duplicates = await api<{ total: number }>(page, "/library/duplicates?status=open&limit=1");
    await expect(page.getByTestId("review-duplicates-count")).toHaveText(String(duplicates.total));
    await page.goto("/library/duplicates");
    await expect(page.getByRole("heading", { level: 1, name: "Duplicates" })).toBeVisible();
    if (duplicates.total === 0) await expect(page.getByText("No duplicates found")).toBeVisible();
    const scan = page.waitForResponse((r) => r.url().endsWith("/library/duplicates/scan") && r.request().method() === "POST");
    await page.getByRole("button", { name: "Scan for duplicates" }).click();
    expect((await scan).status()).toBe(202);
    await expect(page.getByText(/Scanning for duplicates in the background/)).toBeVisible();
  });

  test("sets a mood and a language in the editor and finds the track under them", async ({ page }) => {
    const track = await pickTrack(page);
    test.skip(!track || !track.album, "Needs a track on an album.");
    const startedAt = Date.now();
    const moods = await api<{ moods: { id: string; name: string }[] }>(page, "/moods");
    const happy = moods.moods.find((m) => m.name === "Happy");
    expect(happy).toBeTruthy();

    try {
      await page.goto(`/albums/${track!.album!.id}`);

      // Audio analysis is available from the track menu (nothing analyzed without FFmpeg).
      await trackMenu(page, track!.title);
      await page.getByRole("menuitem", { name: "Audio analysis" }).click();
      const analysisDialog = page.getByTestId("analysis-dialog");
      await expect(analysisDialog.getByTestId("analysis-panel")).toBeVisible();
      await page.keyboard.press("Escape");
      await expect(analysisDialog).toBeHidden();

      await trackMenu(page, track!.title);
      await page.getByRole("menuitem", { name: "Edit details…" }).click();
      const editor = page.getByTestId("track-editor");
      await expect(editor.getByLabel("Title", { exact: true })).toBeVisible();

      // The MusicBrainz tab renders the lookup state (no network calls are made here).
      await editor.getByRole("tab", { name: "MusicBrainz" }).click();
      await expect(editor.getByTestId("enrichment-status-label")).toBeVisible();
      await expect(editor.getByRole("button", { name: /Look up now/ })).toBeVisible();
      await expect(editor.getByText("locked fields are never changed")).toBeVisible();

      // Set a mood and a language.
      await editor.getByRole("tab", { name: "Details" }).click();
      await editor.getByRole("button", { name: "Add moods" }).click();
      await page.getByRole("option", { name: /^Happy/ }).click();
      await page.keyboard.press("Escape");
      await expect(editor.getByRole("list", { name: "Selected moods" })).toContainText("Happy");
      const languageInput = editor.getByPlaceholder(/Language code/);
      await languageInput.fill("fr");
      await languageInput.press("Enter");
      await expect(editor.getByRole("list", { name: "Selected languages" })).toContainText("French");
      await editor.getByRole("button", { name: "Save" }).click();
      await expect(editor).toBeHidden();

      // The track appears under the mood and the language.
      await page.goto(`/moods/${happy!.id}`);
      await expect(page.getByTestId("browse-title")).toHaveText("Happy");
      await expect(page.getByRole("list", { name: "Tracks" }).getByTestId("track-row").filter({ hasText: track!.title })).toBeVisible();
      await page.goto("/languages/fr");
      await expect(page.getByTestId("browse-title")).toHaveText("French");
      await expect(page.getByRole("list", { name: "Tracks" }).getByTestId("track-row").filter({ hasText: track!.title })).toBeVisible();

      // Both show up on the browse overview.
      await page.goto("/genres");
      await expect(page.getByTestId("language-tile").filter({ hasText: "French" })).toBeVisible();
    } finally {
      // Undo this test's edits to the track so the library is as before.
      const csrf = (await page.context().cookies()).find((c) => c.name === "sonara_csrf")?.value ?? "";
      const changes = await api<{ items: { id: string; undoable: boolean; action: string; created_at: string }[] }>(
        page,
        `/metadata/changes?entity_type=track&entity_id=${track!.id}&limit=20`,
      );
      for (const change of changes.items) {
        if (change.undoable && change.action === "edit" && Date.parse(change.created_at) >= startedAt - 60_000) {
          await page.request.post(`/api/v1/metadata/changes/${change.id}/undo`, { headers: { "X-CSRF-Token": csrf } });
        }
      }
    }
    const after = await api<{ items: unknown[] }>(page, "/tracks?language=fr&limit=5");
    expect(after.items).toHaveLength(0);
  });
});
