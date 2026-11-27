import { expect, type APIRequestContext, type Page } from "@playwright/test";

export const ADMIN = {
  username: process.env.E2E_ADMIN_USERNAME ?? "e2e-admin",
  password: process.env.E2E_ADMIN_PASSWORD ?? "e2e correct horse battery",
  displayName: process.env.E2E_ADMIN_DISPLAY_NAME ?? "E2E Admin",
};

/** A short unique suffix so re-runs against the same server don't collide. */
export function unique(prefix: string): string {
  return `${prefix}-${Date.now().toString(36)}${Math.floor(Math.random() * 1e4).toString(36)}`.toLowerCase();
}

export async function setupStatus(request: APIRequestContext) {
  const response = await request.get("/api/v1/setup/status");
  expect(response.ok(), "GET /api/v1/setup/status should succeed").toBeTruthy();
  return (await response.json()) as { completed: boolean; admin_exists: boolean; requires_setup_token: boolean };
}

/** Signs in through the login form and waits for the app shell. */
export async function login(page: Page, username = ADMIN.username, password = ADMIN.password) {
  await page.goto("/login");
  await page.getByLabel("Username or email").fill(username);
  await page.getByLabel("Password", { exact: true }).fill(password);
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page.getByRole("heading", { level: 1, name: /(Good (morning|afternoon|evening)|Up late|Welcome), / })).toBeVisible();
}

export async function signOut(page: Page) {
  await page.getByTestId("user-menu-trigger").click();
  await page.getByRole("menuitem", { name: "Sign out" }).click();
  await expect(page).toHaveURL(/\/login/);
}
