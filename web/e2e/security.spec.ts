import { expect, test, type Page } from "@playwright/test";
import { login, signOut, unique } from "./helpers";
import { totp } from "./totp";

async function csrf(page: Page): Promise<string> {
  return (await page.context().cookies()).find((c) => c.name === "sonara_csrf")?.value ?? "";
}

async function throwawayUser(admin: Page, prefix: string, role = "user") {
  const username = unique(prefix);
  const password = "e2e security passphrase 42";
  const res = await admin.request.post("/api/v1/users", { data: { username, password, display_name: `E2E ${prefix}`, roles: [role] }, headers: { "X-CSRF-Token": await csrf(admin) } });
  expect(res.ok(), await res.text()).toBeTruthy();
  return { ...(await res.json()) as { id: string }, username, password };
}

async function passwordStep(page: Page, username: string, password: string) {
  await page.goto("/login");
  await page.getByLabel("Username or email").fill(username);
  await page.getByLabel("Password", { exact: true }).fill(password);
  await page.getByRole("button", { name: "Sign in" }).click();
}

const signedIn = (page: Page) => expect(page.getByRole("heading", { level: 1, name: /(Good (morning|afternoon|evening)|Up late|Welcome), / })).toBeVisible();

test.describe("account security", () => {
  test("two-factor sign-in: turn on, sign in with a code and with a recovery code, turn off", async ({ page, browser, baseURL }) => {
    await login(page);
    const user = await throwawayUser(page, "twofa");
    const context = await browser.newContext({ baseURL });
    const p = await context.newPage();
    try {
      await login(p, user.username, user.password);
      await p.goto("/settings/account");
      await expect(p.getByTestId("two-factor-status")).toContainText("Off");
      await p.getByTestId("two-factor-enable").click();
      const setup = p.getByTestId("two-factor-setup");
      await setup.getByLabel("Password", { exact: true }).fill(user.password);
      await setup.getByRole("button", { name: "Continue" }).click();
      const secret = ((await setup.getByTestId("two-factor-secret").textContent()) ?? "").trim();
      expect(secret).toMatch(/^[A-Z2-7]+$/);
      await expect(setup.getByRole("img", { name: "QR code for your authenticator app" })).toBeVisible();
      await setup.getByLabel("6-digit code").fill(totp(secret));
      await setup.getByRole("button", { name: "Turn on" }).click();
      await expect(setup.getByTestId("recovery-code")).toHaveCount(10);
      const codes = await setup.getByTestId("recovery-code").allTextContents();
      expect(codes).toHaveLength(10);
      await setup.getByRole("button", { name: "I’ve saved them" }).click();
      await expect(p.getByTestId("two-factor-status")).toContainText("10 recovery codes left");

      // The administrator sees it on in the users list.
      await page.goto("/settings/users");
      await page.getByRole("searchbox", { name: "Search users" }).fill(user.username);
      await expect(page.getByRole("list", { name: "Users" }).getByRole("listitem").filter({ hasText: user.username })).toContainText("2FA");

      // Sign in again: password, then a code (the next time step, since a code works only once).
      await signOut(p);
      await passwordStep(p, user.username, user.password);
      const step = p.getByTestId("two-factor-step");
      await expect(step).toBeVisible();
      await step.getByLabel("Authentication code").fill(totp(secret, Date.now(), 1));
      await step.getByRole("button", { name: "Verify" }).click();
      await signedIn(p);

      // And with a recovery code.
      await signOut(p);
      await passwordStep(p, user.username, user.password);
      await step.getByRole("button", { name: "Use a recovery code" }).click();
      await step.getByLabel("Recovery code").fill(codes[0]);
      await step.getByRole("button", { name: "Verify" }).click();
      await signedIn(p);

      // A wrong code keeps the code step with a message.
      await signOut(p);
      await passwordStep(p, user.username, user.password);
      await step.getByLabel("Authentication code").fill("123456" === totp(secret) ? "654321" : "123456");
      await step.getByRole("button", { name: "Verify" }).click();
      await expect(step.getByRole("alert")).toContainText(/isn.t right/);
      await step.getByRole("button", { name: "Use a recovery code" }).click();
      await step.getByLabel("Recovery code").fill(codes[1]);
      await step.getByRole("button", { name: "Verify" }).click();
      await signedIn(p);

      // Turn it off with the password and a recovery code.
      await p.goto("/settings/account");
      await p.getByRole("button", { name: "Turn off" }).click();
      const off = p.getByTestId("two-factor-disable");
      await off.getByLabel("Password", { exact: true }).fill(user.password);
      await off.getByLabel("Code").fill(codes[2]);
      await off.getByRole("button", { name: "Turn off" }).click();
      await expect(p.getByTestId("two-factor-status")).toContainText("Off");
    } finally {
      await context.close();
      await page.request.delete(`/api/v1/users/${user.id}`, { headers: { "X-CSRF-Token": await csrf(page) } });
    }
  });

  test("webhooks: a Discord webhook whose test fails says so, then is deleted", async ({ page }) => {
    await login(page);
    await page.goto("/settings/notifications");
    await page.getByTestId("webhook-add").click();
    const dialog = page.getByTestId("webhook-dialog");
    await dialog.getByLabel("Name").fill("E2E Discord");
    await dialog.getByLabel("Address").fill("not a discord url");
    await dialog.getByRole("button", { name: "Add webhook" }).click();
    await expect(dialog).toContainText("isn’t a Discord webhook address");
    await dialog.getByLabel("Address").fill("https://discord.com/api/webhooks/123456789012345678/e2e-token-that-is-not-real");
    await dialog.getByRole("button", { name: "Add webhook" }).click();
    const row = page.getByTestId("webhook-row").filter({ hasText: "E2E Discord" });
    await expect(row).toBeVisible();
    await expect(row.getByTestId("webhook-status")).toHaveText("Nothing sent yet");
    // Without a reachable Discord (and with a made-up token) the test can only fail; it must say so.
    await row.getByRole("button", { name: "Test" }).click();
    await expect(row.getByTestId("webhook-test-result")).toHaveAttribute("data-ok", "false", { timeout: 20_000 });
    await expect(row.getByTestId("webhook-test-result")).toContainText("failed");
    await row.getByRole("button", { name: "Delete" }).click();
    await page.getByRole("alertdialog").getByRole("button", { name: "Delete webhook" }).click();
    await expect(page.getByTestId("webhook-row").filter({ hasText: "E2E Discord" })).toHaveCount(0);
  });

  test("single sign-on: the settings page and the sign-in button, then back to disabled", async ({ page, browser, baseURL }) => {
    await login(page);
    const headers = { "X-CSRF-Token": await csrf(page) };
    const original = await (await page.request.get("/api/v1/settings/oidc")).json();
    try {
      await page.goto("/settings/sso");
      await expect(page.getByTestId("oidc-redirect-uri")).toHaveText(`${new URL(baseURL!).origin}/api/v1/auth/oidc/callback`);
      // The client secret is entered on this page and saved on its own (write-only once saved); nothing is saved here.
      const secret = page.locator("#oidc-client-secret");
      await expect(secret.getByRole("heading", { name: "Client secret" })).toBeVisible();
      await expect(secret.getByTestId("service-key-oidc_client_secret")).toBeVisible();
      // Turning it on without an issuer is refused with field messages.
      await page.getByRole("switch", { name: "Allow single sign-on" }).click();
      await page.getByRole("button", { name: "Save changes" }).click();
      await expect(page.getByText("Turning single sign-on on needs the issuer.")).toBeVisible();
      await page.getByLabel("Button name").fill("E2E Identity");
      await page.getByLabel("Issuer").fill("https://idp.example.test/realms/sonara");
      await page.getByLabel("Client ID").fill("sonara-e2e");
      await page.getByRole("switch", { name: "Link by e-mail address" }).click();
      await expect(page.getByText("Only turn this on if you trust the provider")).toBeVisible();
      await page.getByRole("switch", { name: "Link by e-mail address" }).click();
      await page.getByRole("button", { name: "Save changes" }).click();
      await expect(page.getByText("Single sign-on settings saved")).toBeVisible();

      // A signed-out visitor sees the button, as a plain link to the start endpoint.
      const visitor = await browser.newContext({ baseURL });
      const v = await visitor.newPage();
      await v.goto("/login");
      const button = v.getByTestId("sso-button");
      await expect(button).toHaveText(/Sign in with E2E Identity/);
      await expect(button).toHaveAttribute("href", "/api/v1/auth/oidc/start?next=%2F");
      await v.goto("/login?error=not_allowed");
      await expect(v.getByTestId("sso-error")).toContainText("isn’t in a group");
      await visitor.close();
    } finally {
      await page.request.put("/api/v1/settings/oidc", { data: original, headers });
    }
  });
});
