import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page } from "@playwright/test";
import { login, unique } from "./helpers";

/**
 * Phase 35 (Sonara Collections, automation and cloud): a collection's cloud replication on its page — replication
 * counted apart from ownership, and a storage manager estimating a replication to a storage location — at desktop
 * and phone widths, with axe. The replication status, the storage locations and the replicate call are mocked (the
 * stack has no cloud location to copy to); the collection is real and deleted afterwards.
 */

const TAGS = ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"];
const LOCATION = "0193a2b4-0000-7000-8000-0000000000aa";

async function csrf(page: Page): Promise<string> {
  return (await page.context().cookies()).find((c) => c.name === "sonara_csrf")?.value ?? "";
}

async function noSeriousViolations(page: Page, include: string) {
  await page.waitForTimeout(300);
  const result = await new AxeBuilder({ page }).withTags(TAGS).include(include).analyze();
  const blocking = result.violations.filter((v) => v.impact === "serious" || v.impact === "critical");
  expect(blocking.map((v) => `${v.id}: ${v.help}`)).toEqual([]);
}

async function withCollection(page: Page, run: (id: string, name: string) => Promise<void>) {
  const name = unique("E2E replication");
  const created = await page.request.post("/api/v1/collections", { data: { kind: "custom", name }, headers: { "X-CSRF-Token": await csrf(page) } });
  expect(created.status()).toBe(201);
  const id = ((await created.json()) as { id: string }).id;
  try {
    await page.route(`**/api/v1/collections/${id}/replication`, (route) =>
      route.fulfill({
        json: {
          owned: 1000,
          replicated: 800,
          cloud: 800,
          percent: 80,
          by_location: [{ location: { id: LOCATION, name: "R2 bucket", tier: "warm", remote: true }, replicated: 800, percent: 80 }],
          jobs: [],
        },
      }),
    );
    await page.route("**/api/v1/storage/locations*", (route) =>
      route.fulfill({
        json: { items: [{ id: LOCATION, name: "R2 bucket", enabled: true, mode: "read_write", tier: "warm", provider: { id: "p", name: "Cloudflare R2", kind: "s3", flavor: "r2" } }] },
      }),
    );
    await page.route(`**/api/v1/collections/${id}/replicate`, (route) =>
      route.fulfill({
        status: 202,
        json: {
          job_id: "0193a2b4-0000-7000-8000-0000000000bb",
          kind: "storage_replication",
          name: `${name} → R2 bucket`,
          state: "estimating",
          items_total: 0,
          items_done: 0,
          bytes_total: 0,
          schedule_at: null,
          created_at: null,
          location_id: LOCATION,
          estimate: null,
          url: "/settings/storage/replications/0193a2b4-0000-7000-8000-0000000000bb",
          starts: "after_review",
        },
      }),
    );
    await run(id, name);
  } finally {
    await page.request.delete(`/api/v1/collections/${id}`, { headers: { "X-CSRF-Token": await csrf(page) } });
  }
}

test.describe("Collection replication", () => {
  test.beforeEach(async ({ page }) => {
    await login(page);
  });

  test("shows replication apart from ownership and estimates a replication", async ({ page }) => {
    await withCollection(page, async (id, name) => {
      await page.goto(`/collections/${id}`);
      await expect(page.getByTestId("collection-title")).toHaveText(name);
      const panel = page.getByTestId("collection-replication");
      await expect(panel.getByRole("heading", { name: "Cloud replication" })).toBeVisible();
      await expect(page.getByTestId("collection-replication-summary")).toHaveText("With a verified copy elsewhere: 800 of 1,000 owned recordings (80 %)");
      await expect(panel.getByText("R2 bucket (cloud): 800 recordings")).toBeVisible();
      // ownership is its own measure: the collection's completion isn't touched by copies
      await expect(page.getByTestId("collection-fact-completion")).toHaveText("Not applicable");
      await noSeriousViolations(page, '[data-testid="collection-replication"]');

      await page.getByTestId("collection-replicate").click();
      const dialog = page.getByTestId("collection-replicate-dialog");
      await expect(dialog.getByRole("heading", { name: `Replicate “${name}”` })).toBeVisible();
      await noSeriousViolations(page, '[data-testid="collection-replicate-dialog"]');
      await dialog.getByRole("combobox", { name: "Storage location" }).click();
      await page.getByRole("option", { name: "R2 bucket (Cloudflare R2)" }).click();
      await dialog.getByRole("checkbox", { name: "Wait for the next billing period" }).check();
      const sent = page.waitForRequest((r) => r.url().endsWith(`/api/v1/collections/${id}/replicate`) && r.method() === "POST");
      await dialog.getByRole("button", { name: "Estimate the copy" }).click();
      const body = (await sent).postDataJSON() as { location_id: string; options: Record<string, unknown> };
      expect(body).toEqual({ location_id: LOCATION, options: { role: "replica", media: "audio", variants: false, defer: "billing_period" } });
      await expect(dialog.getByRole("link", { name: "Review and start" })).toHaveAttribute("href", "/settings/storage/replications/0193a2b4-0000-7000-8000-0000000000bb");
    });
  });

  test("works at phone width", async ({ page }) => {
    await page.setViewportSize({ width: 360, height: 760 });
    await withCollection(page, async (id) => {
      await page.goto(`/collections/${id}`);
      await expect(page.getByTestId("collection-replication-summary")).toBeVisible();
      const overflow = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
      expect(overflow).toBeLessThanOrEqual(1);
      const box = await page.getByTestId("collection-replicate").boundingBox();
      expect(box && box.height).toBeGreaterThanOrEqual(24);
      await page.getByTestId("collection-replicate").click();
      await expect(page.getByTestId("collection-replicate-dialog")).toBeVisible();
      await noSeriousViolations(page, '[data-testid="collection-replicate-dialog"]');
    });
  });
});
