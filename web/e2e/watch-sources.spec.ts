import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page } from "@playwright/test";
import { login, unique } from "./helpers";

/**
 * Phase 37 (Sonara Watch), sources and targets: watch a composition for new versions and save a discovery search from
 * the Watch center, see each listed with its filters, and stop watching (archived, nothing removed). Each test creates
 * what it needs (a composition through the API) and removes it again; nothing here asks a music service.
 */

const TAGS = ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"];

async function csrf(page: Page): Promise<string> {
  return (await page.context().cookies()).find((c) => c.name === "sonara_csrf")?.value ?? "";
}

async function noSeriousViolations(page: Page, include: string) {
  await page.waitForTimeout(300);
  const result = await new AxeBuilder({ page }).withTags(TAGS).include(include).analyze();
  const blocking = result.violations.filter((v) => v.impact === "serious" || v.impact === "critical");
  expect(blocking.map((v) => `${v.id}: ${v.help}`)).toEqual([]);
}

interface Kind {
  kind: string;
  module_type: string | null;
  available: boolean;
  reason: string | null;
}

async function kind(page: Page, name: string): Promise<Kind | undefined> {
  const kinds = (await (await page.request.get("/api/v1/watch/target-kinds")).json()) as { items: Kind[] };
  return kinds.items.find((k) => k.kind === name && !k.module_type);
}

test.describe("Sonara Watch sources", () => {
  test.beforeEach(async ({ page }) => {
    await login(page);
  });

  test("watch a composition for new versions, then stop watching it", async ({ page }) => {
    const composition = await kind(page, "composition");
    test.skip(!composition?.available, composition?.reason ?? "Compositions can't be watched on this stack.");
    const headers = { "X-CSRF-Token": await csrf(page) };
    const title = unique("E2E Moon");
    const created = await page.request.post("/api/v1/compositions", { data: { title, original_artist: "E2E Original Artist" }, headers });
    expect(created.status(), await created.text()).toBe(201);
    const compositionId = ((await created.json()) as { id: string }).id;
    let targetId: string | null = null;
    try {
      await page.goto("/watch/compositions");
      await expect(page.getByRole("navigation", { name: "Watch" }).getByRole("link", { name: "Monitored compositions" })).toHaveAttribute("aria-current", "page");
      await page.getByRole("button", { name: "Watch a composition" }).click();
      const form = page.getByTestId("watch-composition-form");
      await expect(form).toBeVisible();
      await form.getByLabel("Composition", { exact: true }).fill(title);
      await form.getByRole("radio", { name: new RegExp(title) }).click();
      await form.getByTestId("watch-version-types").getByLabel("Remixes", { exact: true }).click(); // one fewer than the defaults
      await noSeriousViolations(page, '[data-testid="watch-composition-form"]');
      const saved = page.waitForResponse((r) => r.url().endsWith("/api/v1/watch/targets") && r.request().method() === "POST");
      await form.getByRole("button", { name: "Watch", exact: true }).click();
      const response = await saved;
      expect(response.status(), await response.text()).toBe(201);
      targetId = ((await response.json()) as { id: string }).id;
      const row = page.getByTestId("watch-target").filter({ hasText: `${title} (E2E Original Artist)` });
      await expect(row).toBeVisible();
      await expect(row).toContainText("Covers");
      await expect(row).not.toContainText("Remixes");
      await expect(row).toContainText("Not checked yet");
      await row.getByRole("button", { name: "Matches", exact: true }).click();
      await expect(row.getByText(/^Nothing found yet\./)).toBeVisible();
      await row.getByRole("button", { name: `Stop watching ${title} (E2E Original Artist)` }).click();
      await page.getByRole("alertdialog").getByRole("button", { name: "Stop watching" }).click();
      await expect(row).toHaveCount(0);
      const archived = (await (await page.request.get(`/api/v1/watch/targets/${targetId}`)).json()) as { state: string };
      expect(archived.state).toBe("archived");
    } finally {
      if (targetId) await page.request.delete(`/api/v1/watch/targets/${targetId}`, { headers });
      await page.request.delete(`/api/v1/compositions/${compositionId}`, { headers });
    }
  });

  test("save a discovery search, refused until something narrows it", async ({ page }) => {
    const search = await kind(page, "search");
    test.skip(!search?.available, search?.reason ?? "Discovery searches aren't available on this stack.");
    const headers = { "X-CSRF-Token": await csrf(page) };
    const genre = unique("e2e-genre").toLowerCase();
    let targetId: string | null = null;
    try {
      await page.goto("/watch/searches");
      await page.getByRole("button", { name: "New search" }).click();
      const form = page.getByTestId("watch-search-form");
      await form.getByLabel(/^From/).fill("2026");
      await form.getByRole("button", { name: "Save search" }).click();
      await expect(form.getByText(/a search without one would crawl the whole catalog/)).toBeVisible();
      await form.getByLabel(/^Genre/).fill(genre);
      await noSeriousViolations(page, '[data-testid="watch-search-form"]');
      const saved = page.waitForResponse((r) => r.url().endsWith("/api/v1/watch/targets") && r.request().method() === "POST");
      await form.getByRole("button", { name: "Save search" }).click();
      const response = await saved;
      expect(response.status(), await response.text()).toBe(201);
      targetId = ((await response.json()) as { id: string }).id;
      const row = page.getByTestId("watch-target").filter({ hasText: genre });
      await expect(row).toBeVisible();
      await expect(row).toContainText("date from: 2026");
      await expect(page.getByTestId("watch-usage-search")).toContainText(/\d+ of \d+ searches/);
      // the same search again is the same target, not a second one
      const again = await page.request.post("/api/v1/watch/targets", { data: { kind: "search", filters: { genre, date_from: "2026" } }, headers });
      expect(((await again.json()) as { id: string }).id).toBe(targetId);
      await noSeriousViolations(page, '[data-testid="watch-search-page"]');
      await row.getByRole("button", { name: /^Stop watching/ }).click();
      await page.getByRole("alertdialog").getByRole("button", { name: "Stop watching" }).click();
      await expect(row).toHaveCount(0);
    } finally {
      if (targetId) await page.request.delete(`/api/v1/watch/targets/${targetId}`, { headers });
    }
  });
});
