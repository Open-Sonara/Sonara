import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page } from "@playwright/test";
import { login, waitForLibrary } from "./helpers";

/**
 * Phase 36 (Sonara Quality) foundation: the Quality center's frame, its entry in the account menu, the durable job
 * list, and the track page's Quality section showing only parts that work. Nothing is written. Each area's builder
 * extends this as its pages are listed.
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
    // Each section appears once its builder marks it built; the Backup manager (QL) is one.
    await expect(page.getByText("No Quality pages are available yet")).toHaveCount(0);
    await expect(page.getByRole("navigation", { name: "Quality" }).getByRole("link", { name: "Backup manager" })).toBeVisible();
    await expect(page.getByTestId("quality-pages").getByRole("link", { name: "Backup manager" })).toBeVisible();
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

  test("a track page's Quality section shows only the parts that work, such as the recording's files", async ({ page }) => {
    await waitForLibrary(page.request, 1);
    const tracks = (await (await page.request.get("/api/v1/tracks?limit=1")).json()) as { items: { id: string }[] };
    test.skip(tracks.items.length === 0, "Needs a track on the stack.");
    await page.goto(`/tracks/${tracks.items[0].id}`);
    await expect(page.getByRole("heading", { level: 1 })).toBeVisible();
    const section = page.getByTestId("track-quality");
    await expect(section.getByRole("heading", { level: 3, name: "Assets and backups" })).toBeVisible();
    await expect(section.getByTestId("quality-asset").first()).toBeVisible();
  });
});
