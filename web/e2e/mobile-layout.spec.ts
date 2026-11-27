import { expect, test, type Locator } from "@playwright/test";
import { findAlbum, login } from "./helpers";

test.describe("mobile layout (390px)", () => {
  test("shows the bottom tab bar and mini-player instead of the sidebar", async ({ page }) => {
    await login(page);

    const tabBar = page.getByTestId("mobile-tab-bar");
    await expect(tabBar).toBeVisible();
    for (const label of ["Home", "Search", "Library", "Playlists", "Profile"]) {
      await expect(tabBar.getByRole("link", { name: new RegExp(`^${label}`) })).toBeVisible();
    }
    // The mini-player shows the remembered queue's track, or the empty state.
    const mini = page.getByTestId("mini-player");
    await expect(mini).toBeVisible();
    await expect(mini.getByRole("button", { name: /^(Play|Pause)$/ })).toBeVisible();
    await expect(page.getByTestId("player-bar")).toBeHidden();
    await expect(page.getByRole("complementary").filter({ has: page.getByRole("navigation", { name: "Main" }) })).toBeHidden();

    // No horizontal scrolling at 390px.
    const overflow = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
    expect(overflow).toBeLessThanOrEqual(0);

    await tabBar.getByRole("link", { name: /^Search/ }).click();
    await expect(page.getByRole("combobox", { name: "Search your library" })).toBeVisible();

    await tabBar.getByRole("link", { name: /^Library/ }).click();
    await expect(page.getByRole("heading", { level: 1, name: "Your Library" })).toBeVisible();
    expect(await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth)).toBeLessThanOrEqual(0);

    await tabBar.getByRole("link", { name: /^Profile/ }).click();
    await expect(page).toHaveURL(/\/settings\/profile$/);
    const settingsOverflow = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
    expect(settingsOverflow).toBeLessThanOrEqual(0);
  });

  test("track menus fit on a phone: Add to playlist opens as a dialog and the Rate submenu stays on screen", async ({ page }) => {
    await login(page);
    const album = await findAlbum(page.request, 1);
    test.skip(!album, "Needs an album. Set E2E_LIBRARY_PATH when running the setup project.");
    await page.goto(`/albums/${album!.id}`);
    const row = page.getByTestId("track-row").first();
    const title = ((await row.getAttribute("aria-label")) ?? "").split(" by ")[0];
    const width = page.viewportSize()!.width;
    const onScreen = async (locator: Locator) => {
      const box = await locator.boundingBox();
      expect(box).not.toBeNull();
      expect(box!.x).toBeGreaterThanOrEqual(0);
      expect(box!.x + box!.width).toBeLessThanOrEqual(width);
    };

    await row.getByRole("button", { name: `More actions for ${title}` }).click();
    await page.getByRole("menuitem", { name: "Add to playlist…" }).click();
    const dialog = page.getByTestId("add-to-playlist-dialog");
    await expect(dialog).toBeVisible();
    await onScreen(dialog);
    await page.keyboard.press("Escape");
    await expect(dialog).toBeHidden();

    await row.getByRole("button", { name: `More actions for ${title}` }).click();
    await page.getByRole("menuitem", { name: /^(Rate|Rated)/ }).click();
    const star = page.getByRole("menuitem", { name: "5 stars" });
    await expect(star).toBeVisible();
    await onScreen(star);
    await page.keyboard.press("Escape");
  });
});
