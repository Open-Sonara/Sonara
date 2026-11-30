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
    // Administrators download from any source unless that's turned off: turn it off to see the refusal they'd get.
    const headers = { "X-CSRF-Token": (await page.context().cookies()).find((c) => c.name === "sonara_csrf")?.value ?? "" };
    const acquisition = (await (await page.request.get("/api/v1/settings/acquisition")).json()) as Record<string, unknown>;
    expect((await page.request.put("/api/v1/settings/acquisition", { data: { ...acquisition, admins_any_source: false }, headers })).ok()).toBeTruthy();
    try {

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
    } finally {
      await page.request.put("/api/v1/settings/acquisition", { data: acquisition, headers });
    }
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

  test("a provider-wide Jamendo grant explains its scopes, needs confirmation, and is revoked", async ({ page }) => {
    await login(page);
    const status = (await (await page.request.get("/api/v1/acquisition/status")).json()) as { providers: { provider: string; name?: string; available?: boolean }[] };
    const jamendo = status.providers.find((p) => p.provider === "jamendo");
    const before = ((await (await page.request.get("/api/v1/acquisition/sources")).json()) as { items: { id: string; provider: string; scope_type: string }[] }).items;
    test.skip(before.some((s) => s.provider === "jamendo" && s.scope_type === "provider"), "A provider-wide Jamendo grant already exists on this server; it isn't touched.");
    const csrf = (await page.context().cookies()).find((c) => c.name === "sonara_csrf")?.value ?? "";
    let createdId: string | null = null;
    try {
      await page.goto("/settings/acquisition");
      // The status lists the new services by name.
      const providers = page.getByTestId("acquisition-status").getByRole("list", { name: "Providers" });
      await expect(providers).toContainText("Jamendo");
      await expect(providers).toContainText("Internet Archive");

      await page.getByRole("button", { name: "Authorize a source" }).click();
      const dialog = page.getByRole("dialog", { name: "Authorize a source" });
      await dialog.getByRole("combobox", { name: "Service" }).click();
      await page.getByRole("option", { name: "Jamendo" }).click();
      // Jamendo's scopes: a track, an artist, or everything.
      await expect(dialog.getByRole("radio", { name: /One track/ })).toBeChecked();
      await expect(dialog.getByRole("radio", { name: /An artist/ })).toBeVisible();
      await expect(dialog.getByRole("radio", { name: /One video/ })).toHaveCount(0);
      await expect(dialog).toContainText("whose artist doesn’t allow downloads are always refused");
      if (jamendo?.available === false) await expect(dialog.getByTestId("source-provider-unavailable")).toContainText("needs a Jamendo client ID (Settings → Integrations → API keys)");

      await dialog.getByRole("radio", { name: /All of Jamendo/ }).click();
      await dialog.getByRole("button", { name: "Authorize" }).click();
      await expect(dialog.getByText("Confirm that you want to authorize everything from Jamendo.")).toBeVisible();
      await dialog.getByRole("checkbox", { name: /everything from Jamendo may be acquired/ }).check();
      const created = page.waitForResponse((r) => r.url().endsWith("/api/v1/acquisition/sources") && r.request().method() === "POST");
      await dialog.getByRole("button", { name: "Authorize" }).click();
      const response = await created;
      expect(response.status()).toBe(201);
      expect(response.request().postDataJSON()).toMatchObject({ scope_type: "provider", provider: "jamendo", confirm_all: true });
      createdId = ((await response.json()) as { id: string }).id;
      await expect(dialog).toBeHidden();

      const row = page.getByRole("list", { name: "Authorized sources" }).getByTestId("authorized-source").filter({ hasText: "All of Jamendo" });
      await expect(row).toContainText("Entire provider");
      await expect(row).toContainText("Jamendo");
      await row.getByRole("button", { name: "Revoke All of Jamendo" }).click();
      await page.getByRole("alertdialog").getByRole("button", { name: "Revoke" }).click();
      await expect(page.getByRole("list", { name: "Authorized sources" }).getByText("All of Jamendo")).toHaveCount(0);
      createdId = null;
    } finally {
      if (createdId) await page.request.delete(`/api/v1/acquisition/sources/${createdId}`, { headers: { "X-CSRF-Token": csrf } });
    }
  });

  test("SoundCloud grants: a track, an artist or everything, and why nothing downloads yet without credentials", async ({ page }) => {
    await login(page);
    const status = (await (await page.request.get("/api/v1/acquisition/status")).json()) as { providers: { provider: string; available?: boolean; reason?: string | null }[] };
    const soundcloud = status.providers.find((p) => p.provider === "soundcloud");
    await page.goto("/settings/acquisition");
    const providers = page.getByTestId("acquisition-status").getByRole("list", { name: "Providers" });
    await expect(providers).toContainText("SoundCloud");
    if (soundcloud?.available === false && soundcloud.reason) await expect(providers.getByTestId("acquisition-provider").filter({ hasText: "SoundCloud" })).toContainText(soundcloud.reason);

    await page.getByRole("button", { name: "Authorize a source" }).click();
    const dialog = page.getByRole("dialog", { name: "Authorize a source" });
    await dialog.getByRole("combobox", { name: "Service" }).click();
    await page.getByRole("option", { name: "SoundCloud" }).click();
    await expect(dialog.getByRole("radio", { name: /One track/ })).toBeChecked();
    await expect(dialog.getByRole("radio", { name: /An artist/ })).toBeVisible();
    await expect(dialog.getByRole("radio", { name: /All of SoundCloud/ })).toBeVisible();
    await expect(dialog).toContainText("made them downloadable");
    if (soundcloud?.available === false && soundcloud.reason) await expect(dialog.getByTestId("source-provider-unavailable")).toContainText(soundcloud.reason.replace(/\.$/, ""));
    await dialog.getByRole("radio", { name: /All of SoundCloud/ }).click();
    await dialog.getByRole("button", { name: "Authorize" }).click();
    await expect(dialog.getByText("Confirm that you want to authorize everything from SoundCloud.")).toBeVisible();
    await dialog.getByRole("button", { name: "Cancel" }).click();
    await expect(dialog).toBeHidden();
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
