import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page } from "@playwright/test";
import { login, waitForLibrary } from "./helpers";

/**
 * Phase 36 (Sonara Quality): the Quality center's frame, its entry in the account menu, the durable job list, and a
 * track page's Quality section (the history and Compare assets always work). Nothing is written. Each area's builder
 * extends this as its pages are listed; `quality-experience.spec.ts` covers the Overview, a comparison and an export.
 */

const TAGS = ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"];

async function noSeriousViolations(page: Page, include: string) {
  await page.waitForTimeout(300);
  const result = await new AxeBuilder({ page }).withTags(TAGS).include(include).analyze();
  const blocking = result.violations.filter((v) => v.impact === "serious" || v.impact === "critical");
  expect(blocking.map((v) => `${v.id}: ${v.help}`)).toEqual([]);
}

test.describe("Sonara Quality", () => {
  test.beforeEach(async ({ page }) => {
    await login(page);
  });

  test("the account menu opens the Quality center, which lists only pages that work", async ({ page }) => {
    await page.goto("/");
    await page.getByTestId("user-menu-trigger").click();
    await page.getByRole("menuitem", { name: "Quality" }).click();
    await expect(page).toHaveURL(/\/quality$/);
    await expect(page.getByTestId("quality-shell")).toBeVisible();
    await expect(page.getByRole("heading", { level: 1, name: "Quality" })).toBeVisible();
    // Only built sections are listed (each appears once its builder marks it built).
    const nav = page.getByRole("navigation", { name: "Quality" });
    await expect(nav.getByRole("link", { name: "Overview" })).toHaveAttribute("aria-current", "page");
    for (const name of ["Upgrade history", "Quality profiles", "Settings", "Audio health", "Available upgrades", "Quality watchlist", "Storage optimization", "Backup manager"]) {
      await expect(nav.getByRole("link", { name })).toBeVisible();
    }
    await expect(page.getByText("No Quality pages are available yet")).toHaveCount(0);
    await expect(page.getByTestId("quality-overview")).toBeVisible();
    await expect(page.getByTestId("quality-metrics")).toBeVisible();
    await noSeriousViolations(page, '[data-testid="quality-shell"]');
  });

  test("the job list answers with a page, and the API refuses without a session", async ({ page, playwright }) => {
    const response = await page.request.get("/api/v1/quality/jobs?limit=5");
    expect(response.status()).toBe(200);
    const body = (await response.json()) as { items: unknown[]; next_cursor: string | null };
    expect(Array.isArray(body.items)).toBe(true);
    const anonymous = await playwright.request.newContext({ baseURL: new URL(page.url()).origin });
    expect((await anonymous.get("/api/v1/quality/jobs")).status()).toBe(401);
    await anonymous.dispose();
  });

  test("a track page's Quality section shows only the parts that work", async ({ page }) => {
    await waitForLibrary(page.request, 1);
    const tracks = (await (await page.request.get("/api/v1/tracks?limit=1")).json()) as { items: { id: string }[] };
    test.skip(tracks.items.length === 0, "Needs a track on the stack.");
    await page.goto(`/tracks/${tracks.items[0].id}`);
    await expect(page.getByRole("heading", { level: 1 })).toBeVisible();
    const section = page.getByTestId("track-quality");
    await expect(section).toBeVisible();
    for (const heading of ["Quality profile", "Technical quality", "Upgrades", "Assets and backups", "Storage and playback", "History"]) {
      await expect(section.getByRole("heading", { level: 3, name: heading })).toBeVisible();
    }
    await expect(section.getByTestId("track-quality-profile")).toBeVisible();
    await expect(section.getByTestId("quality-asset").first()).toBeVisible();
    await expect(section.getByRole("link", { name: /^Compare the assets of / })).toHaveAttribute("href", `/quality/compare?track=${tracks.items[0].id}`);
  });
});
