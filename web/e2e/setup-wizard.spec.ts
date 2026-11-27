import { expect, test } from "@playwright/test";
import { ADMIN, setupStatus } from "./helpers";

test.describe("first-run setup wizard", () => {
  test("creates the administrator, walks every step and lands in the app", async ({ page, request }) => {
    const status = await setupStatus(request);
    test.skip(status.completed, "Setup is already completed on this server; the wizard can only run once.");
    test.skip(status.admin_exists, "An administrator already exists; run against a fresh server.");

    await page.goto("/");
    await expect(page).toHaveURL(/\/setup$/);

    // 1. Administrator
    await expect(page.getByRole("heading", { name: "Create the administrator" })).toBeVisible();
    await page.getByLabel("Username").fill(ADMIN.username);
    await page.getByLabel(/Display name/).fill(ADMIN.displayName);
    await page.getByLabel("Password", { exact: true }).fill(ADMIN.password);
    await page.getByLabel("Confirm password").fill(ADMIN.password);
    if (status.requires_setup_token) {
      const token = process.env.E2E_SETUP_TOKEN;
      test.skip(!token, "This server requires a setup token; set E2E_SETUP_TOKEN.");
      await page.getByLabel("Setup token").fill(token!);
    }
    await page.getByRole("button", { name: "Create administrator" }).click();

    // 2. Music library — continuing with zero roots is allowed.
    await expect(page.getByRole("heading", { name: "Where is your music?" })).toBeVisible();
    const libraryPath = process.env.E2E_LIBRARY_PATH;
    if (libraryPath) {
      await page.getByRole("button", { name: /Add a library folder/ }).click();
      const dialog = page.getByRole("dialog");
      await dialog.getByRole("textbox", { name: "Name", exact: true }).fill("E2E library");
      await dialog.getByRole("textbox", { name: "Folder", exact: true }).fill(libraryPath);
      await dialog.getByRole("button", { name: "Add folder" }).click();
      await expect(page.getByRole("list", { name: "Library folders" })).toContainText("E2E library");
      await page.getByRole("button", { name: "Continue", exact: true }).click();
    } else {
      await expect(page.getByText("You can continue without a library folder.")).toBeVisible();
      await page.getByRole("button", { name: "Continue without music" }).click();
    }

    // 3. Audio preferences — the organization template preview reflects edits live.
    await expect(page.getByRole("heading", { name: "Audio preferences" })).toBeVisible();
    const template = page.getByLabel("Organization template");
    await template.fill("{artist}/{album}/{track} - {title}");
    await expect(page.getByText("Artist/Album/01 - Title.flac")).toBeVisible();
    await page.getByRole("button", { name: "Save and continue" }).click();

    // 4. Integrations — shown honestly as not part of this build.
    await expect(page.getByRole("heading", { name: "Integrations" })).toBeVisible();
    await page.getByRole("button", { name: "Continue", exact: true }).click();

    // 5. Background processing
    await expect(page.getByRole("heading", { name: "Background processing" })).toBeVisible();
    await page.getByRole("button", { name: "Save and continue" }).click();

    // 6. Review and finish
    await expect(page.getByRole("heading", { name: "Review and finish" })).toBeVisible();
    await expect(page.getByRole("region", { name: "Services" })).toBeVisible();
    await page.getByRole("button", { name: "Finish setup" }).click();

    await expect(page).toHaveURL(/\/$/);
    await expect(page.getByRole("heading", { level: 1, name: new RegExp(`, ${ADMIN.displayName}$`) })).toBeVisible();
    // Home shows real library state: stats once scanned, otherwise the empty/scanning panel.
    await expect(
      page.getByTestId("library-stats").or(page.getByRole("heading", { level: 2, name: /^(Your library is empty|Scanning your library…)$/ })),
    ).toBeVisible();

    const after = await setupStatus(request);
    expect(after.completed).toBe(true);
  });
});
