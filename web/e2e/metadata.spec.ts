import { expect, test, type Page } from "@playwright/test";
import { login, unique, waitForLibrary } from "./helpers";

interface TrackSummary {
  id: string;
  title: string;
  album: { id: string; title: string } | null;
  artists: { name: string }[];
}

interface AlbumSummary {
  id: string;
  title: string;
  track_count: number;
}

async function csrf(page: Page): Promise<string> {
  return (await page.context().cookies()).find((c) => c.name === "sonara_csrf")?.value ?? "";
}

/** The track no other spec relies on: the last one by title on the biggest album. */
async function pickTrack(page: Page): Promise<TrackSummary | null> {
  const albums = (await (await page.request.get("/api/v1/albums?sort=title&limit=100")).json()) as { items: AlbumSummary[] };
  const album = [...albums.items].sort((a, b) => b.track_count - a.track_count)[0];
  if (!album) return null;
  const tracks = (await (await page.request.get(`/api/v1/tracks?album_id=${album.id}&sort=title&limit=100`)).json()) as { items: TrackSummary[] };
  return tracks.items.at(-1) ?? null;
}

async function openEditor(page: Page, title: string) {
  const row = page.getByTestId("track-row").filter({ hasText: title }).first();
  await row.getByRole("button", { name: `More actions for ${title}` }).click();
  await page.getByRole("menuitem", { name: "Edit details…" }).click();
  const editor = page.getByTestId("track-editor");
  await expect(editor.getByRole("heading", { name: "Edit details" })).toBeVisible();
  await expect(editor.getByLabel("Title", { exact: true })).toBeVisible();
  return editor;
}

test.describe("metadata editing", () => {
  test.beforeEach(async ({ page }) => {
    await login(page);
    const tracks = await waitForLibrary(page.request, 2);
    test.skip(tracks < 2, "Needs at least two tracks. Set E2E_LIBRARY_PATH when running the setup project.");
  });

  test("creates a genre, assigns it, edits a title with its lock, undoes from history and renames an album", async ({ page }) => {
    const track = await pickTrack(page);
    test.skip(!track || !track.album, "Needs a track on an album.");
    const albumId = track!.album!.id;
    const albumTitle = track!.album!.title;
    const genreName = `E2E Genre ${unique("g").slice(2)}`;
    let genreId: string | null = null;
    const startedAt = Date.now();

    try {
      // 1. Create a genre in Settings → Genres.
      await page.goto("/settings/genres");
      await page.getByRole("button", { name: "New genre" }).click();
      const create = page.getByRole("dialog", { name: "New genre" });
      await create.getByLabel("Name").fill(genreName);
      await create.getByRole("button", { name: "Create genre" }).click();
      await expect(page.getByText(`Created “${genreName}”`)).toBeVisible();
      await page.getByRole("textbox", { name: "Find a genre" }).fill(genreName);
      await expect(page.getByTestId("genre-row").filter({ hasText: genreName })).toBeVisible();
      const genres = (await (await page.request.get("/api/v1/genres")).json()) as { items: { id: string; name: string }[] };
      genreId = genres.items.find((g) => g.name === genreName)?.id ?? null;
      expect(genreId).not.toBeNull();

      // 2. Assign it to a track with the editor (from the album page).
      await page.goto(`/albums/${albumId}`);
      let editor = await openEditor(page, track!.title);
      await editor.getByRole("button", { name: "Add genres" }).click();
      await page.getByRole("textbox", { name: "Search genres" }).fill(genreName);
      await page.getByRole("option", { name: new RegExp(genreName) }).click();
      await page.keyboard.press("Escape");
      await expect(editor.getByRole("list", { name: "Selected genres" })).toContainText(genreName);
      await editor.getByRole("button", { name: "Save" }).click();
      await expect(editor).toBeHidden();
      await expect(page.getByRole("list", { name: "Genres" }).getByRole("link", { name: genreName })).toBeVisible();

      // 3. The track shows under that genre.
      await page.goto(`/genres/${genreId}`);
      await expect(page.getByTestId("browse-title")).toHaveText(genreName);
      await expect(page.getByRole("list", { name: "Tracks" }).getByTestId("track-row").filter({ hasText: track!.title })).toBeVisible();

      // 4. Edit the title: the field becomes locked and shows "Edited".
      const newTitle = `${track!.title} (E2E edit)`;
      editor = await openEditor(page, track!.title);
      const titleField = editor.getByLabel("Title", { exact: true });
      await titleField.fill(newTitle);
      await expect(editor.getByRole("button", { name: "Unlock Title" })).toBeVisible();
      await editor.getByRole("button", { name: "Save" }).click();
      await expect(editor).toBeHidden();
      await expect(page.getByTestId("track-row").filter({ hasText: newTitle })).toBeVisible();
      editor = await openEditor(page, newTitle);
      await expect(editor.getByLabel("Title", { exact: true })).toHaveValue(newTitle);
      const titleRow = editor.locator("div").filter({ has: page.getByLabel("Title", { exact: true }) }).first();
      await expect(titleRow.getByTestId("source-badge").first()).toHaveText("Edited");
      await expect(editor.getByRole("button", { name: "Unlock Title" })).toHaveAttribute("aria-pressed", "true");

      // 5. Undo the title edit from the track's history: the title comes back.
      await editor.getByRole("tab", { name: "History" }).click();
      const history = editor.getByRole("list", { name: "Change history" });
      await expect(history.getByTestId("change-set").first()).toBeVisible();
      await history.getByTestId("change-set").first().getByRole("button", { name: /^Undo/ }).click();
      await expect(page.getByText("Change undone")).toBeVisible();
      await page.keyboard.press("Escape");
      await expect(page.getByTestId("track-row").filter({ hasText: track!.title }).first()).toBeVisible();
      const restored = (await (await page.request.get(`/api/v1/tracks/${track!.id}`)).json()) as TrackSummary;
      expect(restored.title).toBe(track!.title);

      // 6. Rename the album and check its page, then undo the rename from Settings → Metadata.
      const newAlbumTitle = `${albumTitle} (E2E)`;
      await page.goto(`/albums/${albumId}`);
      await page.getByRole("button", { name: "Edit album" }).click();
      const albumEditor = page.getByTestId("album-editor");
      await albumEditor.getByLabel("Title", { exact: true }).fill(newAlbumTitle);
      await albumEditor.getByRole("button", { name: "Save" }).click();
      await expect(albumEditor).toBeHidden();
      await expect(page.getByRole("heading", { level: 1, name: newAlbumTitle })).toBeVisible();

      await page.goto("/settings/metadata");
      await expect(page.getByTestId("precedence-item")).toHaveCount(4);
      const latest = page.getByRole("list", { name: "Change history" }).getByTestId("change-set").first();
      await latest.getByRole("button", { name: "Details" }).click();
      await expect(latest.getByTestId("change-entries")).toContainText(newAlbumTitle);
      await latest.getByRole("button", { name: /^Undo/ }).click();
      await expect(page.getByText("Change undone")).toBeVisible();
      await page.goto(`/albums/${albumId}`);
      await expect(page.getByRole("heading", { level: 1, name: albumTitle, exact: true })).toBeVisible();
    } finally {
      // Leave the library as the other specs expect: undo this spec's remaining edits, then delete the genre.
      // Only this track's and album's edits made during this test are touched.
      const token = await csrf(page);
      for (const [type, id] of [
        ["track", track!.id],
        ["album", albumId],
      ] as const) {
        const changes = (await (await page.request.get(`/api/v1/metadata/changes?entity_type=${type}&entity_id=${id}&limit=50`)).json()) as {
          items: { id: string; undoable: boolean; action: string; created_at: string }[];
        };
        for (const change of changes.items) {
          if (change.undoable && change.action === "edit" && Date.parse(change.created_at) >= startedAt - 60_000) {
            await page.request.post(`/api/v1/metadata/changes/${change.id}/undo`, { headers: { "X-CSRF-Token": token } });
          }
        }
      }
      if (genreId) await page.request.delete(`/api/v1/genres/${genreId}`, { headers: { "X-CSRF-Token": token } });
    }
  });

  test("browses genres, uncategorized tracks and eras", async ({ page }) => {
    await page.goto("/genres");
    await expect(page.getByRole("heading", { level: 1, name: "Genres" })).toBeVisible();
    // The library may tag every track (CI's does): then Uncategorized says so instead of listing tracks.
    const { uncategorized_count: uncategorized } = (await (await page.request.get("/api/v1/genres")).json()) as { uncategorized_count: number };
    await expect(page.getByTestId("uncategorized-tile")).toContainText(`${uncategorized.toLocaleString("en-US")} track`);
    await page.getByTestId("uncategorized-tile").getByRole("link", { name: "Uncategorized" }).click();
    await expect(page.getByTestId("browse-title")).toHaveText("Uncategorized");
    if (uncategorized > 0) await expect(page.getByRole("list", { name: "Tracks" }).getByTestId("track-row").first()).toBeVisible();
    else await expect(page.getByText("Every track has a genre")).toBeVisible();

    await page.goto("/genres");
    const era = page.getByTestId("era-tile").first();
    const eraName = (await era.getByRole("link").textContent())?.trim() ?? "";
    await era.getByRole("link").click();
    await expect(page.getByTestId("browse-title")).toHaveText(eraName);
    await expect(page.getByRole("list", { name: "Tracks" }).getByTestId("track-row").first()).toBeVisible();
  });
});
