import { expect, test, type Page } from "@playwright/test";
import { findAlbum, login, titleFromRowLabel, unique, waitForLibrary } from "./helpers";

async function addRowToPlaylist(page: Page, rowIndex: number, playlistName: string): Promise<string> {
  const row = page.getByRole("list", { name: "Tracks" }).getByTestId("track-row").nth(rowIndex);
  const title = titleFromRowLabel(await row.getAttribute("aria-label"));
  await row.getByRole("button", { name: `More actions for ${title}` }).click();
  await page.getByRole("menuitem", { name: "Add to playlist" }).click();
  const added = page.waitForResponse((r) => /\/playlists\/[^/]+\/tracks$/.test(r.url()) && r.request().method() === "POST");
  await page.getByRole("menuitem", { name: playlistName }).click();
  expect((await added).ok()).toBeTruthy();
  return title;
}

function entryTitles(page: Page) {
  return page
    .getByTestId("playlist-entries")
    .getByTestId("track-row")
    .evaluateAll((rows) => rows.map((r) => (r.getAttribute("aria-label") ?? "").split(" by ")[0]));
}

test.describe("playlists", () => {
  test("creates a playlist, adds two tracks, reorders them and exports it", async ({ page }) => {
    await login(page);
    const tracks = await waitForLibrary(page.request, 2);
    test.skip(tracks < 2, "Needs at least two tracks. Set E2E_LIBRARY_PATH when running the setup project.");
    const album = await findAlbum(page.request, 2);
    test.skip(!album, "Needs an album with at least two tracks.");

    // Create from the sidebar.
    const name = unique("E2E mix");
    await page.getByTestId("library-sidebar").getByRole("button", { name: "Create or add to Your Library" }).click();
    await page.getByRole("menuitem", { name: "Create playlist", exact: true }).click();
    const dialog = page.getByRole("dialog", { name: "New playlist" });
    await dialog.getByRole("textbox", { name: "Name" }).fill(name);
    await dialog.getByRole("button", { name: "Create playlist" }).click();
    await expect(page).toHaveURL(/\/playlists\/[0-9a-f-]+$/);
    const playlistUrl = page.url();
    await expect(page.getByTestId("playlist-title")).toHaveText(name);
    await expect(page.getByText("This playlist is empty")).toBeVisible();
    await expect(page.getByTestId("sidebar-playlists")).toContainText(name);

    // Add two tracks from an album.
    await page.goto(`/albums/${album!.id}`);
    const first = await addRowToPlaylist(page, 0, name);
    const second = await addRowToPlaylist(page, 1, name);

    await page.goto(playlistUrl);
    await expect(page.getByTestId("playlist-entries").getByTestId("track-row")).toHaveCount(2);
    expect(await entryTitles(page)).toEqual([first, second]);

    // Reorder with the keyboard (Alt+↓ on the first row); the order persists.
    const reordered = page.waitForResponse((r) => r.url().endsWith("/order") && r.request().method() === "PATCH");
    const firstRow = page.getByTestId("playlist-entries").getByTestId("track-row").first();
    await firstRow.focus();
    await page.keyboard.press("Alt+ArrowDown");
    expect((await reordered).ok()).toBeTruthy();
    expect(await entryTitles(page)).toEqual([second, first]);
    await page.reload();
    await expect(page.getByTestId("playlist-entries").getByTestId("track-row")).toHaveCount(2);
    expect(await entryTitles(page)).toEqual([second, first]);

    // Export as M3U8.
    await page.getByRole("button", { name: "Export" }).click();
    const download = page.waitForEvent("download");
    await page.getByTestId("export-m3u8").click();
    expect((await download).suggestedFilename()).toMatch(/\.m3u8?$/);

    // Clean up.
    await page.getByRole("button", { name: `More actions for ${name}` }).click();
    await page.getByRole("menuitem", { name: "Delete" }).click();
    await page.getByRole("alertdialog").getByRole("button", { name: "Delete playlist" }).click();
    await expect(page).toHaveURL(/\/library\?tab=playlists$/);
    await expect(page.getByTestId("sidebar-playlists")).not.toContainText(name);
  });
});
