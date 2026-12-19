import { expect, test, type Page } from "@playwright/test";
import { deleteUserAccount, login, unique } from "./helpers";

/** Settings → Devices: names, groups, and the devices that haven't been used for a long time (Phase 43). */

async function csrf(page: Page): Promise<Record<string, string>> {
  return { "X-CSRF-Token": (await page.context().cookies()).find((c) => c.name === "sonara_csrf")?.value ?? "" };
}

test("a listener names and groups devices, and finds the ones that left the device menu", async ({ page, browser, baseURL }) => {
  test.setTimeout(240_000); // deleting the account may wait for a backup
  await login(page);
  const admin = await csrf(page);
  const username = unique("devices");
  const password = "e2e devices passphrase";
  const made = await page.request.post("/api/v1/users", { data: { username, display_name: "Device owner", password, roles: ["user"] }, headers: admin });
  expect(made.ok(), await made.text()).toBeTruthy();
  const person = ((await made.json()) as { id: string }).id;
  const context = await browser.newContext({ baseURL });
  try {
    const p = await context.newPage();
    // This browser registers once it is signed in. Leaving the page before the answer is there makes it register again,
    // and the first of the two would be hidden beside the old laptop.
    const registered = p.waitForResponse((r) => r.url().endsWith("/api/v1/devices") && r.request().method() === "POST" && r.ok());
    await login(p, username, password);
    const { id } = (await (await registered).json()) as { id: string };
    await expect.poll(() => p.evaluate((own) => Object.values(localStorage).some((v) => String(v).includes(own)), id)).toBe(true);
    await p.goto("/settings/devices");
    const rows = p.getByTestId("device-row");
    await expect(rows.filter({ hasText: "This device" })).toBeVisible({ timeout: 15_000 });

    // 50 devices besides this browser: the one that has been away the longest leaves the list, and isn't deleted
    const headers = await csrf(p);
    for (const name of ["Old laptop", ...Array.from({ length: 49 }, (_, i) => `Player ${i + 1}`)]) {
      const added = await p.request.post("/api/v1/devices", { data: { name, device_type: "desktop" }, headers });
      expect(added.ok(), await added.text()).toBeTruthy();
    }
    await p.reload();
    await expect(rows).toHaveCount(50);
    await expect(p.getByText("Old laptop")).toHaveCount(0);

    // a name and a group
    await p.getByRole("button", { name: "Edit Player 1", exact: true }).click();
    const dialog = p.getByRole("dialog", { name: "Edit device" });
    await dialog.getByLabel("Name").fill("Kitchen radio");
    await dialog.getByLabel("Group").fill("Home");
    await dialog.getByRole("button", { name: "Save" }).click();
    await expect(dialog).toHaveCount(0);
    await expect(p.getByRole("heading", { level: 3, name: "Home" })).toBeVisible();
    await expect(p.getByRole("list", { name: "Devices in Home" }).getByTestId("device-row")).toHaveText(/Kitchen radio/);
    await p.reload();
    await expect(p.getByRole("list", { name: "Devices in Home" })).toContainText("Kitchen radio");

    // the old one is still there, with its name to change
    const hidden = p.getByTestId("hidden-devices");
    await hidden.getByRole("button", { name: "Not used for a long time (1)" }).click();
    await expect(hidden.getByTestId("device-row")).toHaveText(/Old laptop/);
    await hidden.getByRole("button", { name: "Edit Old laptop" }).click();
    await dialog.getByLabel("Name").fill("First laptop");
    await dialog.getByRole("button", { name: "Save" }).click();
    await expect(hidden.getByTestId("device-row")).toHaveText(/First laptop/);
  } finally {
    await context.close();
    const deleted = await deleteUserAccount(page.request, person, admin);
    expect(deleted.ok(), await deleted.text()).toBeTruthy();
  }
});
