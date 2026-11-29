import { expect, test, type Page } from "@playwright/test";
import { login, unique, waitForLibrary } from "./helpers";
import { createWorkflow, csrf, deleteWorkflow, edge, getExecution, graph, node, runWorkflow, waitForState } from "./flow-helpers";

/**
 * Phase 29: Sonara Flow's branching nodes run for real on the server and worker: For Each over a list adds each
 * track to a playlist, Parallel fans out into branches that a Merge joins, and a sub-workflow runs another workflow
 * with inputs and hands back its variables. Everything here is deterministic on the CI library (the tracks come from
 * the library through the API; nothing depends on recommendations). Each test deletes what it made.
 */

interface ExecutionDetail {
  id: string;
  state: string;
  children?: { id: string; state: string; workflow?: { id: string; name: string } }[];
  steps: { node_id: string; state: string; item_index: number | null; output: Record<string, unknown> | null }[];
  variables?: Record<string, unknown>;
}

async function detail(page: Page, id: string): Promise<ExecutionDetail> {
  return (await (await page.request.get(`/api/v1/flow/executions/${id}`)).json()) as ExecutionDetail;
}

async function libraryTracks(page: Page, count: number): Promise<{ id: string; title: string }[]> {
  await waitForLibrary(page.request, count);
  const tracks = (await (await page.request.get(`/api/v1/tracks?limit=${count}&sort=title`)).json()) as { items: { id: string; title: string }[] };
  return tracks.items;
}

test.describe("Sonara Flow logic", () => {
  test.beforeEach(async ({ page }) => {
    await login(page);
  });

  test("For Each runs the item branch once per item: every track of the list lands in the playlist", async ({ page }) => {
    const tracks = await libraryTracks(page, 3);
    test.skip(tracks.length < 3, "Needs three tracks in the library (E2E_LIBRARY_PATH).");
    const headers = { "X-CSRF-Token": await csrf(page) };
    const playlist = (await (await page.request.post("/api/v1/playlists", { data: { name: unique("E2E For Each") }, headers })).json()) as { id: string };
    const name = unique("E2E for each");
    let id: string | null = null;
    try {
      const g = graph(
        [
          node("start", "trigger.manual"),
          node("loop", "logic.foreach", { items: "{{ trigger.input.track_ids }}", max_concurrency: 2 }, "Each track"),
          node("add", "action.playlist.add_track", { playlist_id: playlist.id, track_id: "{{ item }}" }, "Add it"),
          node("count", "variable.set", { name: "added", value: "{{ nodes.loop.count }}" }, "Count them"),
        ],
        [edge("start", "loop"), edge("loop", "add", "item"), edge("loop", "count", "done")],
      );
      ({ id } = await createWorkflow(page, name, { graph: g }, { publish: true }));
      const run = await runWorkflow(page, id!, { input: { track_ids: tracks.map((t) => t.id) } });
      await waitForState(page.request, run.id, "completed");
      const done = await detail(page, run.id);
      const adds = done.steps.filter((s) => s.node_id === "add");
      expect(adds).toHaveLength(3);
      expect(adds.every((s) => s.state === "completed")).toBeTruthy();
      expect(adds.map((s) => s.item_index).sort()).toEqual([0, 1, 2]);
      const loop = done.steps.find((s) => s.node_id === "loop");
      expect(loop?.output).toMatchObject({ count: 3 });
      expect(done.steps.find((s) => s.node_id === "count")?.state).toBe("completed");
      const entries = (await (await page.request.get(`/api/v1/playlists/${playlist.id}/entries`)).json()) as { items: { track: { id: string } | null }[] };
      expect(entries.items.map((e) => e.track?.id).sort()).toEqual(tracks.map((t) => t.id).sort());

      // The run page lists each item's step.
      await page.goto(`/flow/runs/${run.id}`);
      await expect(page.getByTestId("flow-run-summary")).toContainText("Completed");
      await expect(page.getByTestId("flow-step").filter({ hasText: "Add it" })).toHaveCount(3);
    } finally {
      await deleteWorkflow(page, id);
      await page.request.delete(`/api/v1/playlists/${playlist.id}`, { headers });
    }
  });

  test("Parallel fans out into branches and Merge waits for all of them before going on", async ({ page }) => {
    const name = unique("E2E parallel");
    let id: string | null = null;
    try {
      const g = graph(
        [
          node("start", "trigger.manual"),
          node("fan", "logic.parallel", { max_concurrency: 2 }, "Fan out"),
          node("a", "transform.template", { template: "left" }, "Left branch"),
          node("b", "transform.template", { template: "right" }, "Right branch"),
          node("join", "logic.merge", { mode: "all" }, "Join"),
          node("after", "variable.set", { name: "joined", value: "{{ nodes.a.text }}+{{ nodes.b.text }}" }, "After the join"),
        ],
        [edge("start", "fan"), edge("fan", "a"), edge("fan", "b"), edge("a", "join"), edge("b", "join"), edge("join", "after")],
      );
      ({ id } = await createWorkflow(page, name, { graph: g }, { publish: true }));
      const run = await runWorkflow(page, id!);
      await waitForState(page.request, run.id, "completed");
      const done = await detail(page, run.id);
      for (const nodeId of ["fan", "a", "b", "join", "after"]) {
        expect(done.steps.filter((s) => s.node_id === nodeId).map((s) => s.state), nodeId).toEqual(["completed"]);
      }
      const join = done.steps.find((s) => s.node_id === "join");
      expect((join?.output?.results as unknown[] | undefined)?.length).toBe(2);
      expect(done.steps.find((s) => s.node_id === "after")?.output).toMatchObject({ value: "left+right" });
    } finally {
      await deleteWorkflow(page, id);
    }
  });

  test("a sub-workflow runs another workflow with inputs and hands back its variables", async ({ page }) => {
    const childName = unique("E2E child");
    const parentName = unique("E2E parent");
    let childId: string | null = null;
    let parentId: string | null = null;
    try {
      const child = graph(
        [node("start", "trigger.manual"), node("greet", "variable.set", { name: "greeting", value: "Hello {{ trigger.input.who }}" }, "Greet")],
        [edge("start", "greet")],
      );
      ({ id: childId } = await createWorkflow(page, childName, { graph: child }, { publish: true }));
      const parent = graph(
        [
          node("start", "trigger.manual"),
          node("sub", "logic.subflow", { workflow_id: childId, inputs: { who: "Sonara" } }, "Run the child"),
          node("use", "variable.set", { name: "heard", value: "{{ nodes.sub.outputs.greeting }}" }, "Use its answer"),
        ],
        [edge("start", "sub"), edge("sub", "use")],
      );
      ({ id: parentId } = await createWorkflow(page, parentName, { graph: parent }, { publish: true }));
      const run = await runWorkflow(page, parentId!);
      await waitForState(page.request, run.id, "completed");
      const done = await detail(page, run.id);
      const sub = done.steps.find((s) => s.node_id === "sub");
      expect(sub?.state).toBe("completed");
      expect(sub?.output).toMatchObject({ state: "completed", outputs: { greeting: "Hello Sonara" } });
      expect(done.steps.find((s) => s.node_id === "use")?.output).toMatchObject({ value: "Hello Sonara" });
      const childRunId = String(sub?.output?.execution_id);
      expect((done.children ?? []).map((c) => c.id)).toContain(childRunId);
      expect((await getExecution(page.request, childRunId)).state).toBe("completed");

      // The parent's run page links the run it started, and that page links back.
      await page.goto(`/flow/runs/${run.id}`);
      await expect(page.getByTestId("flow-run-summary")).toContainText("Completed");
      await page.getByTestId("flow-run-children").getByRole("link", { name: childName }).click();
      await expect(page).toHaveURL(new RegExp(`/flow/runs/${childRunId}$`));
      await expect(page.getByTestId("flow-run-summary")).toContainText("Completed");
      await expect(page.getByTestId("flow-run-parent")).toHaveAttribute("href", `/flow/runs/${run.id}`);
    } finally {
      await deleteWorkflow(page, parentId);
      await deleteWorkflow(page, childId);
    }
  });
});
