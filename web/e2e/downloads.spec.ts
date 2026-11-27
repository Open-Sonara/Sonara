import { expect, test } from "@playwright/test";
import { login, unique } from "./helpers";

/** A syntactically valid video id that no grant covers. */
function videoUrl(): string {
  const id = `e2e${Date.now().toString(36)}`.padEnd(11, "x").slice(0, 11);
  return `https://www.youtube.com/watch?v=${id}`;
}

test.describe("downloads and authorized sources", () => {
  test("shows the empty state and refuses an unauthorized source", async ({ page }) => {
    await login(page);
    const existing = (await (await page.request.get("/api/v1/downloads")).json()) as { items: unknown[] };

    await page.goto("/downloads");
    await expect(page.getByRole("heading", { level: 1, name: "Downloads" })).toBeVisible();
    if (existing.items.length === 0) {
      await expect(page.getByText("No downloads yet")).toBeVisible();
      await expect(page.getByText(/only from videos, playlists or channels an administrator has\s+authorized/)).toBeVisible();
    }

    await page.getByRole("button", { name: "Add download" }).first().click();
    const dialog = page.getByRole("dialog", { name: "Add a download" });
    await dialog.getByRole("textbox", { name: "Video link" }).fill(videoUrl());
    const refused = page.waitForResponse((r) => r.url().endsWith("/api/v1/downloads") && r.request().method() === "POST");
    await dialog.getByRole("button", { name: "Add download" }).click();
    expect((await refused).status()).toBe(403);
    await expect(dialog.getByTestId("not-authorized")).toContainText("This source isn’t authorized");
    await expect(dialog.getByRole("link", { name: /Settings → Acquisition/ })).toBeVisible();
  });

  test("authorizes a video source in settings and revokes it", async ({ page }) => {
    await login(page);
    const label = unique("E2E video");
    await page.goto("/settings/acquisition");
    await expect(page.getByTestId("acquisition-status")).toBeVisible();

    await page.getByRole("button", { name: "Authorize a source" }).click();
    const dialog = page.getByRole("dialog", { name: "Authorize a source" });
    await dialog.getByRole("radio", { name: /One video/ }).click();
    await dialog.getByRole("textbox", { name: "Link" }).fill(videoUrl());
    await dialog.getByRole("textbox", { name: /^Label/ }).fill(label);
    await dialog.getByRole("button", { name: "Authorize" }).click();
    await expect(dialog).toBeHidden();

    const list = page.getByRole("list", { name: "Authorized sources" });
    await expect(list).toContainText(label);

    await list.getByRole("button", { name: `Revoke ${label}` }).click();
    await page.getByRole("alertdialog").getByRole("button", { name: "Revoke" }).click();
    await expect(page.getByText(label)).toHaveCount(0);
  });

  test("an entire-provider grant needs explicit confirmation", async ({ page }) => {
    await login(page);
    await page.goto("/settings/acquisition");
    await page.getByRole("button", { name: "Authorize a source" }).click();
    const dialog = page.getByRole("dialog", { name: "Authorize a source" });
    await dialog.getByRole("radio", { name: /All of YouTube/ }).click();
    await dialog.getByRole("button", { name: "Authorize" }).click();
    await expect(dialog.getByText("Confirm that you want to authorize everything from YouTube.")).toBeVisible();
    await dialog.getByRole("button", { name: "Cancel" }).click();
  });
});
