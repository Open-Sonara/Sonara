import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page } from "@playwright/test";
import { login } from "./helpers";

/**
 * Phase 41 (Sonara Time Machine), foundation: the center opens from the user menu, the Overview shows what Sonara knows
 * about your listening (or says there's nothing yet), Time Machine can be pinned to the sidebar and unpinned, and a
 * person who turned Time Machine off sees why and turns it on again. Everything the spec changes (the pin, the switch)
 * is put back, so it depends on nothing other specs leave behind and leaves nothing behind.
 */

const TAGS = ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"];

async function csrf(page: Page): Promise<string> {
  return (await page.context().cookies()).find((c) => c.name === "sonara_csrf")?.value ?? "";
}

async function setEnabled(page: Page, enabled: boolean) {
  const response = await page.request.put("/api/v1/timemachine/preferences", { data: { enabled }, headers: { "X-CSRF-Token": await csrf(page) } });
  expect(response.ok(), `PUT /timemachine/preferences enabled=${enabled}`).toBeTruthy();
}

test.describe("Sonara Time Machine", () => {
  test.beforeEach(async ({ page }) => {
    await login(page);
  });

  test("the overview opens from the user menu, pins to the sidebar and passes axe", async ({ page }) => {
    const overview = (await (await page.request.get("/api/v1/timemachine/overview")).json()) as { pinned: boolean };
    const wasPinned = overview.pinned;
    try {
      await page.getByTestId("user-menu-trigger").click();
      await page.getByRole("menuitem", { name: "Time Machine" }).click();
      await expect(page).toHaveURL(/\/time-machine$/);
      await expect(page.getByTestId("timemachine-shell")).toBeVisible();
      await expect(page.getByRole("navigation", { name: "Time Machine" }).getByRole("link", { name: "Overview" }).first()).toHaveAttribute("aria-current", "page");
      await expect(page.getByTestId("timemachine-coverage").or(page.getByText("Nothing to look back on yet"))).toBeVisible();
      await page.waitForTimeout(300);
      const result = await new AxeBuilder({ page }).withTags(TAGS).include('[data-testid="timemachine-shell"]').analyze();
      expect(result.violations.filter((v) => v.impact === "serious" || v.impact === "critical").map((v) => `${v.id}: ${v.help}`)).toEqual([]);

      const pin = page.getByTestId("timemachine-pin");
      await expect(pin).toHaveText(wasPinned ? /Unpin from sidebar/ : /Pin to sidebar/);
      await pin.click();
      await expect(pin).toHaveText(wasPinned ? /Pin to sidebar/ : /Unpin from sidebar/);
      await pin.click();
      await expect(pin).toHaveText(wasPinned ? /Unpin from sidebar/ : /Pin to sidebar/);
    } finally {
      const now = (await (await page.request.get("/api/v1/timemachine/overview")).json()) as { pinned?: boolean };
      if (now.pinned !== undefined && now.pinned !== wasPinned) {
        const headers = { "X-CSRF-Token": await csrf(page) };
        if (wasPinned) await page.request.put("/api/v1/me/library/pins?key=page%3Atime-machine", { headers });
        else await page.request.delete("/api/v1/me/library/pins?key=page%3Atime-machine", { headers });
      }
    }
  });

  test("turned off, it says so and turns on again", async ({ page }) => {
    try {
      await setEnabled(page, false);
      await page.goto("/time-machine");
      await expect(page.getByText("You turned Time Machine off")).toBeVisible();
      await page.getByTestId("timemachine-turn-on").click();
      await expect(page.getByTestId("timemachine-overview")).toBeVisible();
    } finally {
      await setEnabled(page, true);
    }
  });
});
