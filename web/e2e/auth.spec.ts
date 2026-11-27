import { expect, test } from "@playwright/test";
import { ADMIN, login, signOut } from "./helpers";

test.describe("sign in and sign out", () => {
  test("redirects signed-out visitors to /login and back after signing in", async ({ page }) => {
    await page.goto("/settings/sessions");
    await expect(page).toHaveURL(/\/login\?next=%2Fsettings%2Fsessions/);
    await page.getByLabel("Username or email").fill(ADMIN.username);
    await page.getByLabel("Password", { exact: true }).fill(ADMIN.password);
    await page.getByRole("button", { name: "Sign in" }).click();
    await expect(page).toHaveURL(/\/settings\/sessions$/);
    await expect(page.getByText("This device")).toBeVisible();
  });

  test("rejects a wrong password with a helpful message", async ({ page }) => {
    await page.goto("/login");
    await page.getByLabel("Username or email").fill(ADMIN.username);
    await page.getByLabel("Password", { exact: true }).fill("definitely not the password");
    await page.getByRole("button", { name: "Sign in" }).click();
    await expect(page.getByText("That username or password isn’t right.")).toBeVisible();
    await expect(page).toHaveURL(/\/login/);
  });

  test("signs out and back in", async ({ page }) => {
    await login(page);
    await signOut(page);

    // Signed out: the app is no longer reachable.
    await page.goto("/");
    await expect(page).toHaveURL(/\/login/);

    await login(page);
    await expect(page.getByRole("navigation", { name: "Main" }).first()).toBeVisible();
  });
});
