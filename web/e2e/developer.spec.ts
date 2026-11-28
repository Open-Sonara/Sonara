import { expect, test, type Page } from "@playwright/test";
import { login, unique } from "./helpers";

/** Phase 14: API keys, widgets and the public profile. Everything created here is revoked or reset. */

async function csrf(page: Page): Promise<string> {
  return (await page.context().cookies()).find((c) => c.name === "sonara_csrf")?.value ?? "";
}

test.describe("developer access", () => {
  test.beforeEach(async ({ page }) => {
    await login(page);
  });

  test("an API key is shown once, works within its scope and stops working when revoked", async ({ page, playwright, baseURL }) => {
    const name = unique("E2E key");
    let keyId: string | null = null;
    try {
      await page.goto("/settings/developer");
      await page.getByRole("button", { name: "New API key" }).click();
      const dialog = page.getByTestId("create-key-dialog");
      await dialog.getByLabel("Name").fill(name);
      await expect(dialog.getByRole("checkbox", { name: /Read playback/ })).toBeChecked();
      await dialog.getByRole("button", { name: "Create key" }).click();
      const token = (await dialog.getByTestId("new-key-token").textContent())!.trim();
      expect(token).toMatch(/^snr_/);
      await expect(dialog).toContainText("won’t see it again");
      await dialog.getByRole("button", { name: "Done" }).click();

      const keys = (await (await page.request.get("/api/v1/me/api-keys")).json()) as { items: { id: string; name: string; revoked_at: string | null }[] };
      keyId = keys.items.find((k) => k.name === name)!.id;
      const outside = await playwright.request.newContext({ baseURL, extraHTTPHeaders: { Authorization: `Bearer ${token}` } });
      expect((await outside.get("/api/v1/me/now-playing")).status()).toBe(200);
      expect((await outside.get("/api/v1/playlists")).status()).toBe(403);

      const row = page.getByTestId("api-key").filter({ hasText: name });
      await expect(row).toContainText("Read playback");
      await row.getByRole("button", { name: `Revoke ${name}` }).click();
      await page.getByRole("button", { name: "Revoke key" }).click();
      await expect(row).toContainText("Revoked");
      expect((await outside.get("/api/v1/me/now-playing")).status()).toBe(401);
      await outside.dispose();
    } finally {
      if (keyId) await page.request.delete(`/api/v1/me/api-keys/${keyId}`, { headers: { "X-CSRF-Token": await csrf(page) } });
    }
  });

  test("a widget: live preview, embed codes from its token only, and revoking it", async ({ page }) => {
    const name = unique("E2E widget");
    let widgetId: string | null = null;
    try {
      await page.goto("/settings/developer");
      await page.getByRole("button", { name: "New widget" }).click();
      const dialog = page.getByTestId("widget-dialog");
      await expect(dialog.getByTestId("widget-preview").getByRole("img")).toHaveAttribute("src", /^data:image\/svg\+xml/);
      await dialog.getByLabel("Name").fill(name);
      const preview = page.waitForResponse((r) => r.url().endsWith("/api/v1/me/widgets/preview") && r.request().method() === "POST");
      await dialog.getByRole("combobox", { name: "Layout" }).click();
      await page.getByRole("option", { name: "Compact" }).click();
      expect(((await preview).request().postDataJSON() as { options: { layout: string } }).options.layout).toBe("compact");
      await dialog.getByLabel(/Allowed domains/).fill("bad_domain");
      await expect(dialog).toContainText("Not host names: bad_domain");
      await dialog.getByLabel(/Allowed domains/).fill("example.com");
      await dialog.getByRole("button", { name: "Create widget" }).click();

      const row = page.getByTestId("widget").filter({ hasText: name });
      await expect(row).toContainText("compact, 360 × 88 · example.com");
      await row.getByRole("button", { name: `Embed codes for ${name}` }).click();
      const svg = await row.getByTestId("widget-code-markdown").textContent();
      expect(svg).toMatch(/^!\[Now playing\]\(.+\/api\/v1\/public\/widgets\/wgt_[^)]+\.svg\)$/);
      const json = (await row.getByTestId("widget-code-json").textContent())!;
      for (const id of ["iframe", "obs", "script", "png"]) await expect(row.getByTestId(`widget-code-${id}`)).toContainText("/api/v1/public/widgets/wgt_");
      const widgets = (await (await page.request.get("/api/v1/me/widgets")).json()) as { items: { id: string; name: string }[] };
      widgetId = widgets.items.find((w) => w.name === name)!.id;
      expect((await page.request.get(json.replace(/^https?:\/\/[^/]+/, ""))).status()).toBe(200);

      await row.getByRole("button", { name: `Revoke ${name}` }).click();
      await page.getByRole("button", { name: "Revoke widget" }).click();
      await expect(row).toContainText("Revoked");
      expect((await page.request.get(json.replace(/^https?:\/\/[^/]+/, ""))).status()).toBe(404);
    } finally {
      if (widgetId) await page.request.delete(`/api/v1/me/widgets/${widgetId}`, { headers: { "X-CSRF-Token": await csrf(page) } });
    }
  });

  test("a public handle shares only what's switched on, and is removed afterwards", async ({ page, playwright, baseURL }) => {
    const original = await (await page.request.get("/api/v1/me/public-profile")).json();
    const handle = unique("e2e").replace(/[^a-z0-9_-]/g, "").slice(0, 30);
    const anonymous = await playwright.request.newContext({ baseURL });
    try {
      await page.goto("/settings/privacy");
      const section = page.getByTestId("public-profile");
      await expect(section.getByRole("switch", { name: "Share what I’m playing" })).toBeDisabled();
      await section.getByLabel("Public handle").fill("-bad");
      await section.getByRole("button", { name: "Save" }).click();
      await expect(section).toContainText("starting with a letter or digit");
      await section.getByLabel("Public handle").fill(handle);
      await section.getByRole("button", { name: "Save" }).click();
      await expect(page.getByText(`Your handle is “${handle}”.`)).toBeVisible();
      await expect(page.getByTestId("public-urls")).toContainText(`/api/v1/public/users/${handle}/now-playing`);
      expect((await anonymous.get(`/api/v1/public/users/${handle}/now-playing`)).status()).toBe(404);
      await section.getByRole("switch", { name: "Share what I’m playing" }).click();
      await expect(section.getByRole("switch", { name: "Share what I’m playing" })).toHaveAttribute("aria-checked", "true");
      expect((await anonymous.get(`/api/v1/public/users/${handle}/now-playing`)).status()).toBe(200);
      await page.getByTestId("private-session").getByRole("button", { name: "Start private session" }).click();
      await expect(page.getByTestId("private-session")).toContainText("Private until");
    } finally {
      await anonymous.dispose();
      const headers = { "X-CSRF-Token": await csrf(page) };
      const { handle: h, now_playing, history, statistics, hide_explicit, hidden_artist_ids, hidden_playlist_ids } = original;
      const restore = { handle: h, now_playing, history, statistics, hide_explicit, hidden_artist_ids, hidden_playlist_ids, private_minutes: 0 };
      expect((await page.request.put("/api/v1/me/public-profile", { data: restore, headers })).ok()).toBeTruthy();
    }
  });

  test("the developer guide has JavaScript and Python examples for the event stream", async ({ page }) => {
    await page.goto("/settings/developer/docs");
    const docs = page.getByTestId("developer-docs");
    await expect(docs.getByRole("heading", { name: /^Python/ })).toBeVisible();
    await expect(docs).toContainText("pip install httpx websockets");
    await expect(docs).toContainText("/api/v1/me/now-playing");
    await expect(docs).toContainText("\"type\": \"subscribe\", \"channels\": [\"playback\"], \"since\": seq");
  });
});
