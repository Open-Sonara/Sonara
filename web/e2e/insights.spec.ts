import { randomUUID } from "node:crypto";
import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page } from "@playwright/test";
import { deleteUserAccount, findAlbum, login, unique } from "./helpers";

/**
 * Phase 43 (Sonara Insights), foundation: the center opens from the user menu; the overview counts exactly what somebody
 * played, for the period, comparison and filter in the address; "How this is calculated" explains a number where it stands;
 * the pages pass axe and fit a phone; somebody who turns Insights off gets Statistics in its place and can turn it on
 * again. The listener is made for this test and deleted at the end. The builders of the other pages have their own specs.
 */

const TAGS = ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"];

interface Track {
  id: string;
  duration_ms: number;
}

async function headersFor(page: Page): Promise<Record<string, string>> {
  return { "X-CSRF-Token": (await page.context().cookies()).find((c) => c.name === "sonara_csrf")?.value ?? "" };
}

async function axe(page: Page, selector: string) {
  await page.waitForTimeout(300); // Radix animations
  const result = await new AxeBuilder({ page }).withTags(TAGS).include(selector).analyze();
  expect(result.violations.filter((v) => v.impact === "serious" || v.impact === "critical").map((v) => `${v.id}: ${v.help}`)).toEqual([]);
}

async function fits(page: Page) {
  const [content, window] = await page.evaluate(() => [document.documentElement.scrollWidth, document.documentElement.clientWidth]);
  expect(content, "the page must not scroll sideways").toBeLessThanOrEqual(window);
}

test.describe("Sonara Insights", () => {
  test("opens from the user menu, counts what was played, explains itself, and gives Statistics its place back when turned off", async ({ page, browser, baseURL }) => {
    test.setTimeout(240_000); // deleting the account may wait for a backup
    await login(page);
    const adminHeaders = await headersFor(page);
    const album = await findAlbum(page.request, 2);
    test.skip(!album, "Needs an album with two tracks. Set E2E_LIBRARY_PATH when running the setup project.");
    const tracks = ((await (await page.request.get(`/api/v1/tracks?album_id=${album!.id}&sort=title&limit=2`)).json()) as { items: Track[] }).items;
    const username = unique("insights");
    const password = "e2e insights passphrase";
    const made = await page.request.post("/api/v1/users", { data: { username, password, display_name: "Insights Listener", roles: ["user"] }, headers: adminHeaders });
    expect(made.ok(), await made.text()).toBeTruthy();
    const listener = ((await made.json()) as { id: string }).id;
    const context = await browser.newContext({ baseURL, viewport: { width: 1280, height: 900 } });
    const p = await context.newPage();
    try {
      await login(p, username, password);
      await p.getByTestId("user-menu-trigger").click();
      await p.getByRole("menuitem", { name: "Insights" }).click();
      await expect(p).toHaveURL(/\/insights$/);
      await expect(p.getByRole("heading", { level: 1, name: "Insights" })).toBeVisible();
      await expect(p.getByText("Nothing played yet")).toBeVisible();

      // Three whole plays within the last minutes: the first track twice, the second once.
      const headers = await headersFor(p);
      const now = Date.now();
      for (const [i, track] of [tracks[0], tracks[0], tracks[1]].entries()) {
        const sent = await p.request.post("/api/v1/playback/events", {
          data: { client_event_id: randomUUID(), track_id: track.id, started_at: new Date(now - (40 - i * 10) * 60_000).toISOString(), played_ms: track.duration_ms, final: true },
          headers,
        });
        expect(sent.ok(), await sent.text()).toBeTruthy();
        expect(((await sent.json()) as { counted: boolean }).counted).toBe(true);
      }

      // The numbers are exactly these plays, and nothing is said to be a change where there was nothing before.
      await p.goto("/insights?period=last_7&compare=previous");
      await expect(p.getByTestId("insights-total-plays").locator("dd").first()).toHaveText("3");
      await expect(p.getByTestId("insights-compared")).toBeVisible();
      await expect(p.getByTestId("insights-total-plays")).not.toContainText("%");
      await expect(p.getByTestId("insights-over-time")).toBeVisible();

      // The period is in the address, so reloading keeps it and the comparison with it.
      await p.getByTestId("insights-period").click();
      await p.getByRole("option", { name: "Last 90 days" }).click();
      await expect(p).toHaveURL(/compare=previous.*period=last_90|period=last_90.*compare=previous/);
      await p.reload();
      await expect(p.getByTestId("insights-period")).toContainText("Last 90 days");
      await expect(p.getByTestId("insights-total-plays").locator("dd").first()).toHaveText("3");
      await axe(p, "[data-testid=insights-shell]");

      // A number's button opens the definitions at its own one, and gives the focus back.
      const explain = p.getByTestId("insights-total-plays").getByRole("button", { name: /is calculated$/ });
      await explain.click();
      await expect(p.getByTestId("insights-methodology")).toBeVisible();
      await expect(p.getByTestId("insights-methodology").locator("[tabindex='-1'][data-testid^=definition-]")).toBeInViewport();
      await axe(p, "[data-testid=insights-methodology]");
      await p.keyboard.press("Escape");
      await expect(explain).toBeFocused();

      // A phone.
      await p.setViewportSize({ width: 360, height: 740 });
      await fits(p);
      await p.goto("/insights/settings");
      await expect(p.getByTestId("insights-preferences")).toBeVisible();
      await expect(p.getByTestId("insights-server-settings")).toHaveCount(0); // administrators only
      await fits(p);
      await axe(p, "[data-testid=insights-shell]");
      await p.setViewportSize({ width: 1280, height: 900 });

      // Off for this person: Statistics has the place, and the settings turn it on again.
      await p.getByTestId("insights-pref-enabled").click();
      await p.getByTestId("insights-pref-save").click();
      await expect.poll(async () => (await p.request.get("/api/v1/insights/status")).status()).toBe(409);
      await p.goto("/insights?period=last_7");
      await expect(p).toHaveURL(/\/stats\?/);
      await expect(p.getByRole("heading", { level: 1, name: "Listening statistics" })).toBeVisible();
      await expect(p.getByTestId("stats-overview")).toBeVisible();
      await axe(p, "#main");
      await p.getByTestId("user-menu-trigger").click();
      await expect(p.getByRole("menuitem", { name: "Statistics" })).toBeVisible();
      await p.keyboard.press("Escape");
      await p.goto("/insights/settings");
      await p.getByTestId("insights-pref-enabled").click();
      await p.getByTestId("insights-pref-save").click();
      await expect.poll(async () => (await p.request.get("/api/v1/insights/status")).status()).toBe(200);
      await p.goto("/insights?period=last_7");
      await expect(p.getByTestId("insights-total-plays").locator("dd").first()).toHaveText("3");
    } finally {
      await context.close();
      await deleteUserAccount(page.request, listener, adminHeaders);
    }
  });

  test("an administrator has the server's settings, and they pass axe", async ({ page }) => {
    await login(page);
    await page.goto("/insights/settings");
    await expect(page.getByTestId("insights-server-settings")).toBeVisible();
    await expect(page.getByTestId("insights-server-enabled")).toBeChecked();
    await axe(page, "[data-testid=insights-shell]");
  });
});
