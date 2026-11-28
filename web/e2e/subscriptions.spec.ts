import { expect, test } from "@playwright/test";
import { login, unique } from "./helpers";

test.describe("subscriptions", () => {
  test("subscribes to a playlist, records the first sync, edits it and unsubscribes keeping the playlist", async ({ page }) => {
    await login(page);
    const name = unique("E2E subscription");
    const url = `https://www.youtube.com/playlist?list=PLe2e${Date.now().toString(36)}`;

    // Create from Imports → Subscriptions.
    await page.goto("/imports?tab=subscriptions");
    await page.getByRole("button", { name: "New subscription" }).first().click();
    const dialog = page.getByRole("dialog", { name: "New subscription" });
    await dialog.getByRole("textbox", { name: "Playlist, channel or feed link" }).fill(url);
    await dialog.getByRole("textbox", { name: /^Name/ }).fill(name);
    const dontDownload = dialog.getByRole("radio", { name: /Don’t download/ });
    if (await dontDownload.count()) await dontDownload.click(); // keep the test from authorizing a source
    await dialog.getByRole("button", { name: "Subscribe" }).click();
    await expect(dialog).toBeHidden();

    // Listed, then open it.
    const row = page.getByTestId("subscription-row").filter({ hasText: name });
    await expect(row).toBeVisible();
    await row.getByRole("link", { name }).click();
    await expect(page).toHaveURL(/\/subscriptions\/[0-9a-f-]+$/);
    await expect(page.getByTestId("subscription-title")).toHaveText(name);

    // The first sync runs in the worker; without network it fails and the error is shown.
    await expect(page.getByTestId("sync-run").first()).toHaveAttribute("data-state", /^(completed|failed)$/, { timeout: 60_000 });
    if ((await page.getByTestId("sync-run").first().getAttribute("data-state")) === "failed") {
      await expect(page.getByTestId("subscription-error")).toBeVisible();
    }
    const playlistHref = await page.getByTestId("subscription-playlist").getAttribute("href");
    expect(playlistHref).toMatch(/^\/playlists\/[0-9a-f-]+$/);

    // Edit the schedule.
    const settings = page.getByRole("region", { name: "Settings" });
    await settings.getByRole("combobox", { name: "Check for new tracks" }).click();
    await page.getByRole("option", { name: "Weekly" }).click();
    const saved = page.waitForResponse((r) => /\/subscriptions\/[0-9a-f-]+$/.test(r.url()) && r.request().method() === "PATCH");
    await settings.getByRole("button", { name: "Save changes" }).click();
    expect((await saved).ok()).toBeTruthy();
    await expect(page.getByTestId("subscription-schedule")).toContainText("Weekly");

    // The mirrored playlist is read-only and links back to the subscription.
    await page.goto(playlistHref!);
    await expect(page.getByTestId("source-managed-banner")).toBeVisible();
    await page.getByRole("link", { name: "Manage subscription" }).click();
    await expect(page.getByTestId("subscription-title")).toHaveText(name);

    // Unsubscribe, keeping the playlist (the default).
    await page.getByRole("button", { name: "Unsubscribe" }).click();
    const confirm = page.getByRole("dialog", { name: /Unsubscribe from/ });
    await expect(confirm.getByRole("radio", { name: /Keep the playlist/ })).toBeChecked();
    await confirm.getByRole("button", { name: "Unsubscribe" }).click();
    await expect(page).toHaveURL(/\/imports\?tab=subscriptions$/);
    await expect(page.getByTestId("subscription-row").filter({ hasText: name })).toHaveCount(0);

    // The playlist is now an ordinary, editable playlist.
    await page.goto(playlistHref!);
    await expect(page.getByTestId("playlist-title")).toHaveText(name);
    await expect(page.getByTestId("source-managed-banner")).toHaveCount(0);
    await page.getByRole("button", { name: `More actions for ${name}` }).click();
    await expect(page.getByRole("menuitem", { name: "Edit details" })).toBeVisible();

    // Clean up.
    await page.getByRole("menuitem", { name: "Delete" }).click();
    await page.getByRole("alertdialog").getByRole("button", { name: "Delete playlist" }).click();
    await expect(page).toHaveURL(/\/library\?tab=playlists$/);
  });
});
