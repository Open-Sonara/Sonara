import { expect, test } from "@playwright/test";
import { findAlbum, login, titleFromRowLabel, waitForLibrary } from "./helpers";

test.describe("library browsing and playback", () => {
  test.beforeEach(async ({ page }) => {
    await login(page);
    const tracks = await waitForLibrary(page.request, 1);
    test.skip(tracks < 1, "The library has no tracks. Set E2E_LIBRARY_PATH to a folder with music when running the setup project.");
  });

  test("browses to an album, plays a track and likes it", async ({ page }) => {
    const album = await findAlbum(page.request, 1);
    expect(album, "an album should exist").not.toBeNull();

    // Browse: Albums grid → album page.
    await page.goto("/albums");
    await page.getByTestId("album-card").filter({ hasText: album!.title }).first().getByRole("link", { name: album!.title }).click();
    await expect(page).toHaveURL(new RegExp(`/albums/${album!.id}$`));
    await expect(page.getByRole("heading", { level: 1, name: album!.title })).toBeVisible();
    await expect(page.getByTestId("quality-badge")).toBeVisible();

    // Play: double-click the first playable row; the stream answers with 206.
    const row = page.getByRole("list", { name: "Tracks" }).getByTestId("track-row").first();
    const title = titleFromRowLabel(await row.getAttribute("aria-label"));
    // The audio itself, not the player's /stream-info quality lookup.
    const stream = page.waitForResponse((r) => new URL(r.url()).pathname.endsWith("/stream") && r.request().method() === "GET");
    await row.dblclick();
    expect((await stream).status()).toBe(206);
    await expect(page.getByTestId("player-bar").getByTestId("now-playing")).toContainText(title);

    // Like it, then find it in Liked Songs.
    const like = row.getByTestId("like-button");
    if ((await like.getAttribute("aria-pressed")) !== "true") {
      const saved = page.waitForResponse((r) => r.url().includes("/me/favorites/track/") && r.request().method() === "PUT");
      await like.click();
      expect((await saved).ok()).toBeTruthy();
    }
    await expect(like).toHaveAttribute("aria-pressed", "true");
    await page.getByRole("navigation", { name: "Your Library items" }).first().getByRole("link", { name: /^Liked Songs/ }).click();
    await expect(page).toHaveURL(/\/liked$/);
    await expect(page.getByRole("list", { name: "Liked songs" })).toContainText(title);
  });

  test("searches the library", async ({ page }) => {
    const album = await findAlbum(page.request, 1);
    const word = album!.title.split(/\s+/)[0];
    await page.goto("/search");
    await page.getByRole("combobox", { name: "Search your library" }).fill(word);
    await expect(page.getByRole("region", { name: "Albums" })).toContainText(album!.title);
    await expect(page).toHaveURL(new RegExp(`/search\\?q=${encodeURIComponent(word)}`));
  });

  test("a song called exactly what you search for is the top result and the first song", async ({ page }) => {
    await page.goto("/search");
    await page.getByRole("combobox", { name: "Search your library" }).fill("glasshouse");
    const top = page.getByTestId("top-result");
    await expect(top).toHaveAttribute("data-kind", "track");
    await expect(top).toContainText("Glasshouse");
    await expect(top).toContainText("Song ·");
    await expect(top.getByRole("link", { name: "Aurora Fields" })).toBeVisible();
    await expect(page.getByRole("region", { name: "Tracks" }).getByTestId("track-row").first()).toContainText("Glasshouse");
  });
});
