import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page } from "@playwright/test";
import { deleteUserAccount, login, unique } from "./helpers";

/**
 * Phase 42 (Sonara Blend), foundation: the list of Blends opens from the user menu and says what a Blend is while there is
 * none; a Blend (made through the API) is in the list, in Your Library and in search, opens on its own page, can be taken
 * out of Your Library and put back from its page, and looks the same as one that doesn't exist to somebody who isn't in
 * it. Everything the spec makes is deleted at the end. W1 adds creating, inviting and joining here.
 */

const TAGS = ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"];

async function headersFor(page: Page): Promise<Record<string, string>> {
  return { "X-CSRF-Token": (await page.context().cookies()).find((c) => c.name === "sonara_csrf")?.value ?? "" };
}

async function axe(page: Page, selector: string) {
  await page.waitForTimeout(300);
  const result = await new AxeBuilder({ page }).withTags(TAGS).include(selector).analyze();
  expect(result.violations.filter((v) => v.impact === "serious" || v.impact === "critical").map((v) => `${v.id}: ${v.help}`)).toEqual([]);
}

/** Makes a Blend with the switches as the server suggests them. */
async function makeBlend(page: Page, name: string): Promise<string> {
  const options = (await (await page.request.get("/api/v1/blends/options")).json()) as { switches: { id: string; default: boolean }[] };
  const choices = { sharing: Object.fromEntries(options.switches.map((s) => [s.id, s.default])), anonymous: false };
  const made = await page.request.post("/api/v1/blends", { data: { name, type: "group", description: "For the drive north.", choices }, headers: await headersFor(page) });
  expect(made.ok(), await made.text()).toBeTruthy();
  return ((await made.json()) as { id: string }).id;
}

test.describe("Sonara Blend", () => {
  test.beforeEach(async ({ page }) => {
    await login(page);
  });

  test("the list opens from the user menu and passes axe", async ({ page }) => {
    await page.getByTestId("user-menu-trigger").click();
    await page.getByRole("menuitem", { name: "Blends" }).click();
    await expect(page).toHaveURL(/\/blends$/);
    await expect(page.getByRole("heading", { level: 1, name: "Blends" })).toBeVisible();
    await page.getByRole("tab", { name: "Archived and ended" }).click();
    await expect(page.getByTestId("blend-list").or(page.getByText("No archived Blends"))).toBeVisible();
    await axe(page, "[data-testid=blends-shell]");
  });

  test("a Blend is in the list, Your Library and search, and only for the people in it", async ({ page, browser, baseURL }) => {
    test.setTimeout(240_000); // deleting the account may wait for a backup
    const name = unique("Road trip");
    const username = unique("blend-visitor");
    const password = "e2e blend passphrase";
    const headers = await headersFor(page);
    const id = await makeBlend(page, name);
    const made = await page.request.post("/api/v1/users", { data: { username, display_name: "Blend visitor", password, roles: ["user"] }, headers });
    expect(made.ok(), await made.text()).toBeTruthy();
    const visitor = ((await made.json()) as { id: string }).id;
    const other = await browser.newContext({ baseURL });
    try {
      await page.goto("/blends");
      const row = page.getByTestId("blend-row").filter({ hasText: name });
      await expect(row).toContainText("Group · 1 participant");
      await row.getByRole("link", { name }).click();
      await expect(page).toHaveURL(new RegExp(`/blends/${id}$`));
      await expect(page.getByRole("heading", { level: 1, name })).toBeVisible();
      await expect(page.getByTestId("blend-overview")).toContainText("For the drive north.");
      await axe(page, "[data-testid=blend-shell]");

      // taken out of Your Library (as the sidebar does), and put back from the Blend's page
      const removed = await page.request.delete(`/api/v1/me/library/items?key=blend:${id}`, { headers });
      expect(removed.ok()).toBeTruthy();
      await page.reload();
      await page.getByRole("button", { name: "Show in Your Library" }).click();
      await expect(page.getByTestId("blend-hidden")).toHaveCount(0);
      const library = (await (await page.request.get("/api/v1/me/library?filter=playlists")).json()) as { items: { key: string }[] };
      expect(library.items.map((i) => i.key)).toContain(`blend:${id}`);

      await page.goto(`/search?q=${encodeURIComponent(name)}`);
      await expect(page.locator("#main-content, main").getByRole("link", { name }).first()).toHaveAttribute("href", `/blends/${id}`);

      // 360 px: nothing sticks out sideways
      await page.setViewportSize({ width: 360, height: 800 });
      await page.goto(`/blends/${id}`);
      await expect(page.getByRole("heading", { level: 1, name })).toBeVisible();
      expect(await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)).toBeLessThanOrEqual(0);

      // somebody else: nothing in their list, and the page doesn't say that the Blend exists
      const b = await other.newPage();
      await login(b, username, password);
      await b.goto(`/blends/${id}`);
      await expect(b.getByText("This Blend isn’t here")).toBeVisible();
      await expect(b.getByText(name)).toHaveCount(0);
      await b.goto("/blends");
      await expect(b.getByText("You’re not in a Blend yet")).toBeVisible();
    } finally {
      await other.close();
      await page.request.delete(`/api/v1/blends/${id}`, { headers });
      await deleteUserAccount(page.request, visitor, headers);
    }
  });
});
