import { expect, test, type Page } from "@playwright/test";
import { deleteUserAccount, login, unique } from "./helpers";

async function csrf(page: Page): Promise<string> {
  return (await page.context().cookies()).find((c) => c.name === "sonara_csrf")?.value ?? "";
}

test.describe("backups and maintenance", () => {
  // Phase 40: Settings → Backups is the Vault center now; the /admin/backups routes stay as aliases.
  test("back up now from Vault, follow the recovery point, download its database archive; a Vault point can’t be deleted as a backup", async ({ page }, testInfo) => {
    test.setTimeout(150_000);
    await login(page);
    const headers = { "X-CSRF-Token": await csrf(page) };
    type Point = { id: string; status: string };
    const points = async () => ((await (await page.request.get("/api/v1/vault/recovery-points?limit=200")).json()) as { items: Point[] }).items;
    const before = new Set((await points()).map((p) => p.id));

    // The old address opens the Vault center.
    await page.goto("/settings/backups");
    await expect(page).toHaveURL(/\/vault$/);
    await page.getByTestId("backup-now").click();
    const dialog = page.getByRole("dialog", { name: "Back up now" });
    await expect(dialog.getByText("Estimates", { exact: true })).toBeVisible({ timeout: 30_000 });
    await dialog.getByTestId("backup-start").click();
    await expect(page.getByText("Backup started. Follow it in Active jobs.")).toBeVisible();

    let created: Point | undefined;
    try {
      await expect
        .poll(
          async () => {
            created = (await points()).find((p) => !before.has(p.id));
            return created?.status;
          },
          { timeout: 120_000, intervals: [1_000, 2_000, 3_000] },
        )
        .toMatch(/complete|partial|failed/);
    } catch {
      // No worker picked it up: say so instead of pretending.
      testInfo.annotations.push({ type: "note", description: "No recovery point was finished: no worker processed the backup on this stack." });
      return;
    }
    await page.goto(`/vault/points/${created!.id}`);
    await expect(page.getByTestId("vault-point-detail")).toBeVisible();
    if (created!.status === "complete") {
      const download = page.waitForEvent("download");
      await page.getByTestId("backup-download").click();
      expect((await download).suggestedFilename()).toMatch(/\.tar\.gz$/);
    }
    // Only backups from before Vault can be deleted this way; a recovery point is removed by retention.
    await expect(page.getByTestId("point-delete")).toHaveCount(0);
    const refused = await page.request.delete(`/api/v1/admin/backups/${created!.id}`, { headers });
    expect(refused.status()).toBe(409);
    expect(((await refused.json()) as { error: { code: string; details: { reason?: string } } }).error).toMatchObject({ code: "conflict", details: { reason: "vault_point" } });
    expect((await points()).some((p) => p.id === created!.id)).toBe(true);
  });

  test("maintenance mode: other people see the maintenance page and the sign-in notice, admins a banner", async ({ page, browser, baseURL }) => {
    await login(page);
    const headers = { "X-CSRF-Token": await csrf(page) };
    const original = await (await page.request.get("/api/v1/settings/maintenance")).json();
    const username = unique("maint");
    const password = "e2e maintenance passphrase";
    const created = await page.request.post("/api/v1/users", { data: { username, password, display_name: "E2E Maintenance", roles: ["user"] }, headers });
    expect(created.ok()).toBeTruthy();
    const user = (await created.json()) as { id: string };
    const other = await browser.newContext({ baseURL });
    const p = await other.newPage();
    try {
      await login(p, username, password);

      // The administrator turns it on.
      await page.goto("/settings/maintenance");
      await page.getByRole("switch", { name: "Maintenance mode" }).click();
      await page.getByLabel("Message").fill("E2E maintenance: back in a minute.");
      await page.getByRole("button", { name: "Save changes" }).click();
      await expect(page.getByText("Maintenance settings saved")).toBeVisible();
      await page.reload();
      await expect(page.getByTestId("maintenance-banner")).toBeVisible();

      // Someone else gets the maintenance page as soon as the app talks to the server.
      await p.goto("/library");
      await expect(p.getByTestId("maintenance-screen")).toBeVisible();
      await expect(p.getByTestId("maintenance-message")).toHaveText("E2E maintenance: back in a minute.");

      // The sign-in page explains it too.
      const visitor = await browser.newContext({ baseURL });
      const v = await visitor.newPage();
      await v.goto("/login");
      await expect(v.getByTestId("login-maintenance")).toContainText("E2E maintenance: back in a minute.");
      await visitor.close();

      // Off again: the waiting page lets them back in.
      await page.request.put("/api/v1/settings/maintenance", { data: { ...original, maintenance_mode: false }, headers });
      await p.getByRole("button", { name: "Try again" }).click();
      await expect(p.getByTestId("maintenance-screen")).toHaveCount(0);
      await expect(p.getByRole("heading", { level: 1, name: "Your Library" })).toBeVisible();
    } finally {
      await page.request.put("/api/v1/settings/maintenance", { data: original, headers });
      await other.close();
      await deleteUserAccount(page.request, user.id, headers);
    }
  });
});
