import AxeBuilder from "@axe-core/playwright";
import { expect, test } from "@playwright/test";
import { deleteUserAccount, login, unique } from "./helpers";
import { choose, createWorkflow, csrf, deleteWorkflow, getWorkflow, manualNotifyGraph, runWorkflow, waitForState, type Execution } from "./flow-helpers";

/**
 * Phase 29: Sonara Flow against the real server: the rule builder, the editor, publishing and turning on, the list's
 * actions (run, share, settings, suspend, duplicate, delete), the history pages, a person without flow.manage, and
 * phone width. Workflows are made through the UI where that's what's tested, otherwise through the API; each test
 * deletes what it made. Runs are followed with expect.poll.
 */

test.describe("Sonara Flow", () => {
  test.beforeEach(async ({ page }) => {
    await login(page);
  });

  test("rule builder → editor autosave → publish → on → run from the list → the run page", async ({ page }) => {
    const name = unique("E2E rule");
    let id: string | null = null;
    try {
      await page.goto("/flow");
      await expect(page.getByTestId("flow-page")).toBeVisible();
      await page.getByTestId("flow-new").click();
      await page.getByRole("menuitem", { name: /Rule builder/ }).click();
      await expect(page).toHaveURL(/\/flow\/new\?mode=rules/);
      await page.getByLabel("Name").fill(name);
      await choose(page, "Trigger", "Run manually");
      await choose(page, "Add an action", "Send in-app notification");
      await page.getByLabel(/^Title/).fill("Hello from {{ execution.workflow.name }}");
      await page.getByRole("button", { name: "Create workflow" }).click();
      await expect(page).toHaveURL(/\/flow\/[0-9a-f-]{36}$/);
      id = page.url().split("/").pop()!;

      // The editor: two steps, saved, not published.
      const editor = page.getByTestId("flow-editor");
      await expect(editor.getByTestId("flow-node")).toHaveCount(2);
      await expect(editor.getByText("Not published yet")).toBeVisible();
      await expect(editor.getByRole("status").filter({ hasText: "Saved" })).toBeVisible();

      // Edit: rename the action; the autosave sends it with the next revision.
      await editor.getByTestId("flow-node").filter({ hasText: "Send in-app notification" }).click();
      const saved = page.waitForResponse((r) => r.url().endsWith(`/api/v1/flow/workflows/${id}/draft`) && r.request().method() === "PUT" && r.ok());
      await page.getByLabel("Name on the canvas").fill("Say hello");
      const body = (await saved).request().postDataJSON() as { graph: { nodes: { label: string | null }[] } };
      expect(body.graph.nodes.map((n) => n.label)).toContain("Say hello");
      await expect(editor.getByRole("status").filter({ hasText: "Saved" })).toBeVisible();
      const stored = (await (await page.request.get(`/api/v1/flow/workflows/${id}`)).json()) as { draft: { nodes: { label: string | null }[] }; draft_revision: number };
      expect(stored.draft.nodes.map((n) => n.label)).toContain("Say hello");
      expect(stored.draft_revision).toBeGreaterThan(1);

      // Validation runs on the server: a required field left empty is a problem until it's filled again.
      await page.getByLabel(/^Title/).fill("");
      await expect(editor.getByTestId("flow-node").filter({ hasText: "Say hello" })).toContainText("1 problem");
      await page.getByLabel(/^Title/).fill("Hello from {{ execution.workflow.name }}");
      await expect(editor.getByTestId("flow-node").filter({ hasText: "Say hello" })).not.toContainText("problem");

      // Publish, then turn it on.
      await editor.getByRole("button", { name: "Publish" }).click();
      await expect(page.getByText("Version 1 published")).toBeVisible();
      await expect(editor.getByText(/^Version 1/)).toBeVisible();
      await editor.getByTestId("flow-editor-enabled").click();
      await expect(page.getByText("Workflow turned on")).toBeVisible();

      // Run it from the list and follow the run.
      await page.goto("/flow");
      const row = page.getByTestId("workflow-row").filter({ hasText: name });
      await expect(row.getByTestId("workflow-enabled")).toBeChecked();
      await expect(row).toContainText("Manually");
      await row.getByTestId("workflow-actions").click();
      await page.getByRole("menuitem", { name: "Run…" }).click();
      const started = page.waitForResponse((r) => r.url().endsWith(`/api/v1/flow/workflows/${id}/run`) && r.request().method() === "POST");
      await page.getByTestId("flow-run-dialog").getByRole("button", { name: "Run now" }).click();
      const run = (await (await started).json()) as Execution;
      await page.getByRole("button", { name: "Open" }).click();
      await expect(page).toHaveURL(new RegExp(`/flow/runs/${run.id}$`));
      await expect(page.getByTestId("flow-run-summary")).toContainText("Completed", { timeout: 30_000 });
      await expect(page.getByTestId("flow-step").filter({ hasText: "Say hello" })).toHaveAttribute("data-state", "completed");
      await waitForState(page.request, run.id, "completed");
    } finally {
      await deleteWorkflow(page, id);
    }
  });

  test("the rule builder's condition is the one the server checks", async ({ page }) => {
    const tracks = ((await (await page.request.get("/api/v1/tracks?limit=50")).json()) as { items: { id: string; title: string }[] }).items;
    test.skip(tracks.length < 2, "Needs tracks in the library (E2E_LIBRARY_PATH).");
    const match = tracks[0];
    const prefix = match.title.slice(0, 3);
    const other = tracks.find((t) => !t.title.toLowerCase().startsWith(prefix.toLowerCase()));
    const name = unique("E2E condition");
    let id: string | null = null;
    try {
      await page.goto("/flow/new?mode=rules");
      await page.getByLabel("Name").fill(name);
      await choose(page, "Trigger", "Run manually");
      await page.getByRole("combobox", { name: "Runs on" }).click();
      await page.getByRole("option", { name: "A track" }).click();
      await page.getByRole("switch", { name: "Only continue when conditions match" }).click();
      await page.getByRole("button", { name: "Add condition" }).click();
      const condition = page.getByTestId("flow-condition");
      await condition.getByRole("button", { name: /^Field:/ }).click();
      await page.getByRole("textbox", { name: "Search: Field" }).fill("Title");
      await page.getByRole("listbox", { name: "Field" }).getByRole("option", { name: /^Title/ }).click();
      await condition.getByRole("combobox", { name: "Comparison" }).click();
      await page.getByRole("option", { name: "starts with", exact: true }).click();
      await condition.getByRole("combobox", { name: "Value", exact: true }).fill(prefix);
      await choose(page, "Add an action", "Send in-app notification");
      await page.getByLabel(/^Title/).fill("Matched {{ track.title }}");
      await page.getByRole("button", { name: "Create workflow" }).click();
      await expect(page).toHaveURL(/\/flow\/[0-9a-f-]{36}$/);
      id = page.url().split("/").pop()!;
      await expect(page.getByTestId("flow-editor").getByTestId("flow-node")).toHaveCount(3);

      const testWith = async (trackId: string) => {
        const started = await page.request.post(`/api/v1/flow/workflows/${id}/test`, { data: { sample: { entity_type: "track", entity_id: trackId } }, headers: { "X-CSRF-Token": await csrf(page) } });
        expect(started.ok(), await started.text()).toBeTruthy();
        return waitForState(page.request, ((await started.json()) as Execution).id, "completed");
      };
      const yes = await testWith(match.id);
      const notify = (e: Execution) => e.steps.find((s) => s.simulated && (s.output as { would?: string } | null)?.would);
      expect((notify(yes)?.output as { would: string }).would).toContain(`Matched ${match.title}`);
      if (other) {
        const no = await testWith(other.id);
        expect(no.steps.some((s) => s.port === "false")).toBeTruthy();
        expect(notify(no)).toBeUndefined();
      }
    } finally {
      await deleteWorkflow(page, id);
    }
  });

  test("a blank canvas from the System tab makes a system workflow", async ({ page }) => {
    const name = unique("E2E system");
    let id: string | null = null;
    try {
      await page.goto("/flow?tab=system");
      await page.getByTestId("flow-new").click();
      await page.getByRole("menuitem", { name: /Blank canvas/ }).click();
      await expect(page).toHaveURL(/\/flow\/new\?mode=canvas&scope=system/);
      await expect(page.getByRole("tab", { name: "Blank canvas" })).toHaveAttribute("aria-selected", "true");
      await page.getByLabel("Name").fill(name);
      await expect(page.getByRole("combobox", { name: "Kind" })).toContainText("System");
      await page.getByRole("button", { name: "Create and open the canvas" }).click();
      await expect(page).toHaveURL(/\/flow\/[0-9a-f-]{36}$/);
      id = page.url().split("/").pop()!;
      await expect(page.getByTestId("flow-editor")).toContainText("System");
      expect((await getWorkflow(page.request, id)).scope).toBe("system");
    } finally {
      await deleteWorkflow(page, id);
    }
  });

  test("the list's actions: settings, share, suspend and resume, duplicate, delete; the history pages", async ({ page }) => {
    const name = unique("E2E actions");
    const ids: string[] = [];
    try {
      const workflow = await createWorkflow(page, name, { graph: manualNotifyGraph("Listed") }, { publish: true, enable: true });
      ids.push(workflow.id);
      const run = await runWorkflow(page, workflow.id);
      await waitForState(page.request, run.id, "completed");

      await page.goto("/flow");
      const row = page.getByTestId("workflow-row").filter({ hasText: name });
      await expect(row).toContainText("1 run in 24 h");
      // A menu reopened while the last one is still fading out can be closed again by that one (Radix), so wait for it
      // to be gone, and open again if a click didn't stick.
      const actions = async (item: string | RegExp) => {
        const entry = page.getByRole("menuitem", { name: item });
        await expect(page.getByRole("menu")).toHaveCount(0);
        await expect(async () => {
          if (!(await entry.isVisible())) await row.getByTestId("workflow-actions").click();
          await expect(entry).toBeVisible({ timeout: 2_000 });
        }).toPass({ timeout: 15_000 });
        await entry.click();
      };

      // Settings: a cooldown, and other branches carry on when an action fails.
      await actions("Settings…");
      const options = page.getByTestId("flow-options-dialog");
      await options.getByLabel("Cooldown").fill("120");
      await options.getByRole("combobox", { name: "After the last retry" }).click();
      await page.getByRole("option", { name: /Let other branches finish/ }).click();
      await options.getByRole("button", { name: "Save" }).click();
      await expect(page.getByText(`Settings of “${name}” saved`)).toBeVisible();
      expect((await getWorkflow(page.request, workflow.id)).options).toMatchObject({ cooldown_s: 120, on_failure: "continue" });

      // Share with everyone who has the User role, as "run": it becomes a shared workflow.
      await actions("Share…");
      const share = page.getByTestId("flow-share-dialog");
      await share.getByRole("combobox", { name: "Role", exact: true }).click();
      await page.getByRole("option", { name: "Standard user", exact: true }).click();
      await share.getByRole("button", { name: "Add" }).click();
      await expect(share.getByTestId("flow-share")).toContainText("Everyone with this role");
      await share.getByRole("button", { name: "Save" }).click();
      await expect(page.getByText(`“${name}” is shared`)).toBeVisible();
      const shared = await getWorkflow(page.request, workflow.id);
      expect(shared.scope).toBe("shared");
      expect(shared.shares).toEqual([expect.objectContaining({ role: "user", access: "run" })]);

      // It stays in Mine, marked as shared by you, and isn't "shared with" its own owner.
      await expect(row).toContainText("Shared by you");
      await page.getByTestId("flow-tab-shared").click();
      await expect(page).toHaveURL(/tab=shared/);
      await expect(page.getByTestId("workflow-row").filter({ hasText: name })).toHaveCount(0);
      // Everyone's workflows, for people who manage Flow.
      await page.getByTestId("flow-tab-all").click();
      await expect(page.getByTestId("workflow-row").filter({ hasText: name })).toContainText("by E2E Admin");
      await page.getByTestId("flow-tab-personal").click();

      // Suspend and resume.
      await actions("Suspend");
      await expect(row.getByTestId("workflow-suspended-reason")).toBeVisible();
      expect((await getWorkflow(page.request, workflow.id)).suspended).toBe(true);
      const refused = await page.request.post(`/api/v1/flow/workflows/${workflow.id}/run`, { data: {}, headers: { "X-CSRF-Token": await csrf(page) } });
      expect(refused.status()).toBe(409);
      await actions("Resume");
      await expect(row.getByTestId("workflow-suspended-reason")).toHaveCount(0);

      // Duplicate: a personal copy (shares aren't copied) that's off.
      const duplicated = page.waitForResponse((r) => r.url().endsWith(`/api/v1/flow/workflows/${workflow.id}/duplicate`) && r.status() === 201);
      await actions("Duplicate");
      const copy = (await (await duplicated).json()) as { id: string; name: string; enabled: boolean; scope: string };
      ids.push(copy.id);
      expect(copy).toMatchObject({ name: `${name} (copy)`, enabled: false, scope: "personal" });

      // The history pages: this workflow's runs, and every run.
      await page.goto(`/flow/${workflow.id}/runs`);
      await expect(page.getByTestId("execution-row").first()).toHaveAttribute("data-state", "completed");
      await page.goto("/flow/runs");
      await expect(page.getByTestId("execution-row").filter({ hasText: name }).first()).toBeVisible();
      await page.getByRole("combobox", { name: "Show executions in this state" }).click();
      await page.getByRole("option", { name: "Failed" }).click();
      await expect(page).toHaveURL(/state=failed/);
      await expect(page.getByTestId("execution-row").filter({ hasText: name })).toHaveCount(0);

      // Delete the copy from the list.
      await page.goto("/flow");
      const copyRow = page.getByTestId("workflow-row").filter({ hasText: `${name} (copy)` });
      await copyRow.getByTestId("workflow-actions").click();
      await page.getByRole("menuitem", { name: "Delete…" }).click();
      await page.getByRole("alertdialog").getByRole("button", { name: "Delete workflow" }).click();
      await expect(page.getByText(`“${name} (copy)” deleted`)).toBeVisible();
      await expect(copyRow).toHaveCount(0);
      expect((await page.request.get(`/api/v1/flow/workflows/${copy.id}`)).status()).toBe(404);
    } finally {
      for (const id of ids) await deleteWorkflow(page, id);
    }
  });

  test("someone with the User role sees only their own and shared workflows, no System tab, and not Settings → Flow", async ({ page, browser, baseURL }) => {
    const headers = { "X-CSRF-Token": await csrf(page) };
    const username = unique("flowuser");
    const password = "e2e flow passphrase";
    const adminOnly = unique("E2E admin only");
    const sharedName = unique("E2E shared run");
    const ids: string[] = [];
    let userId: string | null = null;
    const other = await browser.newContext({ baseURL });
    try {
      ids.push((await createWorkflow(page, adminOnly, { graph: manualNotifyGraph("Admin's") })).id);
      const shared = await createWorkflow(page, sharedName, { graph: manualNotifyGraph("Shared") }, { publish: true });
      ids.push(shared.id);
      expect((await page.request.put(`/api/v1/flow/workflows/${shared.id}/shares`, { data: [{ role: "user", access: "run" }], headers })).ok()).toBeTruthy();
      const created = await page.request.post("/api/v1/users", { data: { username, password, display_name: "E2E Flow User", roles: ["user"] }, headers });
      expect(created.ok()).toBeTruthy();
      userId = ((await created.json()) as { id: string }).id;

      const p = await other.newPage();
      await login(p, username, password);
      await p.goto("/flow");
      await expect(p.getByTestId("flow-page")).toBeVisible();
      await expect(p.getByTestId("flow-tab-personal")).toBeVisible();
      await expect(p.getByTestId("flow-tab-system")).toHaveCount(0);
      // Their own list: nothing of the admin's.
      await expect(p.getByText("Automate Sonara with workflows")).toBeVisible();
      await expect(p.getByText(adminOnly)).toHaveCount(0);

      // Shared with them: they can run it (as its owner), not change it.
      await p.getByTestId("flow-tab-shared").click();
      const row = p.getByTestId("workflow-row").filter({ hasText: sharedName });
      await expect(row).toBeVisible();
      await expect(row.getByTestId("workflow-enabled")).toBeDisabled();
      await row.getByTestId("workflow-actions").click();
      await expect(p.getByRole("menuitem", { name: "Share…" })).toHaveCount(0);
      await expect(p.getByRole("menuitem", { name: "Delete…" })).toHaveCount(0);
      await p.getByRole("menuitem", { name: "Run…" }).click();
      const started = p.waitForResponse((r) => r.url().endsWith(`/api/v1/flow/workflows/${shared.id}/run`) && r.request().method() === "POST");
      await p.getByTestId("flow-run-dialog").getByRole("button", { name: "Run now" }).click();
      const run = (await (await started).json()) as Execution;
      await waitForState(p.request, run.id, "completed");

      // The server refuses what the UI doesn't offer.
      const theirHeaders = { "X-CSRF-Token": (await other.cookies()).find((c) => c.name === "sonara_csrf")?.value ?? "" };
      expect((await p.request.get(`/api/v1/flow/workflows/${ids[0]}`)).status()).toBe(404);
      expect((await p.request.get("/api/v1/flow/workflows?scope=system")).ok()).toBeTruthy();
      expect(((await (await p.request.get("/api/v1/flow/workflows?scope=all")).json()) as { items: { id: string }[] }).items.map((w) => w.id)).not.toContain(ids[0]);
      expect((await p.request.post("/api/v1/flow/workflows", { data: { name: "nope", scope: "system" }, headers: theirHeaders })).status()).toBe(403);
      expect((await p.request.patch(`/api/v1/flow/workflows/${shared.id}`, { data: { enabled: true }, headers: theirHeaders })).status()).toBe(403);
      expect((await p.request.get("/api/v1/settings/flow")).status()).toBe(403);
      await p.goto("/settings/flow");
      await expect(p.getByTestId("flow-settings")).toHaveCount(0);
      await expect(p.getByText("You don’t have access to this page")).toBeVisible();
    } finally {
      await other.close();
      for (const id of ids) await deleteWorkflow(page, id);
      if (userId) await deleteUserAccount(page.request, userId, headers);
    }
  });

  test("at phone width: the list, the run page and the rule builder fit the screen", async ({ page }) => {
    const name = unique("E2E phone");
    let id: string | null = null;
    try {
      const workflow = await createWorkflow(page, name, { graph: manualNotifyGraph("Phone") }, { publish: true });
      id = workflow.id;
      const run = await runWorkflow(page, workflow.id);
      await waitForState(page.request, run.id, "completed");
      await page.setViewportSize({ width: 390, height: 844 });
      const fits = async () => expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth)).toBeLessThanOrEqual(0);

      await page.goto("/flow");
      await expect(page.getByTestId("workflow-row").filter({ hasText: name })).toBeVisible();
      await fits();

      await page.goto(`/flow/runs/${run.id}`);
      await expect(page.getByTestId("flow-run-summary")).toContainText("Completed");
      await expect(page.getByTestId("flow-steps")).toBeVisible();
      await fits();

      await page.goto("/flow/new?mode=rules");
      await choose(page, "Trigger", "Run manually");
      await choose(page, "Add an action", "Send in-app notification");
      await expect(page.getByLabel(/^Title/)).toBeVisible();
      await fits();
    } finally {
      await deleteWorkflow(page, id);
    }
  });
});

test.describe("Sonara Flow accessibility", () => {
  for (const theme of ["dark", "light"] as const) {
    test(`the Flow pages have no serious or critical axe findings (${theme})`, async ({ page }) => {
      await page.emulateMedia({ colorScheme: theme });
      await login(page);
      const name = unique("E2E axe");
      let id: string | null = null;
      try {
        const workflow = await createWorkflow(page, name, { graph: manualNotifyGraph("Checked") }, { publish: true });
        id = workflow.id;
        const run = await runWorkflow(page, workflow.id);
        await waitForState(page.request, run.id, "completed");
        const findings: string[] = [];
        const audit = async (label: string, ready: () => Promise<void>) => {
          await ready();
          await page.waitForTimeout(400);
          const result = await new AxeBuilder({ page }).withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"]).analyze();
          for (const v of result.violations.filter((x) => x.impact === "serious" || x.impact === "critical")) {
            findings.push(`${label}: ${v.id} (${v.impact}) ${v.help} → ${v.nodes.slice(0, 3).map((n) => n.target.join(" ")).join(" | ")}`);
          }
        };
        await audit("list", async () => {
          await page.goto("/flow");
          await expect(page.getByTestId("workflow-row").filter({ hasText: name })).toBeVisible();
        });
        await audit("new", async () => {
          await page.goto("/flow/new");
          await expect(page.getByRole("button", { name: "Create workflow" })).toBeVisible();
        });
        await audit("editor", async () => {
          await page.goto(`/flow/${workflow.id}`);
          await expect(page.getByTestId("flow-editor").getByTestId("flow-node")).toHaveCount(2);
        });
        await audit("editor with a step's settings and a test run", async () => {
          await page.getByTestId("flow-editor").getByTestId("flow-node").filter({ hasText: "Notify me" }).click();
          await expect(page.getByLabel("Name on the canvas")).toHaveValue("Notify me");
          await page.getByTestId("flow-editor").getByRole("button", { name: "Test run" }).click();
          await page.getByRole("dialog").getByRole("button", { name: "Run test" }).click();
          await expect(page.getByRole("region", { name: "Test results" })).toContainText("Completed", { timeout: 30_000 });
        });
        await audit("run", async () => {
          await page.goto(`/flow/runs/${run.id}`);
          await expect(page.getByTestId("flow-run-summary")).toContainText("Completed");
        });
        await audit("runs", async () => {
          await page.goto("/flow/runs");
          await expect(page.getByTestId("execution-row").first()).toBeVisible();
        });
        await audit("approvals", async () => {
          await page.goto("/flow/approvals?tab=all");
          await expect(page.getByTestId("flow-approvals-page")).toBeVisible();
        });
        await audit("settings", async () => {
          await page.goto("/settings/flow");
          await expect(page.getByTestId("flow-emergency-stop")).toBeVisible();
        });
        expect(findings, findings.join("\n")).toEqual([]);
      } finally {
        await deleteWorkflow(page, id);
      }
    });
  }
});
