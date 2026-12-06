import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page, type Route } from "@playwright/test";
import { login } from "./helpers";

/**
 * Phase 38 (Sonara Migration), MP: the Exports page. A real JSON export of the administrator's playlists runs on the
 * stack's worker (`migrate` queue) and becomes downloadable; the failed and in-progress states are mocked with
 * page.route. The server id card is checked for administrators. Writes one export, deleted at the end.
 */

const TAGS = ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"];

async function noSeriousViolations(page: Page, include: string) {
  await page.waitForTimeout(300);
  const result = await new AxeBuilder({ page }).withTags(TAGS).include(include).analyze();
  const blocking = result.violations.filter((v) => v.impact === "serious" || v.impact === "critical");
  expect(blocking.map((v) => `${v.id}: ${v.help}`)).toEqual([]);
}

function exportView(id: string, overrides: Record<string, unknown> = {}) {
  return {
    id,
    owner_id: "someone",
    job_id: null,
    scope: "personal",
    format: "csv",
    categories: ["history"],
    options: {},
    state: "failed",
    filename: null,
    size_bytes: null,
    sha256: null,
    counts: {},
    error: "The export stopped: the disk is full.",
    created_at: "2026-12-06T10:00:00Z",
    finished_at: "2026-12-06T10:01:00Z",
    expires_at: null,
    downloadable: false,
    ...overrides,
  };
}

test.describe("Sonara Migration: exports", () => {
  test.beforeEach(async ({ page }) => {
    await login(page);
  });

  test("an export of your playlists becomes downloadable", async ({ page }) => {
    await page.goto("/migration/exports");
    // exact: the page also has the h2 "Your exports" (its list), and other links may mention exports
    await expect(page.getByRole("heading", { name: "Exports", level: 2, exact: true })).toBeVisible();
    await expect(page.getByRole("navigation", { name: "Migration center" }).getByRole("link", { name: "Exports", exact: true })).toHaveAttribute("aria-current", "page");
    await noSeriousViolations(page, "[data-testid=migration-exports]");

    await expect(page.getByTestId("migration-instance-id")).not.toBeEmpty();

    await page.getByRole("radio", { name: "JSON" }).click();
    await page.getByRole("checkbox", { name: "Playlists", exact: true }).click();
    const created = page.waitForResponse((r) => r.url().endsWith("/api/v1/migration/exports") && r.request().method() === "POST");
    await page.getByRole("button", { name: "Start export" }).click();
    const response = await created;
    expect(response.status()).toBe(202);
    const { id } = (await response.json()) as { id: string };

    // this export's row by its download link, whatever exports earlier runs left
    const row = page.getByTestId("migration-export").filter({ has: page.locator(`a[href="/api/v1/migration/exports/${id}/download"]`) });
    await expect(row.getByRole("link", { name: /Download/ })).toBeVisible({ timeout: 90_000 });
    await expect(row).toContainText("JSON");
    const file = await page.request.get(`/api/v1/migration/exports/${id}/download`);
    expect(file.status()).toBe(200);
    const document = (await file.json()) as { format: string; scope: string; categories: Record<string, unknown[]> };
    expect(document.format).toBe("sonara-export");
    expect(document.scope).toBe("personal");
    expect(Object.keys(document.categories)).toEqual(["playlists"]);
    expect(JSON.stringify(document)).not.toMatch(/password|secret|token/i);

    await row.getByRole("button", { name: /Delete/ }).click();
    await page.getByRole("alertdialog").getByRole("button", { name: "Delete" }).click();
    await expect(row).toHaveCount(0);
  });

  test("failed exports say why and can't be downloaded", async ({ page }) => {
    await page.route("**/api/v1/migration/exports?*", (route: Route) =>
      route.fulfill({ json: { items: [exportView("e2e-failed"), exportView("e2e-running", { state: "running", error: null, format: "bundle" })] } }),
    );
    await page.goto("/migration/exports");
    const rows = page.getByTestId("migration-export");
    await expect(rows).toHaveCount(2);
    await expect(rows.nth(0)).toContainText("The export stopped: the disk is full.");
    await expect(rows.nth(0).getByRole("link")).toHaveCount(0);
    await expect(rows.nth(0)).toContainText("Someone else’s");
    await expect(rows.nth(1).getByRole("button", { name: /Cancel/ })).toBeVisible();
    await noSeriousViolations(page, "[data-testid=migration-exports]");
  });
});
