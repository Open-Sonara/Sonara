import { randomUUID } from "node:crypto";
import AxeBuilder from "@axe-core/playwright";
import { expect, test, type APIResponse, type Page } from "@playwright/test";
import { deleteUserAccount, findAlbum, login, unique } from "./helpers";

/**
 * Phase 43 (Sonara Insights), data quality (§58.54): a listener has their numbers checked and counted again, and sees of how
 * many of their plays each thing is known. Against the real server, with an account of its own that is deleted at the end.
 */

const TAGS = ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"];

async function headersFor(page: Page): Promise<Record<string, string>> {
  return { "X-CSRF-Token": (await page.context().cookies()).find((c) => c.name === "sonara_csrf")?.value ?? "" };
}

async function body<T>(response: APIResponse): Promise<T> {
  expect(response.ok(), `${response.url()}: ${response.status()} ${await response.text()}`).toBeTruthy();
  return (await response.json()) as T;
}

async function violations(page: Page): Promise<string[]> {
  await page.waitForTimeout(300); // Radix animations
  const result = await new AxeBuilder({ page }).withTags(TAGS).include("[data-testid=insights-shell]").analyze();
  return result.violations.filter((v) => v.impact === "serious" || v.impact === "critical").map((v) => `${v.id}: ${v.nodes.slice(0, 3).map((n) => n.target.join(" ")).join(" | ")}`);
}

test("a listener has their numbers checked and counted again, and sees what is known about their plays", async ({ page, browser, baseURL }) => {
  test.setTimeout(300_000); // deleting the account may wait for a backup
  await login(page);
  const admin = await headersFor(page);
  const album = await findAlbum(page.request, 1);
  test.skip(!album, "Needs an album. Set E2E_LIBRARY_PATH when running the setup project.");
  const [track] = (await body<{ items: { id: string; duration_ms: number }[] }>(await page.request.get(`/api/v1/tracks?album_id=${album!.id}&sort=title&limit=1`))).items;
  const username = unique("insights-data");
  const password = "e2e insights passphrase";
  const person = (await body<{ id: string }>(await page.request.post("/api/v1/users", { data: { username, password, display_name: "Careful listener", roles: ["user"] }, headers: admin }))).id;
  const context = await browser.newContext({ baseURL, viewport: { width: 1280, height: 900 }, reducedMotion: "reduce" });
  try {
    const p = await context.newPage();
    await login(p, username, password);
    const headers = await headersFor(p);
    const now = Date.now();
    for (const minutes of [60, 40]) {
      const data = { client_event_id: randomUUID(), track_id: track.id, started_at: new Date(now - minutes * 60_000).toISOString(), played_ms: track.duration_ms, final: true };
      expect((await body<{ counted: boolean }>(await p.request.post("/api/v1/playback/events", { data, headers }))).counted).toBe(true);
    }

    // From the settings
    await p.goto("/insights/settings");
    await p.getByRole("link", { name: "Open data quality" }).click();
    await expect(p).toHaveURL(/\/insights\/settings\/data$/);
    const shell = p.getByTestId("insights-shell");
    await expect(p.getByTestId("data-checks")).toBeVisible({ timeout: 30_000 });
    await expect(p.getByTestId("data-known")).toContainText("Of 2 started plays");

    // Checked when asked: the page says so by itself, and nothing is left that nobody looked at
    const status = p.getByTestId("data-checks").getByRole("status");
    await p.getByTestId("data-check").click();
    await expect(status).toHaveText("Your numbers were checked just now.", { timeout: 120_000 });
    const rows = p.getByRole("list", { name: "What was checked" }).getByRole("listitem");
    expect(await rows.count()).toBeGreaterThan(3);
    await expect(p.locator("[data-testid^=numbers-][data-state=unchecked]")).toHaveCount(0);
    await expect(p.locator("[data-testid^=numbers-][data-state=found]")).toHaveCount(0);

    // Counted again once confirmed: two ordinary plays stay two plays
    await p.getByTestId("data-recalculate").click();
    const dialog = p.getByRole("alertdialog", { name: "Count all your plays again?" });
    await dialog.getByRole("button", { name: "Cancel" }).click();
    await expect(p.getByTestId("data-recalculate")).toBeFocused();
    await p.getByTestId("data-recalculate").click();
    await dialog.getByRole("button", { name: "Recalculate" }).click();
    await expect(status).toContainText("2 plays were looked at again. Nothing counts differently.", { timeout: 120_000 });

    const found: string[] = [];
    for (const colorScheme of ["light", "dark"] as const) {
      await p.emulateMedia({ colorScheme });
      found.push(...(await violations(p)).map((v) => `${colorScheme}: ${v}`));
    }
    await p.setViewportSize({ width: 360, height: 740 });
    await p.waitForTimeout(200);
    const [content, window] = await p.evaluate(() => [document.documentElement.scrollWidth, document.documentElement.clientWidth]);
    if (content > window) found.push(`scrolls sideways at 360 px (${content})`);
    expect(found, found.join("\n")).toEqual([]);
    await expect(shell.getByRole("alert")).toHaveCount(0);
  } finally {
    await context.close();
    const deleted = await deleteUserAccount(page.request, person, admin);
    expect(deleted.ok(), await deleted.text()).toBeTruthy();
  }
});
