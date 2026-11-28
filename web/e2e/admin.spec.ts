import { expect, test, type Page } from "@playwright/test";
import { login, unique } from "./helpers";

/** Delete an account these tests created, through the admin API, so repeated runs don't pile users up. */
async function deleteUser(page: Page, username: string): Promise<void> {
  const csrf = (await page.context().cookies()).find((c) => c.name === "sonara_csrf")?.value ?? "";
  const found = await page.request.get(`/api/v1/users?q=${encodeURIComponent(username)}`);
  const users = ((await found.json()) as { items: { id: string; username: string }[] }).items;
  for (const user of users.filter((u) => u.username === username)) {
    const r = await page.request.delete(`/api/v1/users/${user.id}`, { headers: { "X-CSRF-Token": csrf } });
    expect(r.status()).toBe(204);
  }
}

test.describe("administration", () => {
  test.beforeEach(async ({ page }) => {
    await login(page);
  });

  test("creates a user", async ({ page }) => {
    const username = unique("e2e-user");
    await page.goto("/settings/users");
    await expect(page.getByRole("heading", { name: "Users" })).toBeVisible();

    await page.getByRole("button", { name: "Create user" }).click();
    const dialog = page.getByRole("dialog", { name: "Create a user" });
    await dialog.getByLabel("Username").fill(username);
    await dialog.getByLabel(/Display name/).fill("E2E Listener");
    await dialog.getByLabel("Initial password").fill("listener password 123");
    await dialog.getByRole("button", { name: "Create user" }).click();
    await expect(dialog).toBeHidden();

    await page.getByRole("searchbox", { name: "Search users" }).fill(username);
    await expect(page.getByRole("list", { name: "Users" })).toContainText(`@${username}`);
    await deleteUser(page, username);
  });

  test("creates an invite whose one-time link registers a new account", async ({ page, browser }) => {
    await page.goto("/settings/invites");
    await page.getByRole("button", { name: "Create invite link" }).click();

    const dialog = page.getByRole("dialog", { name: "Invite link created" });
    await expect(dialog).toBeVisible();
    const link = await dialog.getByTestId("invite-link").inputValue();
    expect(link).toMatch(/\/register\?invite=.+/);
    await dialog.getByRole("button", { name: "Done" }).click();
    await expect(page.getByRole("list", { name: "Invites" })).toContainText("Pending");

    // Use the link in a fresh, signed-out browser context.
    const guest = await browser.newContext();
    const guestPage = await guest.newPage();
    const username = unique("e2e-invitee");
    await guestPage.goto(link);
    await expect(guestPage.getByRole("heading", { name: "You’re invited to Sonara" })).toBeVisible();
    await guestPage.getByLabel("Username").fill(username);
    await guestPage.getByLabel("Password", { exact: true }).fill("invitee password 123");
    await guestPage.getByLabel("Confirm password").fill("invitee password 123");
    await guestPage.getByRole("button", { name: "Create account" }).click();
    await expect(guestPage.getByRole("heading", { level: 1, name: new RegExp(`, ${username}$`) })).toBeVisible();
    await guest.close();

    // The invite is now used and can't be reused.
    await page.reload();
    await expect(page.getByRole("list", { name: "Invites" })).toContainText(`by @${username}`);
    await deleteUser(page, username);
  });
});
