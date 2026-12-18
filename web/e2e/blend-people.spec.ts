import AxeBuilder from "@axe-core/playwright";
import { type Browser, expect, type Page, test } from "@playwright/test";
import { deleteUserAccount, login, unique } from "./helpers";

/**
 * Phase 42 (Sonara Blend), W1: people. Somebody starts a Blend in New Blend and invites a second person by name; the
 * second person looks at the invitation and joins with two switches off; both see who is in it; the second person
 * changes a switch in My privacy; a third person joins through a link; the owner removes them, hands the Blend over to
 * the second person and leaves; the new owner archives and restores it and deletes it. The administrator's list shows
 * the Blend. Axe on each page and dialog. Independent of the other specs; everything it makes is deleted at the end.
 */

const TAGS = ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"];
const PASSWORD = "e2e blend people passphrase";

async function headersFor(page: Page): Promise<Record<string, string>> {
  return { "X-CSRF-Token": (await page.context().cookies()).find((c) => c.name === "sonara_csrf")?.value ?? "" };
}

async function axe(page: Page, selector: string) {
  await page.waitForTimeout(300);
  const result = await new AxeBuilder({ page }).withTags(TAGS).include(selector).analyze();
  expect(result.violations.filter((v) => v.impact === "serious" || v.impact === "critical").map((v) => `${v.id}: ${v.help}`)).toEqual([]);
}

async function signInAt(browser: Browser, baseURL: string | undefined, username: string): Promise<Page> {
  const context = await browser.newContext({ baseURL });
  const page = await context.newPage();
  await login(page, username, PASSWORD);
  return page;
}

test.describe("Sonara Blend: people", () => {
  test("start, invite, join, share less, a link, remove, hand over, leave, archive, restore, delete", async ({ page, browser, baseURL }) => {
    test.setTimeout(420_000); // deleting accounts may wait for a backup
    await login(page);
    const headers = await headersFor(page);
    const name = unique("Long drive");
    const bea = unique("blend-bea");
    const cal = unique("blend-cal");
    const users: string[] = [];
    for (const [username, display] of [
      [bea, "Bea Blend"],
      [cal, "Cal Blend"],
    ]) {
      const made = await page.request.post("/api/v1/users", { data: { username, display_name: display, password: PASSWORD, roles: ["user"] }, headers });
      expect(made.ok(), await made.text()).toBeTruthy();
      users.push(((await made.json()) as { id: string }).id);
    }
    let blendId: string | null = null;
    const pages: Page[] = [];
    try {
      // --- New Blend --------------------------------------------------------------------------------------------
      await page.goto("/blends");
      await page.getByTestId("blend-new-link").first().click();
      await expect(page).toHaveURL(/\/blends\/new$/);
      await axe(page, "[data-testid=blend-new]");
      await page.getByTestId("blend-new-next").click();
      await expect(page.getByText("Give the Blend a name.")).toBeVisible();
      await page.getByTestId("blend-new-name").fill(name);
      await page.getByTestId("blend-new-next").click();
      await page.getByLabel("Find people on this server").fill(bea);
      await page.getByRole("button", { name: "Add Bea Blend" }).click();
      await expect(page.getByTestId("blend-new-person")).toContainText("Bea Blend");
      await axe(page, "[data-testid=blend-new]");
      await page.getByTestId("blend-new-next").click();
      await expect(page.getByTestId("blend-rules-essential")).toBeVisible();
      await page.getByTestId("blend-more-rules").click();
      await axe(page, "[data-testid=blend-new]");
      await page.getByTestId("blend-new-next").click();
      await expect(page.getByTestId("blend-consent-form")).toBeVisible();
      await axe(page, "[data-testid=blend-new]");
      await page.getByTestId("blend-new-next").click();
      await expect(page.getByTestId("blend-new-review")).toContainText("Bea Blend");
      await page.getByTestId("blend-new-create").click();
      const created = page.getByTestId("blend-created");
      await expect(created).toContainText("Bea Blend is invited and will be told.");
      await expect(created).toContainText("The playlist is made when the first person joins.");
      await axe(page, "[data-testid=blend-created]");
      await created.getByRole("link", { name: "Open the Blend" }).click();
      await expect(page).toHaveURL(/\/blends\/[0-9a-f-]{36}$/);
      blendId = page.url().split("/").pop() ?? null;
      await expect(page.getByRole("heading", { level: 1, name })).toBeVisible();

      // --- the second person joins with two switches off --------------------------------------------------------
      const b = await signInAt(browser, baseURL, bea);
      pages.push(b);
      await b.goto("/blends");
      const waiting = b.getByTestId("blend-invitations-waiting");
      await expect(waiting).toContainText(name);
      await waiting.getByRole("link", { name: "Look and decide" }).click();
      await expect(b.getByTestId("blend-join")).toBeVisible();
      await expect(b.getByTestId("blend-preview")).toBeVisible();
      await axe(b, "[data-testid=blend-join]");
      for (const id of ["history", "statistics"]) {
        const toggle = b.getByTestId(`blend-switch-${id}`);
        if ((await toggle.getAttribute("aria-checked")) === "true") await toggle.click();
        await expect(toggle).toHaveAttribute("aria-checked", "false");
      }
      await b.getByTestId("blend-join-submit").click();
      await expect(b).toHaveURL(new RegExp(`/blends/${blendId}$`));

      // --- both see who is in it ----------------------------------------------------------------------------------
      await page.goto(`/blends/${blendId}/participants`);
      await expect(page.getByTestId("blend-member").filter({ hasText: "Bea Blend" })).toBeVisible();
      await axe(page, "[data-testid=blend-participants]");
      await b.goto(`/blends/${blendId}/participants`);
      await expect(b.getByTestId("blend-member")).toHaveCount(2);
      await expect(b.getByTestId("blend-leave")).toBeVisible();

      // --- the second person changes a switch -------------------------------------------------------------------
      await b.goto(`/blends/${blendId}/privacy`);
      await expect(b.getByTestId("blend-privacy")).toBeVisible();
      await axe(b, "[data-testid=blend-privacy]");
      await b.getByTestId("blend-switch-statistics").click();
      await b.getByTestId("blend-privacy-save").click();
      await expect(b.getByTestId("blend-consent-record")).toHaveCount(2);

      // --- a third person joins through a link --------------------------------------------------------------------
      await page.getByTestId("blend-invite").click();
      const dialog = page.getByTestId("blend-invite-dialog");
      await expect(dialog).toBeVisible();
      await axe(page, "[data-testid=blend-invite-dialog]");
      await dialog.getByRole("tab", { name: "A link" }).click();
      await dialog.getByTestId("blend-make-link").click();
      const address = await dialog.getByLabel("Link address").inputValue();
      expect(address).toMatch(/\/blends\/join\//);
      await dialog.getByRole("button", { name: "Done" }).click();
      await expect(page.getByTestId("blend-invite")).toBeFocused();
      const cContext = await browser.newContext({ baseURL });
      const c = await cContext.newPage();
      pages.push(c);
      await c.goto(new URL(address).pathname);
      await expect(c).toHaveURL(/\/login/);
      await c.getByLabel("Username or email").fill(cal);
      await c.getByLabel("Password", { exact: true }).fill(PASSWORD);
      await c.getByRole("button", { name: "Sign in" }).click();
      await expect(c.getByTestId("blend-join")).toBeVisible();
      await axe(c, "[data-testid=blend-join]");
      await c.getByTestId("blend-join-submit").click();
      await expect(c).toHaveURL(new RegExp(`/blends/${blendId}$`));

      // --- the owner removes the third person ------------------------------------------------------------------
      await page.reload();
      await page.getByRole("button", { name: "Manage Cal Blend" }).click();
      await page.getByRole("menuitem", { name: "Remove…" }).click();
      await axe(page, "[role=alertdialog]");
      await page.getByRole("alertdialog").getByRole("button", { name: "Remove" }).click();
      await expect(page.getByTestId("blend-member").filter({ hasText: "Cal Blend" })).toHaveCount(0);
      await expect(page.getByRole("heading", { name: "Who is in it" })).toBeFocused();

      // --- hands it over, then leaves ---------------------------------------------------------------------------
      await page.getByRole("button", { name: "Hand the Blend over…" }).click();
      await expect(page.getByTestId("blend-transfer-dialog")).toBeVisible();
      await axe(page, "[data-testid=blend-transfer-dialog]");
      await page.getByTestId("blend-transfer-confirm").click();
      await expect(page.getByTestId("blend-leave")).toBeVisible();
      await page.getByTestId("blend-leave").click();
      await expect(page.getByTestId("blend-leave-dialog")).toBeVisible();
      await axe(page, "[data-testid=blend-leave-dialog]");
      await page.getByTestId("blend-leave-confirm").click();
      await expect(page).toHaveURL(/\/blends$/);

      // --- the administrator's list shows it, without what's in it ------------------------------------------------
      await page.goto("/blends/settings");
      const list = page.getByTestId("blend-administration");
      await expect(list.getByTestId("blend-admin-row").filter({ hasText: name })).toBeVisible();
      await axe(page, "[data-testid=blend-center-settings]");

      // --- the new owner archives, restores and deletes it --------------------------------------------------------
      await b.goto(`/blends/${blendId}/settings`);
      await expect(b.getByTestId("blend-settings")).toBeVisible();
      await axe(b, "[data-testid=blend-settings]");
      await b.getByTestId("blend-archive").click();
      await b.getByRole("alertdialog").getByRole("button", { name: "Archive" }).click();
      await expect(b.getByTestId("blend-archived")).toBeVisible();
      await expect(b.getByTestId("blend-restore")).toBeFocused(); // it took the place of Archive…
      await b.getByTestId("blend-restore").click();
      await b.getByTestId("blend-restore-confirm").click();
      await expect(b.getByTestId("blend-archived")).toHaveCount(0);
      await expect(b.getByTestId("blend-archive")).toBeFocused();
      await b.getByTestId("blend-delete").click();
      await expect(b.getByRole("alertdialog")).toContainText("recycle bin");
      await axe(b, "[role=alertdialog]");
      await b.getByRole("alertdialog").getByRole("button", { name: "Delete" }).click();
      await expect(b).toHaveURL(/\/blends$/);
      blendId = null;
    } finally {
      for (const p of pages) await p.context().close();
      if (blendId) await page.request.delete(`/api/v1/blends/administration/${blendId}`, { headers });
      for (const id of users) await deleteUserAccount(page.request, id, headers);
    }
  });
});
