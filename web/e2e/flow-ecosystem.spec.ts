import { readFile } from "node:fs/promises";
import { expect, test } from "@playwright/test";
import { login, unique, waitForLibrary } from "./helpers";
import { createWorkflow, csrf, deleteWorkflow, edge, getWorkflow, graph, node } from "./flow-helpers";

/**
 * Phase 29: sharing workflows. Export from the list's menu writes a file without this server's ids or secrets;
 * importing that file shows the review and the workflow arrives switched off and unpublished, with its "change
 * locked metadata" option turned off; filling in what the review asks for lets it publish. Templates come from the
 * registry the server reads: when it offers some, one is used through the same review; when it offers none (CI's
 * stack configures no registry, and the official index carries workflow templates only once they're signed), the
 * page's empty state is checked and the rest is skipped with that reason.
 */

interface FlowFile {
  format: string;
  name: string;
  graph: { nodes: { id: string; type: string; config: Record<string, unknown> }[] };
  needs_setup: { node_id: string | null; field: string }[];
  requires: { permissions: string[] };
}

test.describe("Sonara Flow export, import and templates", () => {
  test.beforeEach(async ({ page }) => {
    await login(page);
  });

  test("export, then import: the review, switched off and unpublished, and it publishes once its fields are filled in", async ({ page }) => {
    await waitForLibrary(page.request, 1);
    const headers = { "X-CSRF-Token": await csrf(page) };
    const me = (await (await page.request.get("/api/v1/auth/me")).json()) as { id?: string; user?: { id: string } };
    const myId = me.user?.id ?? me.id ?? "";
    const playlist = (await (await page.request.post("/api/v1/playlists", { data: { name: unique("E2E export target") }, headers })).json()) as { id: string };
    const name = unique("E2E export");
    let sourceId: string | null = null;
    let importedId: string | null = null;
    try {
      const g = graph(
        [
          node("start", "trigger.manual", { entity: "track" }),
          node("ask", "logic.approval", { message: "Add {{ track.title }}?", approvers: "users", users: [myId] }, "Ask me"),
          node("add", "action.playlist.add_track", { playlist_id: playlist.id }, "Add to my playlist"),
          node("retitle", "action.library.update_metadata", { changes: { title: "{{ track.title }}" }, change_locked: true }, "Keep the title"),
        ],
        [edge("start", "ask"), edge("ask", "add", "approved"), edge("add", "retitle")],
      );
      ({ id: sourceId } = await createWorkflow(page, name, { graph: g }, { publish: true }));

      // Export from the list's menu.
      await page.goto(`/flow?q=${encodeURIComponent(name)}`);
      const row = page.getByTestId("workflow-row").filter({ hasText: name });
      await row.getByRole("button", { name: `Actions for ${name}` }).click();
      const downloading = page.waitForEvent("download");
      await page.getByRole("menuitem", { name: "Export" }).click();
      const download = await downloading;
      expect(download.suggestedFilename()).toBe(`${name}.sonara-flow.json`);
      const path = await download.path();
      const text = await readFile(path, "utf8");
      const file = JSON.parse(text) as FlowFile;
      expect(file.format).toBe("sonara-flow");
      expect(text).not.toContain(playlist.id);
      expect(text).not.toContain(myId);
      expect(file.needs_setup).toEqual(expect.arrayContaining([{ node_id: "add", field: "playlist_id" }, { node_id: "ask", field: "users" }]));
      expect(file.requires.permissions).toEqual(expect.arrayContaining(["playlists.create", "metadata.edit"]));

      // Import it: the file is read and summarized, then the review is shown.
      await page.getByTestId("flow-new").click();
      await page.getByRole("menuitem", { name: "Import a file…" }).click();
      const dialog = page.getByTestId("flow-import-dialog");
      await expect(dialog.getByTestId("flow-import-promise")).toContainText("Imported workflows never run until you review and enable them.");
      await dialog.getByTestId("flow-import-input").setInputFiles(path);
      await expect(dialog.getByTestId("flow-import-file")).toContainText(name);
      const imported = page.waitForResponse((r) => r.url().endsWith("/api/v1/flow/import") && r.request().method() === "POST");
      await dialog.getByRole("button", { name: "Import" }).click();
      const answer = (await (await imported).json()) as { workflow: { id: string; name: string } };
      importedId = answer.workflow.id;
      const review = dialog.getByTestId("flow-import-review");
      await expect(review.getByTestId("review-permissions")).toContainText("playlists.create");
      await expect(review.getByTestId("review-destructive")).toContainText("change_locked");
      await expect(review.getByTestId("review-setup")).toContainText("Add to my playlist");
      await expect(review.getByTestId("review-setup")).toContainText("playlist_id");
      await expect(review.getByTestId("review-setup")).toContainText("users");

      // It arrived switched off, unpublished, marked as imported, with "change locked metadata" turned off.
      const workflow = await getWorkflow(page.request, importedId);
      expect(workflow).toMatchObject({ enabled: false, version: null });
      const draft = (await (await page.request.get(`/api/v1/flow/workflows/${importedId}`)).json()) as {
        origin: string;
        draft: { nodes: { id: string; config: Record<string, unknown> }[] };
        draft_revision: number;
      };
      expect(draft.origin).toBe("import");
      const byId = Object.fromEntries(draft.draft.nodes.map((n) => [n.id, n.config]));
      expect(byId.retitle.change_locked).toBe(false);
      expect(byId.add.playlist_id ?? null).toBeNull();
      await dialog.getByRole("link", { name: "Open to review" }).click();
      await expect(page).toHaveURL(new RegExp(`/flow/${importedId}$`));
      await expect(page.getByTestId("flow-editor").getByTestId("flow-node")).toHaveCount(4);
      const importedRow = page.getByTestId("workflow-row").filter({ hasText: answer.workflow.name }).filter({ hasText: "Imported" });
      await page.goto(`/flow?q=${encodeURIComponent(answer.workflow.name)}`);
      await expect(importedRow.first()).toBeVisible();
      await expect(importedRow.first().getByTestId("workflow-enabled")).not.toBeChecked();

      // Publishing waits for the fields the review named; once they're filled in, it publishes.
      const refused = await page.request.post(`/api/v1/flow/workflows/${importedId}/publish`, { headers });
      expect(refused.status()).toBe(422);
      const filled = {
        ...draft.draft,
        nodes: draft.draft.nodes.map((n) =>
          n.id === "add" ? { ...n, config: { ...n.config, playlist_id: playlist.id } } : n.id === "ask" ? { ...n, config: { ...n.config, users: [myId] } } : n,
        ),
      };
      const saved = await page.request.put(`/api/v1/flow/workflows/${importedId}/draft`, { data: { graph: filled, revision: draft.draft_revision }, headers });
      expect(saved.ok(), await saved.text()).toBeTruthy();
      const published = await page.request.post(`/api/v1/flow/workflows/${importedId}/publish`, { headers });
      expect(published.ok(), await published.text()).toBeTruthy();
      expect((await getWorkflow(page.request, importedId)).enabled).toBe(false);
    } finally {
      await deleteWorkflow(page, importedId);
      await deleteWorkflow(page, sourceId);
      await page.request.delete(`/api/v1/playlists/${playlist.id}`, { headers });
    }
  });

  test("use a workflow template: your own copy, switched off, after the review", async ({ page }) => {
    const listing = (await (await page.request.get("/api/v1/flow/templates")).json()) as {
      items: { id: string; name: string; source: string; requires: { modules: unknown[] } }[];
      configured: boolean;
    };
    await page.goto("/flow/templates");
    const page_ = page.getByTestId("flow-templates-page");
    if (listing.items.length === 0) {
      // What CI's stack (and any server without a registry offering workflow templates) shows.
      await expect(page_.getByText("No workflow templates available")).toBeVisible();
      test.skip(
        true,
        listing.configured
          ? "The registry this server reads lists no workflow templates (the official index carries them once they're signed)."
          : "This server reads no registry (SONARA_REGISTRY_URL isn't set, as on CI's stack), so no workflow templates are available.",
      );
      return;
    }
    const template = listing.items.find((t) => t.source === "official" && t.requires.modules.length === 0) ?? listing.items.find((t) => t.requires.modules.length === 0) ?? listing.items[0];
    let createdId: string | null = null;
    try {
      const card = page.getByTestId("flow-template").filter({ hasText: template.name }).first();
      await expect(card).toBeVisible();
      const used = page.waitForResponse((r) => r.url().includes(`/api/v1/flow/templates/`) && r.url().endsWith("/use") && r.request().method() === "POST");
      await card.getByRole("button", { name: `Use the template ${template.name}` }).click();
      const response = await used;
      expect(response.status(), await response.text()).toBe(201);
      createdId = ((await response.json()) as { id: string }).id;
      const dialog = page.getByTestId("flow-template-review");
      await expect(dialog.getByTestId("flow-import-review")).toBeVisible();
      await dialog.getByRole("link", { name: "Open to review" }).click();
      await expect(page).toHaveURL(new RegExp(`/flow/${createdId}$`));
      const workflow = await getWorkflow(page.request, createdId);
      expect(workflow).toMatchObject({ enabled: false, version: null });
    } finally {
      await deleteWorkflow(page, createdId);
    }
  });
});
