import { expect, test } from "@playwright/test";
import { login } from "./helpers";

test.describe("mobile layout (390px)", () => {
  test("shows the bottom tab bar and mini-player instead of the sidebar", async ({ page }) => {
    await login(page);

    const tabBar = page.getByTestId("mobile-tab-bar");
    await expect(tabBar).toBeVisible();
    for (const label of ["Home", "Search", "Library", "Playlists", "Profile"]) {
      await expect(tabBar.getByRole("link", { name: new RegExp(`^${label}`) })).toBeVisible();
    }
    await expect(page.getByTestId("mini-player")).toBeVisible();
    await expect(page.getByTestId("mini-player")).toContainText("Nothing playing");
    await expect(page.getByTestId("player-bar")).toBeHidden();
    await expect(page.getByRole("complementary").filter({ has: page.getByRole("navigation", { name: "Main" }) })).toBeHidden();

    // No horizontal scrolling at 390px.
    const overflow = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
    expect(overflow).toBeLessThanOrEqual(0);

    // Unavailable tabs lead to an honest page, not a fake one.
    await tabBar.getByRole("link", { name: /^Search/ }).click();
    await expect(page.getByRole("heading", { name: "Search isn’t available yet" })).toBeVisible();
    await expect(page.getByText("Arrives in Phase 2", { exact: true })).toBeVisible();

    await tabBar.getByRole("link", { name: /^Profile/ }).click();
    await expect(page).toHaveURL(/\/settings\/profile$/);
    const settingsOverflow = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
    expect(settingsOverflow).toBeLessThanOrEqual(0);
  });
});
