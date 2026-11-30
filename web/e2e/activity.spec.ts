import { expect, test } from "@playwright/test";
import { login } from "./helpers";

function section(key: string, values: Record<string, unknown> = {}) {
  return {
    key, running: 0, queued: 0, waiting: 0, attention: 0, failed_recent: 0, finished_recent: 0, current: null,
    current_detail: null, progress: null, items_done: null, paused: false, last_finished_at: null, ...values,
  };
}

test.describe("activity in the top bar", () => {
  test("opens downloads and scans, and leads to the downloads page", async ({ page }) => {
    await login(page);
    await page.goto("/");
    const button = page.getByTestId("activity-button");
    await expect(button).toBeVisible();
    await expect(button).toHaveAttribute("aria-label", /^Activity/);

    await button.click();
    const panel = page.getByTestId("activity-panel");
    await expect(panel.getByTestId("activity-downloads")).toContainText("Downloads");
    await expect(panel.getByTestId("activity-scans")).toContainText("Library scans");
    await expect(panel.getByTestId("activity-scans").getByTestId("activity-status")).toHaveText(
      /Last scan finished|Scanning|waiting|No scans yet|failed/,
    );

    await panel.getByTestId("activity-downloads").click();
    await expect(page).toHaveURL(/\/downloads$/);
    await expect(page.getByRole("heading", { level: 1, name: "Downloads" })).toBeVisible();
    await expect(panel).toBeHidden();
  });

  test("shows what runs, with progress and approvals", async ({ page }) => {
    await login(page);
    await page.route("**/api/v1/me/activity", (route) =>
      route.fulfill({
        json: {
          active: 4,
          attention: 1,
          sections: [
            section("downloads", { running: 1, queued: 2, current: "Midnight City", current_detail: "M83", progress: 0.42 }),
            section("scans", { running: 1, current: "Music", items_done: 1234 }),
            section("imports"),
            section("automations", { attention: 1, waiting: 1 }),
          ],
        },
      }),
    );
    await page.goto("/");
    const button = page.getByTestId("activity-button");
    await expect(button.getByTestId("activity-badge")).toHaveText("4");
    await expect(button).toHaveAttribute("aria-label", "Activity, 4 in progress, 1 waiting for you");

    await button.click();
    const panel = page.getByTestId("activity-panel");
    const downloads = panel.getByTestId("activity-downloads");
    await expect(downloads.getByTestId("activity-status")).toHaveText("1 downloading · 2 queued");
    await expect(downloads).toContainText("Midnight City — M83");
    await expect(downloads.getByRole("progressbar", { name: "Downloads: 42%" })).toBeVisible();
    await expect(panel.getByTestId("activity-scans").getByTestId("activity-status")).toHaveText("Scanning Music · 1,234 files checked");
    await expect(panel.getByTestId("activity-imports")).toHaveCount(0); // nothing running there
    const automations = panel.getByTestId("activity-automations");
    await expect(automations.getByTestId("activity-status")).toHaveText("1 approval waiting for you · 1 waiting");
    await expect(automations).toHaveAttribute("href", "/flow/approvals");
  });
});
