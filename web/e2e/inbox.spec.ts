import fs from "node:fs";
import path from "node:path";
import { expect, test, type Page } from "@playwright/test";
import { login } from "./helpers";

/**
 * Phase 12: the Sonara Inbox. Everything here is read-only for the stack: previews never touch files, the
 * dropped test file is removed afterwards and settings are only changed in the form (discarded) or restored.
 */

interface Status {
  enabled: boolean;
  path: string;
  exists: boolean;
  writable: boolean;
  pending: { ready: number; waiting: number; other_files: number; bytes: number };
  quarantined: number;
  problems: string[];
  runnable: boolean;
  folders: { name: string; path: string; main: boolean; watch: { state: string; detail: string | null } }[];
}

async function get<T>(page: Page, p: string): Promise<T> {
  const response = await page.request.get(`/api/v1${p}`);
  expect(response.ok(), `GET ${p}`).toBeTruthy();
  return (await response.json()) as T;
}

/** An audio file from the first library, when the test runs on the same machine as the server. */
function sampleAudio(rootPath: string): string | null {
  if (!fs.existsSync(rootPath)) return null;
  const stack = [rootPath];
  while (stack.length) {
    const dir = stack.pop()!;
    for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
      const full = path.join(dir, entry.name);
      if (entry.isDirectory()) stack.push(full);
      else if (/\.(mp3|flac|ogg|m4a|opus)$/i.test(entry.name)) return full;
    }
  }
  return null;
}

test.describe("inbox", () => {
  test.beforeEach(async ({ page }) => {
    await login(page);
  });

  test("the inbox page shows what the server reports, and a preview of a dropped file explains every decision without moving it", async ({ page }) => {
    test.setTimeout(90_000);
    const status = await get<Status>(page, "/inbox/status");
    await page.goto("/library");
    await page.getByRole("link", { name: "Inbox" }).click();
    await expect(page).toHaveURL(/\/library\/inbox$/);
    const overview = page.getByTestId("inbox-status");
    await expect(overview).toContainText(status.path);
    await expect(overview).toContainText(status.exists ? "Exists" : "Doesn’t exist");
    await expect(overview).toContainText(status.writable ? "Writable" : "Not writable");
    await expect(overview).toContainText(status.enabled ? "Automatic:" : "Automatic processing is off");
    await expect(page.getByTestId("inbox-problems")).toHaveCount(status.problems.length > 0 ? 1 : 0);
    await expect(page.getByTestId("inbox-quarantined")).toContainText(status.quarantined.toLocaleString("en-US"));
    // One card per folder (the inbox, then watched folders), each saying how it is watched when it's continuous.
    await expect(page.getByTestId("inbox-folder")).toHaveCount(status.folders.length);
    for (const folder of status.folders) await expect(overview).toContainText(folder.path);
    const watched = status.folders.filter((f) => f.watch.state !== "off").length;
    await expect(page.getByTestId("inbox-watch")).toHaveCount(watched);
    if (!status.runnable) {
      await expect(page.getByTestId("inbox-preview")).toBeDisabled();
      return;
    }

    // Drop a copy of a library file into the inbox. Even with old timestamps it isn't complete yet: Sonara must see it
    // twice, unchanged, stable_seconds apart, so a preview right away reports it as still arriving and leaves it alone.
    const roots = await get<{ items: { path: string }[] }>(page, "/library/roots");
    const source = roots.items.map((r) => sampleAudio(r.path)).find(Boolean) ?? null;
    const canDrop = status.exists && status.writable && source !== null && fs.existsSync(status.path);
    const dir = path.join(status.path, `e2e-preview-${Date.now().toString(36)}`);
    try {
      if (canDrop) {
        fs.mkdirSync(dir);
        const file = path.join(dir, `E2E ${path.basename(source!)}`);
        fs.copyFileSync(source!, file);
        const old = new Date(Date.now() - 3_600_000);
        fs.utimesSync(file, old, old);
        fs.utimesSync(dir, old, old);
      } else {
        test.info().annotations.push({ type: "note", description: "The inbox folder isn't reachable from the test runner; previewing an empty inbox." });
      }
      await page.reload();
      await page.getByTestId("inbox-preview").click();
      await expect(page).toHaveURL(/\/library\/inbox\/runs\/[0-9a-f-]+$/);
      await expect(page.getByRole("heading", { level: 1, name: "Preview" })).toBeVisible();
      await expect(page.getByTestId("inbox-run-status")).toContainText(/Completed|Failed/, { timeout: 30_000 });
      if (canDrop) {
        const runId = page.url().split("/").pop()!;
        const run = await get<{ counts: Record<string, number>; usage: { destinations?: unknown[] } }>(page, `/inbox/runs/${runId}`);
        const items = await get<{ items: { source_path: string }[] }>(page, `/inbox/items?run_id=${runId}`);
        expect(run.counts.waiting ?? 0).toBeGreaterThanOrEqual(1);
        expect(items.items.some((i) => i.source_path.startsWith(path.basename(dir)))).toBe(false);
        await expect(page.getByTestId("inbox-run-status")).toContainText("still arriving");
        // The preview left the file where it was.
        expect(fs.readdirSync(dir)).toHaveLength(1);
      } else {
        await expect(page.getByText(/No files|Looking at the inbox/)).toBeVisible();
      }
      // Previews can't be rolled back (they never change anything).
      await expect(page.getByRole("button", { name: "Roll back…" })).toHaveCount(0);
      const previewUrl = page.url();

      await page.getByRole("link", { name: "Inbox" }).click();
      await expect(page.getByTestId("inbox-runs").getByRole("link").first()).toContainText("Preview");

      // The preview's report can be deleted (it never touched files), so nothing is left behind.
      await page.goto(previewUrl);
      await page.getByTestId("inbox-delete-preview").click();
      await page.getByRole("button", { name: "Delete preview" }).click();
      await expect(page).toHaveURL(/\/library\/inbox$/);
      expect((await page.request.get(`/api/v1/inbox/runs/${previewUrl.split("/").pop()}`)).status()).toBe(404);
    } finally {
      fs.rmSync(dir, { recursive: true, force: true });
    }

    // The quarantine dashboard filters by reason.
    await page.getByRole("tab", { name: /Quarantine/ }).click();
    await expect(page).toHaveURL(/\?tab=quarantine$/);
    await expect(page.getByTestId("quarantine")).toBeVisible();
    await page.getByRole("combobox", { name: "Reason" }).click();
    await expect(page.getByRole("option", { name: "Uncertain details" })).toBeVisible();
    // Files without a library to go to wait in the inbox, so they aren't a quarantine reason.
    await expect(page.getByRole("option", { name: "No library to import into" })).toHaveCount(0);
    await page.getByRole("option", { name: "Unknown recording" }).click();
    if (status.quarantined === 0) await expect(page.getByText("Nothing quarantined as “Unknown recording”")).toBeVisible();
  });

  test("inbox settings: destinations, rules, templates with chips and a live preview; nothing is left changed", async ({ page }) => {
    const csrf = (await page.context().cookies()).find((c) => c.name === "sonara_csrf")?.value ?? "";
    const original = await get<Record<string, unknown> & { stable_seconds: number }>(page, "/settings/inbox");
    const roots = await get<{ items: { enabled: boolean; managed: boolean; read_only: boolean }[] }>(page, "/library/roots");
    const destinations = roots.items.filter((r) => r.enabled && r.managed && !r.read_only).length;
    try {
      await page.goto("/settings/inbox");
      await expect(page.getByTestId("inbox-settings")).toBeVisible();
      await expect(page.getByRole("switch", { name: "Process the inbox automatically" })).toHaveAttribute("aria-checked", original.enabled ? "true" : "false");
      await expect(page.getByTestId("inbox-no-destination")).toHaveCount(destinations === 0 ? 1 : 0);
      if (destinations === 0) await expect(page.getByRole("button", { name: "Add rule" })).toBeDisabled();
      await expect(page.getByRole("combobox", { name: "Continuous folders are watched with" })).toBeVisible();
      await expect(page.getByTestId("template-music_video")).toHaveValue(String((original.templates as Record<string, string>).music_video));
      await expect(page.getByTestId("template-album")).toBeVisible();

      // Watched folders: the dialog checks the path before asking the server (nothing is created here).
      const folders = await get<{ items: unknown[] }>(page, "/inbox/folders");
      await expect(page.getByTestId("watched-folder")).toHaveCount(folders.items.length);
      await page.getByTestId("watched-folder-add").click();
      const dialog = page.getByTestId("watched-folder-dialog");
      await dialog.getByLabel("Name").fill("E2E downloads");
      await dialog.getByLabel("Folder", { exact: true }).fill("relative/path");
      await dialog.getByRole("button", { name: "Watch folder" }).click();
      await expect(dialog).toContainText("Use an absolute path");
      await dialog.getByRole("button", { name: "Cancel" }).click();
      await expect(dialog).toHaveCount(0);
      expect((await get<{ items: unknown[] }>(page, "/inbox/folders")).items).toHaveLength(folders.items.length);

      // Placeholder chips insert at the caret of the template being edited.
      const def = page.getByTestId("template-default");
      await def.fill("{album}/{title}");
      await def.evaluate((el: HTMLInputElement) => el.setSelectionRange(8, 8));
      await page.getByRole("button", { name: "Insert Year ({year})" }).click();
      await expect(def).toHaveValue("{album}/{year}{title}");
      await page.getByRole("button", { name: "Insert Extension (.{ext})" }).click();
      await expect(def).toHaveValue("{album}/{year}{title}.{ext}");

      // The live preview asks the server where recent tracks would go.
      const preview = page.getByTestId("template-preview");
      await expect(preview.getByRole("listitem").first().or(preview.getByText(/no tracks yet/))).toBeVisible({ timeout: 10_000 });
      await def.fill("{album}/{artist}");
      await expect(preview).toContainText("Every template needs {title}.");

      // Readiness switches the field that matters.
      await page.getByRole("combobox", { name: "A folder is ready when" }).click();
      await page.getByRole("option", { name: "It contains a marker file" }).click();
      await expect(page.getByLabel("Marker file name")).toHaveValue(String(original.marker_name));
      await page.getByRole("button", { name: "Discard changes" }).first().click();
      await expect(def).toHaveValue(String((original.templates as Record<string, string>).default));

      // A harmless change saves through the group (and is put back below).
      await page.getByLabel("Unchanged for").fill(String(original.stable_seconds + 10));
      await page.getByRole("button", { name: "Save changes" }).first().click();
      await expect(page.getByText("Inbox settings saved")).toBeVisible();
      expect((await get<{ stable_seconds: number }>(page, "/settings/inbox")).stable_seconds).toBe(original.stable_seconds + 10);
    } finally {
      expect((await page.request.put("/api/v1/settings/inbox", { data: original, headers: { "X-CSRF-Token": csrf } })).ok()).toBeTruthy();
    }
  });
});
