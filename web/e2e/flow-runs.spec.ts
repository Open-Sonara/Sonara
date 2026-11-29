import { expect, test } from "@playwright/test";
import { findAlbum, login, unique } from "./helpers";
import { createWorkflow, csrf, deleteWorkflow, edge, getWorkflow, graph, manualNotifyGraph, node, runWorkflow, waitForState, type Execution } from "./flow-helpers";

/**
 * Phase 29: Sonara Flow runs against the real server and worker: a track's menu, a test run on the canvas, an
 * approval, a wait that resumes after the scheduler's flow.tick, a schedule and a webhook. Runs are followed with
 * expect.poll; each test deletes its workflow.
 */

test.describe("Sonara Flow runs", () => {
  test.beforeEach(async ({ page }) => {
    await login(page);
  });

  test("a manual workflow runs from a track's menu on that track", async ({ page }) => {
    const album = await findAlbum(page.request, 1);
    test.skip(!album, "Needs an album in the library (E2E_LIBRARY_PATH).");
    const name = unique("E2E track menu");
    let id: string | null = null;
    try {
      ({ id } = await createWorkflow(page, name, { graph: manualNotifyGraph("Ran on {{ track.title }}", "track") }, { publish: true }));
      await page.goto(`/albums/${album!.id}`);
      const row = page.getByRole("list", { name: "Tracks" }).getByTestId("track-row").first();
      const title = ((await row.getAttribute("aria-label")) ?? "").split(" by ")[0];
      await row.getByRole("button", { name: `More actions for ${title}` }).first().click();
      await page.getByRole("menuitem", { name: "Run workflow" }).click();
      const started = page.waitForResponse((r) => r.url().endsWith(`/api/v1/flow/workflows/${id}/run`) && r.request().method() === "POST");
      await page.getByRole("menuitem", { name }).click();
      const response = await started;
      expect(response.ok()).toBeTruthy();
      expect(response.request().postDataJSON()).toMatchObject({ entity_type: "track" });
      const run = (await response.json()) as { id: string };
      await page.getByRole("button", { name: "Open" }).click();
      await expect(page).toHaveURL(new RegExp(`/flow/runs/${run.id}$`));
      const summary = page.getByTestId("flow-run-summary");
      await expect(summary).toContainText("Completed", { timeout: 30_000 });
      await expect(summary).toContainText(`on “${title}”`);
      const done = await waitForState(page.request, run.id, "completed");
      expect(done.steps.find((s) => s.node_id === "say")?.state).toBe("completed");
    } finally {
      await deleteWorkflow(page, id);
    }
  });

  test("a test run simulates the actions and shows the results on the canvas", async ({ page }) => {
    const name = unique("E2E test run");
    let id: string | null = null;
    try {
      ({ id } = await createWorkflow(page, name, { graph: manualNotifyGraph("Tested", "none", "Tell me") }));
      await page.goto(`/flow/${id}`);
      const editor = page.getByTestId("flow-editor");
      await expect(editor.getByTestId("flow-node")).toHaveCount(2);
      await editor.getByRole("button", { name: "Test run" }).click();
      await page.getByRole("dialog").getByRole("button", { name: "Run test" }).click();
      const results = page.getByRole("region", { name: "Test results" });
      await expect(results).toContainText("Completed", { timeout: 30_000 });
      await expect(results).toContainText("Simulated");
      await expect(results).toContainText("Would:");
      await expect(editor.getByTestId("flow-node").filter({ hasText: "Tell me" })).toContainText("Test: completed");
      // A test run changes nothing: no run is counted for the workflow.
      const list = (await (await page.request.get(`/api/v1/flow/workflows?q=${encodeURIComponent(name)}`)).json()) as { items: { runs_24h: number; last_execution: unknown }[] };
      expect(list.items[0]).toMatchObject({ runs_24h: 0, last_execution: null });
    } finally {
      await deleteWorkflow(page, id);
    }
  });

  test("an approval pauses the run until it's approved on the approvals page", async ({ page }) => {
    const name = unique("E2E approval");
    let id: string | null = null;
    try {
      const g = graph(
        [
          node("start", "trigger.manual"),
          node("ask", "logic.approval", { message: "May it go on?", approvers: "permission", permission: "flow.manage" }, "Go ahead?"),
          node("yes", "variable.set", { name: "decision", value: "approved" }, "Approved path"),
          node("no", "variable.set", { name: "decision", value: "rejected" }, "Rejected path"),
        ],
        [edge("start", "ask"), edge("ask", "yes", "approved"), edge("ask", "no", "rejected")],
      );
      ({ id } = await createWorkflow(page, name, { graph: g }, { publish: true }));
      const run = await runWorkflow(page, id!);
      await waitForState(page.request, run.id, "awaiting_approval");

      await page.goto(`/flow/runs/${run.id}`);
      await expect(page.getByTestId("flow-run-summary")).toContainText("Awaiting approval");
      await expect(page.getByTestId("flow-step-waiting")).toContainText("Waiting for someone to approve");
      await expect(page.getByTestId("flow-step-waiting")).toContainText("Expires");

      await page.goto("/flow/approvals");
      const card = page.getByTestId("flow-approval").filter({ hasText: name });
      await expect(card).toContainText("May it go on?");
      await expect(card).toHaveAttribute("data-state", "pending");
      await card.getByRole("button", { name: `Approve Go ahead? in ${name}` }).click();
      const dialog = page.getByTestId("flow-decide-dialog");
      await dialog.getByLabel(/Note/).fill("Looks fine");
      await dialog.getByRole("button", { name: "Approve" }).click();
      await expect(page.getByText(`Approved: “${name}” carries on`)).toBeVisible();

      const done = await waitForState(page.request, run.id, "completed");
      expect(done.steps.find((s) => s.node_id === "yes")?.state).toBe("completed");
      expect(done.steps.find((s) => s.node_id === "no")?.state).toBe("skipped");
      await page.getByTestId("approvals-tab-all").click();
      const decided = page.getByTestId("flow-approval").filter({ hasText: name });
      await expect(decided).toHaveAttribute("data-state", "approved");
      await expect(decided).toContainText("Note: Looks fine");
    } finally {
      await deleteWorkflow(page, id);
    }
  });

  test("a wait holds the run, shows when it wakes, and resumes after the scheduler's tick", async ({ page }) => {
    // flow.tick runs every minute: the run resumes within about 75 seconds.
    test.setTimeout(180_000);
    const name = unique("E2E wait");
    let id: string | null = null;
    try {
      const g = graph([node("start", "trigger.manual"), node("pause", "logic.wait", { duration: 2 }, "Short pause"), node("after", "variable.set", { name: "done", value: "yes" }, "After the pause")], [
        edge("start", "pause"),
        edge("pause", "after"),
      ]);
      ({ id } = await createWorkflow(page, name, { graph: g }, { publish: true }));
      const run = await runWorkflow(page, id!);
      const waiting = await waitForState(page.request, run.id, "waiting");
      expect(waiting.steps.find((s) => s.node_id === "pause")?.wake_at).toBeTruthy();
      await page.goto(`/flow/runs/${run.id}`);
      await expect(page.getByTestId("flow-run-summary")).toContainText("Waiting");
      await expect(page.getByTestId("flow-step-waiting")).toContainText("Wakes");
      // The page refreshes itself while the run is going.
      await expect(page.getByTestId("flow-run-summary")).toContainText("Completed", { timeout: 120_000 });
      await expect(page.getByTestId("flow-step").filter({ hasText: "After the pause" })).toHaveAttribute("data-state", "completed");
    } finally {
      await deleteWorkflow(page, id);
    }
  });

  test("a schedule trigger gets its next run when published", async ({ page }) => {
    const name = unique("E2E schedule");
    let id: string | null = null;
    try {
      const g = graph([node("tick", "trigger.schedule", { mode: "interval", every_minutes: 240 }), node("note", "variable.set", { name: "ran", value: "yes" })], [edge("tick", "note")]);
      const created = await createWorkflow(page, name, { graph: g }, { publish: true });
      id = created.id;
      expect(created.schedules).toEqual([expect.objectContaining({ node_id: "tick", next_run_at: expect.any(String) })]);
      await page.goto(`/flow/${id}`);
      const editor = page.getByTestId("flow-editor");
      await editor.getByTestId("flow-node").filter({ hasText: "On a schedule" }).click();
      await expect(page.getByTestId("flow-schedule-next")).toContainText(/Next run in (3|4) hours/);
      await page.goto("/flow");
      await expect(page.getByTestId("workflow-row").filter({ hasText: name })).toContainText("Every 240 minutes");
    } finally {
      await deleteWorkflow(page, id);
    }
  });

  test("a webhook trigger: publishing shows its address once, a POST starts a run, a new address replaces it", async ({ page, playwright, baseURL }) => {
    const name = unique("E2E webhook");
    let id: string | null = null;
    const outside = await playwright.request.newContext({ baseURL });
    try {
      const g = graph([node("hook", "trigger.webhook"), node("keep", "variable.set", { name: "who", value: "{{ trigger.body.who }}" }, "Keep who")], [edge("hook", "keep")]);
      ({ id } = await createWorkflow(page, name, { graph: g }));
      await page.goto(`/flow/${id}`);
      const editor = page.getByTestId("flow-editor");
      await expect(editor.getByTestId("flow-node")).toHaveCount(2);
      await editor.getByRole("button", { name: "Publish" }).click();
      const tokens = page.getByTestId("flow-webhook-tokens");
      await expect(tokens).toContainText("won’t be shown again");
      const address = (await tokens.getByTestId("flow-webhook-url").textContent())!.trim();
      expect(address).toMatch(/\/api\/v1\/flow\/hooks\/[A-Za-z0-9_-]{40,}$/);
      await tokens.getByRole("button", { name: "I’ve copied it" }).click();
      await editor.getByTestId("flow-editor-enabled").click();
      await expect(page.getByText("Workflow turned on")).toBeVisible();

      const path = new URL(address).pathname;
      const posted = await outside.post(path, { data: { who: "e2e" } });
      expect(posted.status()).toBe(202);
      const { execution_id: runId } = (await posted.json()) as { execution_id: string };
      expect(runId).toBeTruthy();
      const done = await waitForState(page.request, runId, "completed");
      expect(done.trigger.kind).toBe("webhook");

      // A new address from the trigger's settings; the old one stops working.
      await editor.getByTestId("flow-node").filter({ hasText: "Webhook received" }).click();
      await page.getByTestId("flow-webhook-address").getByRole("button", { name: "Make a new address" }).click();
      await page.getByRole("alertdialog").getByRole("button", { name: "Make a new address" }).click();
      const fresh = (await page.getByTestId("flow-webhook-tokens").getByTestId("flow-webhook-url").textContent())!.trim();
      expect(fresh).not.toBe(address);
      expect((await outside.post(path, { data: {} })).status()).toBe(404);
      expect((await outside.post(new URL(fresh).pathname, { data: { who: "again" } })).status()).toBe(202);
    } finally {
      await outside.dispose();
      await deleteWorkflow(page, id);
    }
  });

  test("an API key with the flow:run scope starts a workflow; other keys can't", async ({ page, playwright, baseURL }) => {
    const name = unique("E2E api run");
    const keyName = unique("E2E flow key");
    let id: string | null = null;
    const keyIds: string[] = [];
    const contexts: { dispose: () => Promise<void> }[] = [];
    try {
      ({ id } = await createWorkflow(page, name, { graph: manualNotifyGraph("From the API") }, { publish: true }));
      // The key, made in Settings → Developer with the new scope.
      await page.goto("/settings/developer");
      await page.getByRole("button", { name: "New API key" }).click();
      const dialog = page.getByTestId("create-key-dialog");
      await dialog.getByLabel("Name").fill(keyName);
      await dialog.getByRole("checkbox", { name: /Read playback/ }).click();
      await dialog.getByRole("checkbox", { name: /Run workflows/ }).click();
      await dialog.getByRole("button", { name: "Create key" }).click();
      const token = (await dialog.getByTestId("new-key-token").textContent())!.trim();
      await dialog.getByRole("button", { name: "Done" }).click();
      const keys = (await (await page.request.get("/api/v1/me/api-keys")).json()) as { items: { id: string; name: string; scopes: string[] }[] };
      const key = keys.items.find((k) => k.name === keyName)!;
      keyIds.push(key.id);
      expect(key.scopes).toEqual(["flow:run"]);
      await expect(page.getByTestId("api-key").filter({ hasText: keyName })).toContainText("Run workflows");

      const withKey = await playwright.request.newContext({ baseURL, extraHTTPHeaders: { Authorization: `Bearer ${token}` } });
      contexts.push(withKey);
      const started = await withKey.post(`/api/v1/flow/workflows/${id}/run`, { data: {} });
      expect(started.status(), await started.text()).toBe(200);
      const run = (await started.json()) as Execution;
      expect(run.trigger.kind).toBe("api");
      await waitForState(page.request, run.id, "completed");
      // The key only runs workflows: reading them needs a session.
      expect((await withKey.get(`/api/v1/flow/workflows/${id}`)).status()).toBe(403);

      // A key without the scope is refused.
      const other = await page.request.post("/api/v1/me/api-keys", { data: { name: unique("E2E playback key"), scopes: ["playback:read"] }, headers: { "X-CSRF-Token": await csrf(page) } });
      const otherKey = (await other.json()) as { id: string; token: string };
      keyIds.push(otherKey.id);
      const without = await playwright.request.newContext({ baseURL, extraHTTPHeaders: { Authorization: `Bearer ${otherKey.token}` } });
      contexts.push(without);
      expect((await without.post(`/api/v1/flow/workflows/${id}/run`, { data: {} })).status()).toBe(403);
    } finally {
      for (const c of contexts) await c.dispose();
      for (const keyId of keyIds) await page.request.delete(`/api/v1/me/api-keys/${keyId}`, { headers: { "X-CSRF-Token": await csrf(page) } });
      await deleteWorkflow(page, id);
    }
  });
});

test.describe("Sonara Flow emergency stop", () => {
  test("Settings → Flow: the emergency stop and turning Flow off refuse runs, the pages say so, and turning back on lets them start", async ({ page }) => {
    await login(page);
    const name = unique("E2E stopped");
    let id: string | null = null;
    const resume = async () => {
      const current = (await (await page.request.get("/api/v1/settings/flow")).json()) as Record<string, unknown>;
      if (current.suspended || !current.enabled) await page.request.put("/api/v1/settings/flow", { data: { ...current, suspended: false, enabled: true }, headers: { "X-CSRF-Token": await csrf(page) } });
    };
    try {
      ({ id } = await createWorkflow(page, name, { graph: manualNotifyGraph("Stopped?") }, { publish: true }));
      await page.goto("/settings/flow");
      const stop = page.getByTestId("flow-emergency-stop");
      await expect(stop).toHaveAttribute("data-stopped", "false");
      await page.getByTestId("flow-stop-toggle").click();
      await page.getByRole("alertdialog").getByRole("button", { name: "Stop all workflows" }).click();
      await expect(stop).toHaveAttribute("data-stopped", "true");

      await page.goto("/flow");
      await expect(page.getByTestId("flow-suspended-banner")).toBeVisible();
      const refused = await page.request.post(`/api/v1/flow/workflows/${id}/run`, { data: {}, headers: { "X-CSRF-Token": await csrf(page) } });
      expect(refused.status()).toBe(409);
      expect(((await refused.json()) as { error: { code: string } }).error.code).toBe("flow_suspended");

      await page.goto("/settings/flow");
      await page.getByTestId("flow-stop-toggle").click();
      await page.getByRole("alertdialog").getByRole("button", { name: "Resume Flow" }).click();
      await expect(page.getByTestId("flow-emergency-stop")).toHaveAttribute("data-stopped", "false");
      await page.goto("/flow");
      await expect(page.getByTestId("flow-page")).toBeVisible();
      await expect(page.getByTestId("flow-suspended-banner")).toHaveCount(0);
      const run = await runWorkflow(page, id!);
      await waitForState(page.request, run.id, "completed");
      expect((await getWorkflow(page.request, id!)).suspended).toBe(false);

      // Turning Flow off with the settings form: the pages say so and runs are refused until it's on again.
      await page.goto("/settings/flow");
      await page.getByTestId("flow-enabled").click();
      const savedOff = page.waitForResponse((r) => r.url().endsWith("/api/v1/settings/flow") && r.request().method() === "PUT");
      await page.getByRole("button", { name: "Save changes" }).click();
      expect((await savedOff).ok()).toBeTruthy();
      await page.goto("/flow");
      await expect(page.getByTestId("flow-off-banner")).toBeVisible();
      const off = await page.request.post(`/api/v1/flow/workflows/${id}/run`, { data: {}, headers: { "X-CSRF-Token": await csrf(page) } });
      expect(((await off.json()) as { error: { code: string } }).error.code).toBe("flow_disabled");
      await page.goto("/settings/flow");
      await page.getByTestId("flow-enabled").click();
      const savedOn = page.waitForResponse((r) => r.url().endsWith("/api/v1/settings/flow") && r.request().method() === "PUT");
      await page.getByRole("button", { name: "Save changes" }).click();
      expect((await savedOn).ok()).toBeTruthy();
      await page.goto("/flow");
      await expect(page.getByTestId("flow-page")).toBeVisible();
      await expect(page.getByTestId("flow-off-banner")).toHaveCount(0);
    } finally {
      await resume();
      await deleteWorkflow(page, id);
    }
  });
});
