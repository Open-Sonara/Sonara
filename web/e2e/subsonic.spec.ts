import AxeBuilder from "@axe-core/playwright";
import { createHash } from "node:crypto";
import { expect, test, type Page } from "@playwright/test";
import { login, unique } from "./helpers";

/**
 * Phase 39: Settings → Subsonic apps (an app password signs a Subsonic app in on /rest until it's revoked) and the
 * Server settings tab that turns Subsonic apps off and on. Everything created or changed here is removed or restored.
 */

interface SubsonicResponse {
  status: "ok" | "failed";
  error?: { code: number; message: string };
}

interface Credential {
  id: string;
  name: string;
  revoked_at: string | null;
}

async function csrf(page: Page): Promise<string> {
  return (await page.context().cookies()).find((c) => c.name === "sonara_csrf")?.value ?? "";
}

/** Calls a /rest method as a Subsonic app would (the page's cookies are sent along but /rest never reads them). */
async function rest(page: Page, method: string, params: Record<string, string>): Promise<SubsonicResponse> {
  const query = new URLSearchParams({ v: "1.16.1", c: "e2e", f: "json", ...params });
  const response = await page.request.get(`/rest/${method}.view?${query}`);
  expect(response.status(), `/rest/${method} answers HTTP 200`).toBe(200);
  return ((await response.json()) as { "subsonic-response": SubsonicResponse })["subsonic-response"];
}

/** Makes sure Subsonic apps are on (with token sign-in) and returns the settings to restore afterwards. */
async function turnOn(page: Page): Promise<{ enabled: boolean; token_auth: boolean }> {
  const original = (await (await page.request.get("/api/v1/settings/subsonic")).json()) as { enabled: boolean; token_auth: boolean };
  if (!original.enabled || !original.token_auth) {
    const put = await page.request.put("/api/v1/settings/subsonic", { data: { enabled: true, token_auth: true }, headers: { "X-CSRF-Token": await csrf(page) } });
    expect(put.ok()).toBeTruthy();
  }
  return original;
}

async function restore(page: Page, original: { enabled: boolean; token_auth: boolean }) {
  const put = await page.request.put("/api/v1/settings/subsonic", { data: original, headers: { "X-CSRF-Token": await csrf(page) } });
  expect(put.ok()).toBeTruthy();
}

test.describe("Subsonic apps", () => {
  test.beforeEach(async ({ page }) => {
    await login(page);
  });

  test("an app password signs a Subsonic app in until it's revoked", async ({ page }) => {
    const original = await turnOn(page);
    const name = unique("E2E app");
    let id: string | null = null;
    try {
      await page.goto("/settings/subsonic");
      await expect(page.getByRole("heading", { level: 2, name: "Subsonic apps" })).toBeVisible();
      const username = (await page.getByTestId("subsonic-username").textContent())!.trim();
      await expect(page.getByTestId("subsonic-server-address")).toHaveText(/^https?:\/\//);

      await page.getByRole("button", { name: "New app password" }).click();
      const dialog = page.getByTestId("subsonic-create-dialog");
      await dialog.getByLabel("Name").fill(name);
      await dialog.getByRole("button", { name: "Create app password" }).click();
      const secret = (await dialog.getByTestId("subsonic-secret").textContent())!.trim();
      expect(secret).toMatch(/^[a-z2-9]{4}(-[a-z2-9]{4}){5}$/);
      await expect(dialog).toContainText("won’t see it again");
      await dialog.getByRole("button", { name: "Done" }).click();
      await expect(dialog).toBeHidden();

      const mine = (await (await page.request.get("/api/v1/me/subsonic")).json()) as { credentials: Credential[] };
      id = mine.credentials.find((c) => c.name === name)!.id;
      const row = page.getByTestId("subsonic-credential").filter({ hasText: name });
      await expect(row).toContainText(`••••${secret.slice(-4)}`);
      await expect(page.locator("body")).not.toContainText(secret);

      // The password itself, and the older token sign-in (md5 of the password and a salt).
      expect((await rest(page, "ping", { u: username, p: secret })).status).toBe("ok");
      const salt = unique("salt");
      expect((await rest(page, "ping", { u: username, t: createHash("md5").update(secret + salt).digest("hex"), s: salt })).status).toBe("ok");
      await page.reload();
      await expect(row).toContainText("in e2e");

      await row.getByRole("button", { name: `Revoke ${name}` }).click();
      await page.getByRole("alertdialog").getByRole("button", { name: "Revoke app password" }).click();
      await expect(row).toContainText("Revoked");
      const refused = await rest(page, "ping", { u: username, p: secret });
      expect(refused.status).toBe("failed");
      expect(refused.error?.code).toBe(40);

      await row.getByRole("button", { name: `Delete ${name}` }).click();
      await expect(row).toHaveCount(0);
      id = null;
    } finally {
      if (id) {
        const headers = { "X-CSRF-Token": await csrf(page) };
        // Revoke, then delete (a second DELETE removes a revoked credential).
        await page.request.delete(`/api/v1/me/subsonic/credentials/${id}`, { headers });
        await page.request.delete(`/api/v1/me/subsonic/credentials/${id}`, { headers });
      }
      await restore(page, original);
    }
  });

  test("Server settings turn Subsonic apps off and back on", async ({ page }) => {
    const original = await turnOn(page);
    try {
      await page.goto("/settings/server?tab=subsonic");
      await expect(page.getByRole("tab", { name: "Subsonic apps" })).toHaveAttribute("aria-selected", "true");
      const allow = page.getByRole("switch", { name: "Allow Subsonic apps" });
      const save = page.getByRole("button", { name: "Save changes" });
      await expect(allow).toHaveAttribute("aria-checked", "true");
      await expect(page.getByTestId("subsonic-admin-credentials").or(page.getByText("No app passwords or API keys yet"))).toBeVisible();

      await allow.click();
      await save.click();
      await expect(save).toBeDisabled();
      expect(((await (await page.request.get("/api/v1/settings/subsonic")).json()) as { enabled: boolean }).enabled).toBe(false);
      // Every method answers "turned off" (other server processes cache the setting for a few seconds).
      await expect.poll(async () => (await rest(page, "ping", {})).error?.message, { timeout: 15_000 }).toBe("Subsonic apps are turned off on this server.");
      await expect(async () => {
        await page.goto("/settings/subsonic");
        await expect(page.getByTestId("subsonic-off")).toBeVisible({ timeout: 3_000 });
      }).toPass({ timeout: 20_000 });
      await expect(page.getByRole("button", { name: "New app password" })).toHaveCount(0);

      await page.goto("/settings/server?tab=subsonic");
      await expect(allow).toHaveAttribute("aria-checked", "false");
      await allow.click();
      await save.click();
      await expect(save).toBeDisabled();
      expect(((await (await page.request.get("/api/v1/settings/subsonic")).json()) as { enabled: boolean }).enabled).toBe(true);
      // Back on: a request without credentials is refused for that reason again (code 10), not as turned off.
      await expect.poll(async () => (await rest(page, "ping", {})).error?.code, { timeout: 15_000 }).toBe(10);
    } finally {
      await restore(page, original);
    }
  });

  for (const width of [1280, 360] as const) {
    test(`the pages have no serious accessibility findings and fit at ${width}px`, async ({ page }) => {
      const original = await turnOn(page);
      try {
        await page.setViewportSize({ width, height: 800 });
        for (const [path, testId] of [
          ["/settings/subsonic", "subsonic-connect"],
          ["/settings/server?tab=subsonic", "subsonic-settings"],
        ] as const) {
          await page.goto(path);
          await expect(page.getByTestId(testId)).toBeVisible();
          await page.waitForTimeout(400);
          const result = await new AxeBuilder({ page }).withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"]).analyze();
          const blocking = result.violations.filter((v) => v.impact === "serious" || v.impact === "critical");
          expect(blocking.map((v) => `${path}: ${v.id} ${v.help}`)).toEqual([]);
          expect(await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth)).toBeLessThanOrEqual(0);
        }
        // The create dialog too.
        await page.goto("/settings/subsonic");
        await page.getByRole("button", { name: "New API key" }).click();
        const dialog = page.getByTestId("subsonic-create-dialog");
        await expect(dialog.getByLabel("Name")).toBeFocused();
        const result = await new AxeBuilder({ page }).include('[data-testid="subsonic-create-dialog"]').withTags(["wcag2a", "wcag2aa", "wcag21aa", "wcag22aa"]).analyze();
        expect(result.violations.filter((v) => v.impact === "serious" || v.impact === "critical").map((v) => v.id)).toEqual([]);
        await page.keyboard.press("Escape");
        await expect(dialog).toBeHidden();
      } finally {
        await restore(page, original);
      }
    });
  }
});
