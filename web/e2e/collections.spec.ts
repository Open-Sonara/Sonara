import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page } from "@playwright/test";
import { login, unique } from "./helpers";

/**
 * Phase 35 (Sonara Collections) foundation: the collection core against the real server — create through the UI,
 * edit, pause and resume, archive and restore, delete (the definition only), at desktop and phone widths, with axe.
 * Each test deletes what it made; nothing depends on other specs.
 */

const TAGS = ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"];

async function csrf(page: Page): Promise<string> {
  return (await page.context().cookies()).find((c) => c.name === "sonara_csrf")?.value ?? "";
}

async function removeCollection(page: Page, id: string | null) {
  if (id) await page.request.delete(`/api/v1/collections/${id}`, { headers: { "X-CSRF-Token": await csrf(page) } });
}

async function noSeriousViolations(page: Page, include: string) {
  await page.waitForTimeout(300);
  const result = await new AxeBuilder({ page }).withTags(TAGS).include(include).analyze();
  const blocking = result.violations.filter((v) => v.impact === "serious" || v.impact === "critical");
  expect(blocking.map((v) => `${v.id}: ${v.help}`)).toEqual([]);
}

test.describe("Sonara Collections", () => {
  test.beforeEach(async ({ page }) => {
    await login(page);
  });

  test("create → edit → pause and resume → archive and restore → delete keeps music", async ({ page }) => {
    const name = unique("E2E collection");
    let id: string | null = null;
    try {
      // The center opens on its overview (B5); My collections is one of its sections.
      await page.goto("/collections");
      await expect(page.getByTestId("collections-overview")).toBeVisible();
      await page.getByRole("navigation", { name: "Collections" }).getByRole("link", { name: "My collections" }).click();
      await expect(page).toHaveURL(/\/collections\/mine$/);
      await expect(page.getByTestId("collections-shell")).toBeVisible();
      await expect(page.getByRole("navigation", { name: "Collections" }).getByRole("link", { name: "My collections" })).toHaveAttribute("aria-current", "page");
      await noSeriousViolations(page, '[data-testid="collections-shell"]');

      await page.getByTestId("collection-new").first().click();
      const form = page.getByTestId("collection-form");
      await form.getByLabel("Name").fill(name);
      await form.getByLabel("Recording set").check();
      await form.getByLabel(/Description/).fill("Made by the end-to-end tests");
      await noSeriousViolations(page, '[data-testid="collection-form"]');
      const created = page.waitForResponse((r) => r.url().endsWith("/api/v1/collections") && r.request().method() === "POST");
      await form.getByRole("button", { name: "Create collection" }).click();
      const body = (await (await created).json()) as { id: string; kind: string; stats: { completion: number | null } };
      id = body.id;
      expect(body.kind).toBe("recording_set");
      await expect(page).toHaveURL(new RegExp(`/collections/${id}$`));

      // The collection's page: nothing eligible yet is "not applicable", never 100 %.
      await expect(page.getByTestId("collection-title")).toHaveText(name);
      await expect(page.getByTestId("collection-fact-completion")).toHaveText("Not applicable");
      await expect(page.getByTestId("collection-fact-kind")).toHaveText("Recording set");
      await noSeriousViolations(page, '[data-testid="collection-detail"]');

      // Edit
      await page.getByTestId("collection-edit").click();
      await page.getByTestId("collection-form").getByLabel("Name").fill(`${name} (edited)`);
      await page.getByTestId("collection-form").getByRole("button", { name: "Save" }).click();
      await expect(page.getByTestId("collection-title")).toHaveText(`${name} (edited)`);

      // Pause, resume, archive, restore
      await page.getByTestId("collection-pause").click();
      await expect(page.getByTestId("collection-fact-state")).toHaveText("Paused");
      await page.getByTestId("collection-resume").click();
      await expect(page.getByTestId("collection-fact-state")).toHaveText("Active");
      await page.getByTestId("collection-archive").click();
      await expect(page.getByTestId("collection-fact-state")).toHaveText("Archived");
      await expect(page.getByTestId("collection-edit")).toHaveCount(0);
      await page.goto("/collections/mine");
      await expect(page.getByTestId("collection-row").filter({ hasText: name })).toHaveCount(0);
      await page.getByTestId("collections-state").click();
      await page.getByRole("option", { name: "Archived" }).click();
      await page.getByTestId("collection-row").filter({ hasText: name }).getByRole("link").click();
      await page.getByTestId("collection-restore").click();
      await expect(page.getByTestId("collection-fact-state")).toHaveText("Active");

      // Delete: the definition only
      await page.getByTestId("collection-delete").click();
      await expect(page.getByRole("alertdialog")).toContainText("Your recordings, playlists, favorites and listening history stay");
      const deleted = page.waitForResponse((r) => r.url().endsWith(`/api/v1/collections/${id}`) && r.request().method() === "DELETE");
      await page.getByRole("button", { name: "Delete collection" }).click();
      const result = (await (await deleted).json()) as { media_removed: number };
      expect(result.media_removed).toBe(0);
      await expect(page).toHaveURL(/\/collections\/mine$/);
      expect((await page.request.get(`/api/v1/collections/${id}`)).status()).toBe(404);
      id = null;
    } finally {
      await removeCollection(page, id);
    }
  });

  test("works at phone width", async ({ page }) => {
    await page.setViewportSize({ width: 360, height: 760 });
    const name = unique("E2E phone");
    const created = await page.request.post("/api/v1/collections", { data: { kind: "custom", name }, headers: { "X-CSRF-Token": await csrf(page) } });
    expect(created.status()).toBe(201);
    const id = ((await created.json()) as { id: string }).id;
    try {
      await page.goto("/collections/mine");
      const row = page.getByTestId("collection-row").filter({ hasText: name });
      await expect(row).toBeVisible();
      // nothing wider than the screen
      const overflow = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
      expect(overflow).toBeLessThanOrEqual(1);
      await row.getByRole("link").click();
      await expect(page.getByTestId("collection-title")).toHaveText(name);
      const box = await page.getByTestId("collection-delete").boundingBox();
      expect(box && box.height).toBeGreaterThanOrEqual(24);
      await noSeriousViolations(page, '[data-testid="collection-detail"]');
    } finally {
      await removeCollection(page, id);
    }
  });
});
