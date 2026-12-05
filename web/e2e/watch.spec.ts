import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page } from "@playwright/test";
import { login, waitForLibrary } from "./helpers";

/**
 * Phase 37 (Sonara Watch) foundation: the Watch center's frame, its entry in the account menu, the person's Watch
 * preferences, and the Watch panel on artist and album pages once its parts work. Only the person's own preferences
 * are written, and put back. Each area's builder extends this as its pages are listed.
 */

const TAGS = ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"];

async function noSeriousViolations(page: Page, include: string) {
  await page.waitForTimeout(300);
  const result = await new AxeBuilder({ page }).withTags(TAGS).include(include).analyze();
  const blocking = result.violations.filter((v) => v.impact === "serious" || v.impact === "critical");
  expect(blocking.map((v) => `${v.id}: ${v.help}`)).toEqual([]);
}

test.describe("Sonara Watch", () => {
  test.beforeEach(async ({ page }) => {
    await login(page);
  });

  test("the account menu opens the Watch center, which lists only pages that work", async ({ page }) => {
    await page.goto("/");
    await page.getByTestId("user-menu-trigger").click();
    await page.getByRole("menuitem", { name: "Watch" }).click();
    await expect(page).toHaveURL(/\/watch$/);
    await expect(page.getByTestId("watch-shell")).toBeVisible();
    await expect(page.getByRole("heading", { level: 1, name: "Watch" })).toBeVisible();
    // Each section appears once its builder marks it built; the engine's Provider status is one of them.
    const nav = page.getByRole("navigation", { name: "Watch" });
    await expect(nav).toBeVisible();
    await expect(nav.getByRole("link", { name: "Provider status" })).toBeVisible();
    await expect(page.getByText("No Watch pages are available yet")).toHaveCount(0);
    await noSeriousViolations(page, '[data-testid="watch-shell"]');
  });

  test("preferences round-trip, and the API refuses without a session", async ({ page, playwright }) => {
    const before = await page.request.get("/api/v1/watch/preferences");
    expect(before.status()).toBe(200);
    const prefs = (await before.json()) as { reminders: boolean };
    const changed = await page.request.put("/api/v1/watch/preferences", { data: { reminders: !prefs.reminders } });
    expect(changed.status()).toBe(200);
    expect(((await changed.json()) as { reminders: boolean }).reminders).toBe(!prefs.reminders);
    await page.request.put("/api/v1/watch/preferences", { data: { reminders: prefs.reminders } });
    const anonymous = await playwright.request.newContext({ baseURL: new URL(page.url()).origin });
    expect((await anonymous.get("/api/v1/watch/preferences")).status()).toBe(401);
    await anonymous.dispose();
  });

  test("artist and album pages show the Watch panel once a part of it works", async ({ page }) => {
    await waitForLibrary(page.request, 1);
    const albums = (await (await page.request.get("/api/v1/albums?limit=1")).json()) as { items: { id: string; artist?: { id: string } | null }[] };
    test.skip(albums.items.length === 0, "Needs an album on the stack.");
    await page.goto(`/albums/${albums.items[0].id}`);
    await expect(page.getByRole("heading", { level: 1 })).toBeVisible();
    await expect(page.getByTestId("release-watch")).toBeVisible();
    const artist = albums.items[0].artist?.id;
    test.skip(!artist, "Needs an album with an artist.");
    await page.goto(`/artists/${artist}`);
    await expect(page.getByRole("heading", { level: 1 })).toBeVisible();
    await expect(page.getByTestId("artist-watch")).toBeVisible();
  });
});
