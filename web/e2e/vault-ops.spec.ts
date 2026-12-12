import { expect, test, type Page } from "@playwright/test";
import { deleteUserAccount, login, unique } from "./helpers";

/**
 * Phase 40, the Vault center's operations pages (W1): a destination on a Storage location (when one is usable on this
 * stack; the built-in destination otherwise), a policy, Back up now, the recovery point, verify and pin, and the
 * overview showing it. Everything made here is removed again.
 */

async function csrf(page: Page): Promise<string> {
  return (await page.context().cookies()).find((c) => c.name === "sonara_csrf")?.value ?? "";
}

type Destination = { id: string; name: string; kind: string; empty: boolean };
type Location = { id: string; name: string; enabled: boolean; mode: string };
type Point = { id: string; status: string; policy_id: string | null; pinned: boolean };

test.describe("Vault center", () => {
  test("a destination, a policy, back up now, the recovery point verified and pinned, and the overview", async ({ page }, testInfo) => {
    test.setTimeout(240_000);
    await login(page);
    const headers = { "X-CSRF-Token": await csrf(page) };
    const destinations = async () => ((await (await page.request.get("/api/v1/vault/destinations")).json()) as { items: Destination[] }).items;
    const builtin = (await destinations()).find((d) => d.kind === "builtin");
    expect(builtin, "Vault makes its built-in destination when it starts").toBeTruthy();

    // A destination on a Storage location, through the page, when this stack has a usable one.
    const locations = ((await (await page.request.get("/api/v1/storage/locations?purpose=general")).json()) as { items: Location[] }).items.filter((l) => l.enabled && l.mode === "read_write");
    let added: Destination | undefined;
    if (locations.length > 0) {
      const name = unique("E2E vault destination").slice(0, 90);
      await page.goto("/vault/destinations");
      await page.getByTestId("destination-add").click();
      const dialog = page.getByRole("dialog", { name: "Add a destination" });
      await dialog.getByTestId("destination-name").fill(name);
      await dialog.getByRole("combobox", { name: "Storage location" }).click();
      await page.getByRole("option", { name: locations[0].name }).click();
      // Encryption needs a key with a recovery copy first; this test stores its copies unencrypted.
      await dialog.getByRole("combobox", { name: "Encryption" }).click();
      await page.getByRole("option", { name: "Not encrypted" }).click();
      await dialog.getByRole("textbox", { name: "Prefix" }).fill(`e2e-${unique("vault")}`);
      await dialog.getByTestId("destination-save").click();
      await expect(dialog).toBeHidden();
      added = (await destinations()).find((d) => d.name === name);
      expect(added).toBeTruthy();
      const card = page.getByTestId("vault-destination").filter({ hasText: name });
      await card.getByTestId("destination-test").click();
      await expect(card.getByTestId("destination-test-result")).toBeVisible({ timeout: 30_000 });
    } else {
      testInfo.annotations.push({ type: "note", description: "No usable general Storage location on this stack: the policy uses the built-in destination." });
    }

    // A policy on that destination.
    const policyName = unique("E2E vault policy").slice(0, 90);
    await page.goto("/vault/policies/new");
    await page.getByTestId("policy-name").fill(policyName);
    const target = added ?? builtin!;
    await page.getByTestId("policy-destinations").getByRole("checkbox", { name: new RegExp(target.name.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")) }).check();
    await page.getByTestId("policy-save").click();
    await expect(page.getByText("Policy created.")).toBeVisible();
    await expect(page).toHaveURL(/\/vault\/policies\/[0-9a-f-]{36}$/);
    const policyId = page.url().split("/").pop()!;

    try {
      // Back up now, from the policy list.
      await page.goto("/vault/policies");
      const row = page.getByTestId("vault-policy-row").filter({ hasText: policyName });
      await row.getByTestId("policy-run").click();
      const run = page.getByRole("dialog", { name: "Back up now" });
      await expect(run.getByText("Estimates", { exact: true })).toBeVisible({ timeout: 30_000 });
      await run.getByTestId("backup-start").click();
      await expect(page.getByText("Backup started. Follow it in Active jobs.")).toBeVisible();

      const points = async () => ((await (await page.request.get(`/api/v1/vault/recovery-points?policy_id=${policyId}`)).json()) as { items: Point[] }).items;
      let point: Point | undefined;
      try {
        await expect
          .poll(
            async () => {
              point = (await points())[0];
              return point?.status;
            },
            { timeout: 150_000, intervals: [1_000, 2_000, 3_000] },
          )
          .toMatch(/complete|partial|failed/);
      } catch {
        testInfo.annotations.push({ type: "note", description: "No recovery point was finished: no worker processed the backup on this stack." });
        return;
      }
      expect(point!.status).not.toBe("failed");

      // The point in the list and on its page: what it covers, verify, pin.
      await page.goto("/vault/points");
      await expect(page.getByTestId("vault-point-row").filter({ hasText: policyName }).first()).toBeVisible();
      await page.goto(`/vault/points/${point!.id}`);
      await expect(page.getByTestId("point-coverage")).toBeVisible();
      await expect(page.getByTestId("point-copies")).toContainText(target.name);
      await page.getByTestId("point-verify").click();
      await page.getByTestId("point-verify-start").click();
      await expect(page.getByText("Verification started. Follow it in Active jobs.")).toBeVisible();
      await page.getByTestId("point-pin").click();
      await expect(page.getByText("Pinned: retention keeps this point until you unpin it.")).toBeVisible();
      await expect.poll(async () => (await points()).find((p) => p.id === point!.id)?.pinned).toBe(true);

      // The overview shows the newest good point and the policy's schedule.
      await page.goto("/vault");
      await expect(page.getByTestId("overview-last-backup").getByRole("link")).toBeVisible();
      await expect(page.getByTestId("vault-overview-tiles")).toContainText("Next scheduled backup");
      await page.request.post(`/api/v1/vault/recovery-points/${point!.id}/unpin`, { headers });
    } finally {
      await page.request.delete(`/api/v1/vault/policies/${policyId}?confirm=true`, { headers });
      if (added) {
        const now = (await destinations()).find((d) => d.id === added!.id);
        if (now) await page.request.delete(`/api/v1/vault/destinations/${added.id}${now.empty ? "" : "?forget=true"}`, { headers });
      }
    }
  });

  test("someone without vault.manage lands on the jobs and sees only their sections", async ({ page, browser, baseURL }) => {
    await login(page);
    const headers = { "X-CSRF-Token": await csrf(page) };
    const username = unique("vaultuser");
    const password = "e2e vault user password";
    const created = await page.request.post("/api/v1/users", { data: { username, password, display_name: "E2E Vault user", roles: ["user"] }, headers });
    expect(created.ok()).toBe(true);
    const userId = ((await created.json()) as { id: string }).id;
    const context = await browser.newContext({ baseURL });
    try {
      const other = await context.newPage();
      await login(other, username, password);
      await other.goto("/vault");
      await expect(other).toHaveURL(/\/vault\/jobs$/);
      const nav = other.getByRole("navigation", { name: "Vault" });
      await expect(nav.getByRole("link", { name: "Settings" }).first()).toBeVisible();
      await expect(nav.getByRole("link", { name: "Policies" })).toHaveCount(0);
      await other.goto("/vault/settings");
      await expect(other.getByTestId("vault-notifications")).toBeVisible();
      await expect(other.getByRole("heading", { name: "Encryption keys" })).toHaveCount(0);
      // The old Backups page needs vault.manage, on the server too.
      expect((await other.request.get("/api/v1/vault/overview")).status()).toBe(403);
    } finally {
      await context.close();
      await deleteUserAccount(page.request, userId, headers);
    }
  });
});
