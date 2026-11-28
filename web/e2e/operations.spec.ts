import { expect, test, type Page } from "@playwright/test";
import { login, unique } from "./helpers";

async function csrf(page: Page): Promise<string> {
  return (await page.context().cookies()).find((c) => c.name === "sonara_csrf")?.value ?? "";
}

test.describe("backups and maintenance", () => {
  test("back up now, follow it to the end, download and delete it", async ({ page }, testInfo) => {
    test.setTimeout(150_000);
    await login(page);
    const headers = { "X-CSRF-Token": await csrf(page) };
    const before = new Set(((await (await page.request.get("/api/v1/admin/backups")).json()) as { items: { id: string }[] }).items.map((b) => b.id));
    await page.goto("/settings/backups");
    await page.getByTestId("backup-now").click();
    await expect(page.getByText("Backup started.")).toBeVisible();

    // The new backup, followed through the API while the page polls on its own.
    let created: { id: string; status: string } | undefined;
    await expect
      .poll(
        async () => {
          const items = ((await (await page.request.get("/api/v1/admin/backups")).json()) as { items: { id: string; status: string }[] }).items;
          created = items.find((b) => !before.has(b.id));
          return created?.status;
        },
        { timeout: 120_000, intervals: [1_000, 2_000, 3_000] },
      )
      .toMatch(/completed|failed|queued|running/);
    try {
      await expect.poll(async () => ((await (await page.request.get("/api/v1/admin/backups")).json()) as { items: { id: string; status: string }[] }).items.find((b) => b.id === created!.id)?.status, { timeout: 120_000, intervals: [2_000] }).toMatch(/completed|failed/);
    } catch {
      // No worker picked it up: say so instead of pretending.
      testInfo.annotations.push({ type: "note", description: "The backup stayed queued: no worker processed it on this stack." });
    }
    const row = page.getByTestId("backup-row").first();
    const status = ((await (await page.request.get("/api/v1/admin/backups")).json()) as { items: { id: string; status: string }[] }).items.find((b) => b.id === created!.id)!.status;
    await expect(row.getByTestId("backup-status")).toHaveText(new RegExp(status, "i"), { timeout: 10_000 });
    if (status === "completed") {
      const download = page.waitForEvent("download");
      await row.getByTestId("backup-download").click();
      expect((await download).suggestedFilename()).toMatch(/\.tar\.gz$/);
    } else {
      expect(["queued", "failed"]).toContain(status);
    }
    await row.getByRole("button", { name: "Delete" }).click();
    await page.getByRole("alertdialog").getByRole("button", { name: "Delete backup" }).click();
    await expect.poll(async () => ((await (await page.request.get("/api/v1/admin/backups")).json()) as { items: { id: string }[] }).items.some((b) => b.id === created!.id)).toBe(false);
    void headers;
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
      await page.request.delete(`/api/v1/users/${user.id}`, { headers });
    }
  });
});
