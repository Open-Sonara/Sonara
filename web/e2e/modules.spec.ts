import { expect, test, type Page } from "@playwright/test";
import { findAlbum, login, removeModule, unique } from "./helpers";

/**
 * Phase 19: modules and event webhooks. The stack runs no module, so the lifecycle test registers a manifest whose
 * entrypoint doesn't resolve (enable works, health is unhealthy, with the warning shown). Extensions are checked
 * with mocked API answers. Everything created here is removed again.
 */

async function csrf(page: Page): Promise<string> {
  return (await page.context().cookies()).find((c) => c.name === "sonara_csrf")?.value ?? "";
}

function manifest(id: string, name: string) {
  return {
    id,
    name,
    version: "1.0.0",
    description: "Adds an external music scanner to Sonara.",
    author: "Community Developer",
    license: "MIT",
    homepage: "https://example.org",
    repository: "https://github.com/example/sonara-example-module",
    sonara_api_version: "1",
    minimum_sonara_version: "0.1.0",
    runtime: "container",
    capabilities: ["library_scanner", "ui_extension"],
    permissions: ["library:read", "imports:create", "events:subscribe"],
    events: ["track.discovered", "library.scan_completed"],
    entrypoint: "http://example-module:8080",
    config_schema: {
      folder: { type: "string", title: "Folder to scan", required: true },
      token: { type: "string", title: "NAS token", secret: true },
      depth: { type: "integer", title: "Depth", minimum: 1, maximum: 5, default: 2 },
    },
    frontend: {
      sidebar: [{ id: "scanner", title: "Scanner", icon: "folder", source: "/pages/scanner" }],
      dashboard_cards: [{ id: "status", title: "Scanner status", source: "/cards/status", refresh_s: 300 }],
      context_actions: [{ id: "rescan", title: "Rescan folder", targets: ["album"], action: "rescan" }],
    },
  };
}

test.describe("modules", () => {
  test("validate, register, review permissions, enable (unreachable), configure, disable and remove", async ({ page }) => {
    test.setTimeout(120_000);
    await login(page);
    const headers = { "X-CSRF-Token": await csrf(page) };
    const id = `community.e2e.${unique("scanner")}`;
    const name = `E2E Scanner ${id.slice(-6)}`;
    try {
      await page.goto("/settings/modules");
      await expect(page.getByTestId("modules-page")).toBeVisible();
      await page.getByTestId("add-module-button").click();
      const dialog = page.getByTestId("add-module");
      const json = dialog.getByLabel("Manifest JSON");

      // Not JSON at all: said before asking the server.
      await json.fill("{ nope");
      await dialog.getByRole("button", { name: "Check the manifest" }).click();
      await expect(dialog.getByRole("alert")).toContainText("isn’t valid JSON");

      // An invalid manifest: the server's field paths are shown.
      await json.fill(JSON.stringify({ ...manifest("Bad", ""), version: "x", frontend: { sidebar: [{ id: "a", title: "A", source: "nope" }] } }));
      await dialog.getByRole("button", { name: "Check the manifest" }).click();
      const errors = dialog.getByTestId("manifest-errors");
      await expect(errors).toContainText("manifest.id");
      await expect(errors).toContainText("manifest.version");
      await expect(errors).toContainText("manifest.frontend.sidebar.0.source");

      // A valid one: the review, then Register.
      await json.fill(JSON.stringify(manifest(id, name), null, 2));
      await dialog.getByRole("button", { name: "Check the manifest" }).click();
      const review = dialog.getByTestId("manifest-review");
      await expect(review).toContainText(name);
      await expect(review.getByTestId("manifest-compatible")).toBeVisible();
      await expect(review).toContainText("library:read");
      await expect(review).toContainText("Read the library");
      await expect(review).toContainText("library_scanner");
      await expect(review).toContainText("A new track is found");
      await dialog.getByRole("button", { name: "Register" }).click();
      await expect(page).toHaveURL(new RegExp(`/settings/modules/${id.replace(/\./g, "\\.")}$`));
      const modulePage = page.getByTestId("module-page");
      await expect(modulePage).toContainText("Registered");
      await expect(modulePage).toContainText("Community");

      // Enable waits for every permission.
      const enable = page.getByTestId("module-enable");
      await expect(enable).toBeDisabled();
      await expect(page.getByTestId("enable-reason")).toContainText("3 left");
      await page.getByRole("tab", { name: /Permissions/ }).click();
      const perm = (p: string) => page.getByTestId("module-permission").filter({ hasText: p });
      await page.getByRole("button", { name: "Grant library:read" }).click();
      await expect(perm("library:read")).toContainText("Granted");
      await page.getByRole("button", { name: "Grant events:subscribe" }).click();
      await expect(perm("events:subscribe")).toContainText("Granted");
      await expect(enable).toBeDisabled();
      await page.getByRole("button", { name: "Deny imports:create" }).click();
      await expect(perm("imports:create")).toContainText("Denied");
      await expect(enable).toBeEnabled();

      // Enabling works, but example-module doesn't resolve: the warning and an unhealthy state.
      await enable.click();
      await expect(page.getByTestId("module-enable-warning")).toBeVisible({ timeout: 30_000 });
      await expect(modulePage).toContainText("Enabled");
      await expect(modulePage).toContainText("Unhealthy");

      // Settings from config_schema: range checked here, then saved (the module isn't told).
      await page.getByRole("tab", { name: "Settings" }).click();
      const config = page.getByTestId("module-config");
      await config.getByLabel(/Folder to scan/).fill("/nas/music");
      await config.getByLabel(/Depth/).fill("9");
      await config.getByRole("button", { name: "Save settings" }).click();
      await expect(config).toContainText("At most 5.");
      await config.getByLabel(/Depth/).fill("3");
      await config.getByLabel(/NAS token/).fill("e2e-secret-token");
      await expect(config.getByLabel(/NAS token/)).toHaveAttribute("type", "password");
      await config.getByRole("button", { name: "Save settings" }).click();
      await expect(config).toContainText(/Saved, but the module wasn.t told/, { timeout: 30_000 });
      await expect(config.getByLabel(/NAS token/)).toHaveValue("••••••");

      // Health and the log.
      await page.getByRole("tab", { name: "Health" }).click();
      await page.getByRole("button", { name: "Check now" }).click();
      await expect(page.getByTestId("module-health-detail")).toBeVisible({ timeout: 30_000 });
      await page.getByRole("tab", { name: "Log" }).click();
      await expect(page.getByTestId("module-log")).toContainText("lifecycle");

      // Connection details after a confirmation.
      await page.getByRole("tab", { name: "Connection" }).click();
      await page.getByRole("button", { name: "Show connection details" }).click();
      await expect(page.getByRole("alertdialog")).toContainText("audit log");
      await page.getByRole("alertdialog").getByRole("button", { name: "Show them" }).click();
      await expect(page.getByTestId("module-connection")).toContainText("Signing secret");
      await expect(page.getByTestId("module-connection").getByRole("button", { name: /Copy signing secret/ })).toBeVisible();

      // Disable takes effect at once.
      await page.getByRole("button", { name: "Disable", exact: true }).click();
      await expect(page.getByRole("alertdialog")).toContainText("at once");
      await page.getByRole("alertdialog").getByRole("button", { name: "Disable" }).click();
      await expect(modulePage).toContainText("Disabled");

      // Remove, with the data Sonara kept.
      await page.getByRole("button", { name: "Remove", exact: true }).click();
      const remove = page.getByTestId("remove-module");
      await remove.getByLabel("Also remove the data Sonara kept for it (custom field values)").check();
      await remove.getByRole("button", { name: "Remove module" }).click();
      await expect(page).toHaveURL(/\/settings\/modules$/);
      await expect(page.getByTestId("modules-page")).not.toContainText(name);
    } finally {
      await removeModule(page.request, id, headers);
    }
  });

  test("a recognition module that asks to hear audio is reviewed with what recognition:audio means", async ({ page }) => {
    await login(page);
    await page.goto("/settings/modules");
    await page.getByTestId("add-module-button").click();
    const dialog = page.getByTestId("add-module");
    const id = `community.e2e.${unique("recognizer")}`;
    const recognizer: Record<string, unknown> = { ...manifest(id, "E2E Recognizer"), capabilities: ["recognition_provider"], permissions: ["recognition:audio"] };
    for (const key of ["frontend", "events", "config_schema"]) delete recognizer[key];
    await dialog.getByLabel("Manifest JSON").fill(JSON.stringify(recognizer, null, 2));
    // Only checked, never registered: nothing to clean up.
    await dialog.getByRole("button", { name: "Check the manifest" }).click();
    const review = dialog.getByTestId("manifest-review");
    await expect(review).toContainText("recognition:audio");
    await expect(review).toContainText("Receive short audio clips");
    await expect(review).toContainText("recognition_provider");
    await page.keyboard.press("Escape");
  });

  test("extensions render from mocked answers: a sidebar page, a dashboard card, a context action and a custom field", async ({ page }) => {
    test.setTimeout(90_000);
    await login(page);
    const album = await findAlbum(page.request, 1);
    test.skip(!album, "needs an album");
    const albumTracks = (await (await page.request.get(`/api/v1/tracks?album_id=${album!.id}&limit=5`)).json()) as { items: { id: string; title: string }[] };
    const track = albumTracks.items[0];
    const mod = { id: "community.mock.ext", name: "Mock Module", version: "1.0.0", health: "healthy" };
    const actions: unknown[] = [];
    let fieldValue: string | null = "Mock value";
    await page.route("**/api/v1/modules/extensions", (route) =>
      route.fulfill({
        json: {
          items: [
            {
              module: mod,
              sidebar: [{ id: "scanner", title: "Mock scanner", source: "/pages/scanner", key: "module:community.mock.ext:scanner" }],
              settings_panels: [],
              dashboard_cards: [
                { id: "status", title: "Mock status", source: "/cards/status", refresh_s: 300 },
                { id: "broken", title: "Mock broken", source: "/cards/broken", refresh_s: 300 },
              ],
              context_actions: [{ id: "rescan", title: "Mock rescan", targets: ["track", "album"], action: "rescan", confirm: "Rescan this folder now?" }],
              import_providers: [],
              discovery_sections: [],
              metadata_fields: [{ id: "source_note", title: "Source note", entity: "track", type: "text" }],
              rewind_cards: [],
              right_panels: [],
              themes: [],
            },
          ],
        },
      }),
    );
    await page.route("**/api/v1/modules/community.mock.ext/ui/**", (route) => {
      const url = route.request().url();
      if (url.endsWith("/cards/broken")) return route.fulfill({ status: 502, json: { error: { code: "module_unavailable", message: "Mock Module didn’t answer.", details: null, request_id: "x" } } });
      if (url.endsWith("/cards/status"))
        return route.fulfill({ json: { title: "Status", blocks: [{ type: "stats", items: [{ label: "Files", value: "42", hint: "since noon" }] }, { type: "badge", text: "Healthy", tone: "good" }] } });
      return route.fulfill({
        json: {
          title: "Scanner",
          blocks: [
            { type: "heading", text: "Today’s scan" },
            { type: "text", text: "<b>Plain text only</b>" },
            { type: "list", items: [{ title: "Open management", subtitle: "inside Sonara", href: "/manage", badge: "ok" }] },
            { type: "link", text: "Module docs", href: "https://example.org/docs" },
            { type: "table", columns: ["Folder", "Files"], rows: [["/nas", "42"]] },
          ],
        },
      });
    });
    await page.route("**/api/v1/modules/community.mock.ext/actions/rescan", (route) => {
      actions.push(route.request().postDataJSON());
      return route.fulfill({ json: { message: "Mock rescan queued.", blocks: [] } });
    });
    await page.route(`**/api/v1/modules/fields/track/${track.id}`, (route) =>
      route.fulfill({ json: { items: [{ module_id: mod.id, module: mod.name, id: "source_note", label: "Source note", type: "text", description: null, value: fieldValue }] } }),
    );
    await page.route(`**/api/v1/modules/community.mock.ext/fields/source_note/track/${track.id}`, (route) => {
      fieldValue = (route.request().postDataJSON() as { value: string | null }).value;
      return route.fulfill({ status: 204, body: "" });
    });

    // The sidebar destination page.
    await page.goto("/modules/community.mock.ext/scanner");
    const destination = page.getByTestId("module-destination");
    await expect(destination.getByRole("heading", { level: 1, name: "Mock scanner" })).toBeVisible();
    await expect(destination.getByRole("heading", { name: "Today’s scan" })).toBeVisible();
    await expect(destination).toContainText("<b>Plain text only</b>");
    await expect(destination.getByRole("link", { name: "Open management" })).toHaveAttribute("href", "/manage");
    const docs = destination.getByRole("link", { name: /Module docs/ });
    await expect(docs).toHaveAttribute("target", "_blank");
    await expect(docs).toHaveAttribute("rel", "noopener noreferrer");
    await expect(destination.getByRole("cell", { name: "/nas" })).toBeVisible();

    // Dashboard cards in the management center; a failing one says so.
    await page.goto("/manage");
    const card = page.getByTestId("module-card").filter({ hasText: "Mock status" });
    await expect(card).toContainText("42");
    await expect(card).toContainText("Healthy");
    await expect(page.getByTestId("module-card").filter({ hasText: "Mock broken" })).toContainText("Mock Module is unavailable.");

    // A context action on a track, with its confirmation.
    await page.goto(`/albums/${album!.id}`);
    const row = page.getByTestId("track-row").filter({ hasText: track.title }).first();
    await row.getByRole("button", { name: `More actions for ${track.title}` }).click();
    await page.getByRole("menuitem", { name: "Mock rescan" }).click();
    await expect(page.getByRole("alertdialog")).toContainText("Rescan this folder now?");
    await page.getByRole("alertdialog").getByRole("button", { name: "Mock rescan" }).click();
    await expect(page.getByText("Mock rescan queued.")).toBeVisible();
    expect(actions[0]).toMatchObject({ target_type: "track", target_ids: [track.id] });

    // A custom field on the track page, edited.
    await page.goto(`/tracks/${track.id}`);
    const fields = page.getByTestId("module-fields");
    await expect(fields).toContainText("Source note");
    await expect(fields).toContainText("Mock value");
    await fields.getByRole("button", { name: "Edit Source note" }).click();
    await fields.getByLabel("Source note").fill("Edited in e2e");
    await fields.getByRole("button", { name: "Save" }).click();
    await expect(fields).toContainText("Edited in e2e");
    expect(fieldValue).toBe("Edited in e2e");
  });
});

test.describe("event webhooks and module sharing", () => {
  test("create one (secret shown once), edit, toggle and delete; address errors show on the field", async ({ page }) => {
    await login(page);
    const headers = { "X-CSRF-Token": await csrf(page) };
    const name = unique("E2E hook");
    try {
      await page.goto("/settings/developer#event-webhooks");
      const section = page.getByTestId("event-webhooks");
      await page.getByTestId("event-webhook-add").click();
      const dialog = page.getByTestId("event-webhook-dialog");
      await dialog.getByLabel("Name").fill(name);
      await dialog.getByLabel("Address").fill("https://127.0.0.1/hook");
      await dialog.getByRole("checkbox", { name: /Your Rewind is ready/ }).check();
      await expect(dialog.getByRole("group", { name: "Your activity" })).toBeVisible();
      await expect(dialog.getByRole("group", { name: "Library and system" })).toBeVisible();
      await dialog.getByRole("button", { name: "Add webhook" }).click();
      await expect(dialog).toContainText("reserved network");
      await dialog.getByLabel("Address").fill("https://hooks.example.invalid/sonara");
      await dialog.getByRole("button", { name: "Add webhook" }).click();
      const secret = dialog.getByTestId("event-webhook-secret");
      await expect(secret).toContainText("shown once");
      await expect(secret).toContainText("X-Sonara-Signature");
      await expect(secret.getByRole("button", { name: "Copy the signing secret" })).toBeVisible();
      await dialog.getByRole("button", { name: "Done" }).click();

      const row = section.getByTestId("event-webhook").filter({ hasText: name });
      await expect(row).toContainText("hooks.example.invalid");
      await expect(row).toContainText("Your Rewind is ready");

      await row.getByRole("button", { name: "Edit" }).click();
      await dialog.getByLabel("Name").fill(`${name} edited`);
      await dialog.getByRole("checkbox", { name: /You create a playlist/ }).check();
      await dialog.getByRole("button", { name: "Save" }).click();
      const edited = section.getByTestId("event-webhook").filter({ hasText: `${name} edited` });
      await expect(edited).toContainText("2 events");

      await edited.getByRole("switch", { name: `${name} edited on` }).click();
      await expect(edited).toContainText("Off");
      await edited.getByRole("switch", { name: `${name} edited on` }).click();
      await expect(edited).toContainText("On");

      await edited.getByRole("button", { name: "Deliveries" }).click();
      await expect(edited).toContainText("No deliveries yet.");

      await edited.getByRole("button", { name: "Delete" }).click();
      await page.getByRole("alertdialog").getByRole("button", { name: "Delete webhook" }).click();
      await expect(edited).toHaveCount(0);
    } finally {
      const left = (await (await page.request.get("/api/v1/me/event-webhooks")).json()) as { items: { id: string; name: string }[] };
      for (const h of left.items.filter((x) => x.name.startsWith(name))) await page.request.delete(`/api/v1/me/event-webhooks/${h.id}`, { headers });
    }
  });

  test("Settings → Privacy: share my activity with modules, off by default", async ({ page }) => {
    await login(page);
    const headers = { "X-CSRF-Token": await csrf(page) };
    const before = (await (await page.request.get("/api/v1/me/module-sharing")).json()) as { share_activity: boolean };
    try {
      await page.goto("/settings/privacy");
      const toggle = page.getByRole("switch", { name: "Share my activity with modules" });
      await expect(toggle).toHaveAttribute("aria-checked", String(before.share_activity));
      await toggle.click();
      await expect.poll(async () => ((await (await page.request.get("/api/v1/me/module-sharing")).json()) as { share_activity: boolean }).share_activity).toBe(!before.share_activity);
      await toggle.click();
      await expect.poll(async () => ((await (await page.request.get("/api/v1/me/module-sharing")).json()) as { share_activity: boolean }).share_activity).toBe(before.share_activity);
    } finally {
      await page.request.put("/api/v1/me/module-sharing", { data: before, headers });
    }
  });
});
