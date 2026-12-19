import { randomUUID } from "node:crypto";
import { readFileSync } from "node:fs";
import AxeBuilder from "@axe-core/playwright";
import { expect, test, type APIResponse, type Browser, type Page, type Route } from "@playwright/test";
import { createWorkflow, edge, graph, node } from "./flow-helpers";
import { deleteUserAccount, findAlbum, login, unique } from "./helpers";

/**
 * Phase 43 (Sonara Insights), dashboards, filters, reports, files and playlists from results: a dashboard is made of a question
 * and ready-made widgets, rearranged with the keyboard, filtered for a moment, and shown on a phone; its list of tracks
 * becomes a playlist that's filled again by itself; its numbers are saved as a file; a report is made, sent to somebody
 * here and read by them, put on a schedule, saved as a file and imported; a workflow's step chooses a report by name; and
 * what a module adds is asked only after somebody says yes (its answers are made up here: the test server has no such
 * module). Every test makes people of its own and deletes them at the end, with everything they made.
 */

const TAGS = ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"];
const PASSWORD = "e2e insights passphrase";
const DAY = 86_400_000;

async function headersFor(page: Page): Promise<Record<string, string>> {
  return { "X-CSRF-Token": (await page.context().cookies()).find((c) => c.name === "sonara_csrf")?.value ?? "" };
}

async function body<T>(response: APIResponse): Promise<T> {
  expect(response.ok(), `${response.url()}: ${response.status()} ${await response.text()}`).toBeTruthy();
  return (await response.json()) as T;
}

async function axe(page: Page, selector = "[data-testid=insights-shell]") {
  await page.waitForTimeout(300); // Radix animations
  const result = await new AxeBuilder({ page }).withTags(TAGS).include(selector).analyze();
  expect(result.violations.filter((v) => v.impact === "serious" || v.impact === "critical").map((v) => `${v.id}: ${v.nodes[0]?.target.join(" ")}`)).toEqual([]);
}

/** Nothing is wider than the window, once the page is laid out for it: a window that was just made narrow still has the sidebar for a moment. */
async function fits(page: Page) {
  await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth), { message: "the page must not scroll sideways" }).toBeLessThanOrEqual(0);
  await expect.poll(() => page.evaluate(() => { const m = document.querySelector("#main"); return m ? m.scrollWidth - m.clientWidth : 0; }), { message: "the content must not scroll sideways" }).toBeLessThanOrEqual(0); // prettier-ignore
}

interface Person {
  page: Page;
  username: string;
}

/** People for one test, each in a browser of their own. The first one listened: 24 plays in the last days. Deleted afterwards. */
async function withPeople(admin: Page, browser: Browser, baseURL: string | undefined, names: string[], run: (people: Person[]) => Promise<void>) {
  const headers = await headersFor(admin);
  const album = await findAlbum(admin.request, 2);
  test.skip(!album, "Needs an album with two tracks. Set E2E_LIBRARY_PATH when running the setup project.");
  const tracks = (await body<{ items: { id: string; duration_ms: number }[] }>(await admin.request.get(`/api/v1/tracks?album_id=${album!.id}&sort=title&limit=2`))).items;
  const made: string[] = [];
  const people: Person[] = [];
  try {
    for (const [i, name] of names.entries()) {
      const username = unique("insights");
      const account = await body<{ id: string }>(await admin.request.post("/api/v1/users", { data: { username, password: PASSWORD, display_name: name, roles: ["user"] }, headers }));
      made.push(account.id);
      const page = await (await browser.newContext({ baseURL, viewport: { width: 1280, height: 900 }, acceptDownloads: true })).newPage();
      people.push({ page, username });
      await login(page, username, PASSWORD);
      if (i > 0) continue;
      const events = Array.from({ length: 24 }, (_, n) => {
        const track = tracks[n % 3 === 0 ? 1 : 0];
        return { client_event_id: randomUUID(), track_id: track.id, started_at: new Date(Date.now() - (3 + (n % 6)) * DAY - n * 20 * 60_000).toISOString(), played_ms: track.duration_ms, final: true };
      });
      const sent = await body<{ results: { counted: boolean }[] }>(await page.request.post("/api/v1/playback/events/batch", { data: { events }, headers: await headersFor(page) }));
      expect(sent.results.filter((r) => r.counted)).toHaveLength(24);
    }
    await run(people);
  } finally {
    for (const { page } of people) await page.context().close();
    for (const id of made) await deleteUserAccount(admin.request, id, headers);
  }
}

const widget = (page: Page, name: string | RegExp) => page.getByTestId("dashboard-grid").getByRole("article", { name });

/** A dashboard of one's own through the API: plays, and the tracks played most. */
async function makeDashboard(page: Page, name: string): Promise<string> {
  const config = {
    period: { preset: "last_30" },
    sections: [
      {
        title: "",
        widgets: [
          { id: "plays", type: "stat", title: "Plays", query: { dataset: "listening", metrics: ["plays"] }, size: { w: 2, h: 1 } },
          { id: "tracks", type: "table", title: "Most played", query: { dataset: "listening", metrics: ["plays"], dimensions: ["track"], limit: 10 }, size: { w: 2, h: 2 } },
        ],
      },
    ],
  };
  return (await body<{ id: string }>(await page.request.post("/api/v1/insights/dashboards", { data: { name, config }, headers: await headersFor(page) }))).id;
}

async function makeReport(page: Page, name: string): Promise<string> {
  const config = { widgets: [{ id: "plays", type: "stat", title: "Plays", query: { dataset: "listening", metrics: ["plays"] } }], period: { preset: "last_30" } };
  return (await body<{ id: string }>(await page.request.post("/api/v1/insights/reports", { data: { name, config }, headers: await headersFor(page) }))).id;
}

test.describe("Insights: dashboards and reports", () => {
  test.use({ actionTimeout: 20_000 });

  test("a dashboard is made of widgets, rearranged with the keyboard, filtered for a moment and deleted", async ({ page, browser, baseURL }) => {
    test.setTimeout(300_000); // deleting an account may wait for a backup
    await login(page);
    await withPeople(page, browser, baseURL, ["Dashboard Maker"], async ([{ page: p }]) => {
      await p.goto("/insights/dashboards");
      await expect(p.getByText("No dashboards yet")).toBeVisible();
      await expect(p.getByTestId("dashboard-templates")).toBeVisible();
      await axe(p);
      await p.getByTestId("dashboards-new").click();
      await p.getByRole("textbox", { name: "Name" }).fill("Evenings");
      await p.getByRole("button", { name: "Make it" }).click();

      // One question of one's own, drawn as what fits it, and one that's ready-made
      await p.getByRole("button", { name: "Add a widget" }).first().click();
      const builder = p.getByTestId("widget-builder");
      await builder.getByTestId("builder-question").click();
      await expect(builder.getByTestId("builder-preview")).toContainText("24");
      await builder.getByRole("combobox", { name: "Choose how to split it" }).or(builder.getByRole("button", { name: /^Choose how to split it/ })).click();
      const search = p.getByRole("textbox", { name: "Search: Choose how to split it" });
      if (await search.isVisible()) await search.fill("Track");
      await p.getByRole("option", { name: "Track", exact: true }).click();
      await builder.getByRole("radio", { name: "Table", exact: true }).click();
      await builder.getByTestId("builder-title").fill("Most played");
      await axe(p, "[data-testid=widget-builder]");
      await builder.getByTestId("builder-done").click();
      await expect(builder).toBeHidden();
      await p.getByTestId("dashboard-add-widget").click();
      await builder.getByTestId("builder-search").fill("listening time");
      await builder.getByRole("button", { name: /^Listening time\b/ }).first().click();
      await builder.getByTestId("builder-done").click();
      await expect(builder).toBeHidden();
      const order = () => p.getByTestId("dashboard-grid").getByRole("article").evaluateAll((all) => all.map((a) => a.getAttribute("aria-label")));
      await expect.poll(order).toEqual(["Most played", "Listening time"]);

      // Moved with the arrow keys, and the place is said
      await p.getByRole("button", { name: "Move “Listening time”", exact: true }).focus();
      await p.keyboard.press("ArrowLeft");
      await expect.poll(order).toEqual(["Listening time", "Most played"]);
      await expect(p.getByRole("button", { name: "Move “Listening time”", exact: true })).toBeFocused();
      await p.getByTestId("dashboard-save").click();
      await expect(p.getByTestId("dashboard-editbar")).toBeHidden();
      await p.reload();
      await expect.poll(order).toEqual(["Listening time", "Most played"]);
      await expect(widget(p, "Most played").getByRole("row")).toHaveCount(3); // the heading and two tracks

      // A filter in the address, for this time only: one of the two tracks
      const rows = widget(p, "Most played").getByRole("row");
      await expect(rows.nth(1)).toContainText("16");
      await p.getByTestId("insights-add-filter").click();
      const dialog = p.getByTestId("filter-dialog");
      await expect(dialog.getByTestId("filter-sentence")).toContainText("Nothing is filtered");
      await dialog.getByTestId("filter-add").click();
      await axe(p, "[data-testid=filter-dialog]");
      const field = dialog.getByTestId("filter-condition").first();
      await field.getByRole("combobox", { name: /^What/ }).or(field.getByRole("button", { name: /^What/ })).click();
      const what = p.getByRole("textbox", { name: "Search: What" });
      if (await what.isVisible()) await what.fill("Track");
      await p.getByRole("option", { name: "Track", exact: true }).click();
      await dialog.getByTestId("filter-values").click();
      const options = p.getByRole("option");
      await expect(options.first()).toBeVisible();
      await options.first().click();
      await p.keyboard.press("Escape");
      await expect(dialog.getByTestId("filter-sentence")).toContainText("Only what matches counts: Track is ");
      await dialog.getByTestId("filter-apply").click();
      await expect(p).toHaveURL(/[?&]f=|[?&]filters?=/);
      await expect(rows).toHaveCount(2);
      await p.getByTestId("dashboard-overridden").getByRole("button").click();
      await expect(rows).toHaveCount(3);

      // On a phone and in the dark
      await p.setViewportSize({ width: 360, height: 800 });
      await p.emulateMedia({ colorScheme: "dark" });
      await expect(rows).toHaveCount(3);
      await fits(p);
      await axe(p);
      await p.setViewportSize({ width: 1280, height: 900 });
      await p.emulateMedia({ colorScheme: "light" });

      await p.getByTestId("dashboard-menu").click();
      await p.getByRole("menuitem", { name: "Delete" }).click();
      await p.getByRole("alertdialog").getByRole("button", { name: "Delete" }).click();
      await expect(p.getByText("No dashboards yet")).toBeVisible();
    });
  });

  test("a list of tracks becomes a playlist that's filled again, and a widget a file", async ({ page, browser, baseURL }) => {
    test.setTimeout(300_000);
    await login(page);
    await withPeople(page, browser, baseURL, ["Playlist Maker"], async ([{ page: p }]) => {
      const id = await makeDashboard(p, "Lately");
      await p.goto(`/insights/dashboards/${id}`);
      const menu = p.getByRole("button", { name: "More about “Most played”" });
      await menu.click();
      await p.getByRole("menuitem", { name: "Make a playlist" }).click();
      const dialog = p.getByTestId("playlist-dialog");
      await axe(p, "[data-testid=playlist-dialog]");
      await dialog.getByRole("radio", { name: "A playlist that keeps itself up to date", exact: true }).click();
      await dialog.getByLabel("Name").fill("My two");
      await dialog.getByTestId("playlist-make").click();
      const made = p.getByTestId("playlist-made");
      await expect(made).toContainText("My two has 2 recordings.", { timeout: 30_000 });
      await made.getByRole("link", { name: "Open the playlist" }).click();
      await expect(p.getByTestId("playlist-title")).toHaveText("My two");
      await expect(p.getByTestId("playlist-entries").getByTestId("track-row")).toHaveCount(2);

      await p.goto(`/insights/dashboards/${id}`);
      await menu.click();
      await p.getByRole("menuitem", { name: "Save as a file" }).click();
      const file = p.getByTestId("export-dialog");
      await file.getByRole("radio", { name: /^Table \(CSV\)/ }).click();
      await file.getByTestId("export-make").click();
      await expect(file.getByTestId("export-state")).toHaveAttribute("data-status", "ready", { timeout: 60_000 });
      const [download] = await Promise.all([p.waitForEvent("download"), file.getByTestId("export-download").click()]);
      const lines = readFileSync(await download.path(), "utf8").trim().split(/\r?\n/);
      expect(lines.length).toBe(3);
      expect(lines[1]).toMatch(/\b16\b/);
      await p.keyboard.press("Escape");
      await expect(menu).toBeFocused();

      await p.goto("/insights/exports");
      const row = p.getByTestId("export-row");
      await expect(row).toHaveCount(1);
      await axe(p);
      await row.getByRole("button", { name: /^Delete/ }).click();
      const sure = p.getByRole("alertdialog");
      if (await sure.isVisible().catch(() => false)) await sure.getByRole("button", { name: "Delete" }).click();
      await expect(row).toHaveCount(0);
    });
  });

  test("a report is made, sent to somebody here, put on a schedule, and taken to another place as a file", async ({ page, browser, baseURL }) => {
    test.setTimeout(300_000);
    await login(page);
    await withPeople(page, browser, baseURL, ["Report Writer", "Report Reader"], async ([{ page: p }, reader]) => {
      const id = await makeReport(p, "How much I listened");
      await p.goto("/insights/reports");
      await p.getByTestId("report-row").getByRole("link", { name: "How much I listened" }).first().click();
      await expect(p.getByTestId("report-schedule")).toHaveText("Only when you ask for it.");
      await axe(p);

      // Who else gets it: somebody found by name
      await p.getByTestId("report-change-recipients").click();
      const people = p.getByTestId("report-recipients-dialog");
      await expect(people.getByTestId("report-recipients-rule")).toBeVisible();
      await people.getByRole("searchbox").or(people.getByRole("textbox")).first().fill(reader.username);
      await people.getByRole("list", { name: "People found" }).getByRole("button").first().click();
      await expect(people.getByTestId("report-recipients")).toContainText("Report Reader");
      await p.keyboard.press("Escape");
      await expect(p.getByTestId("report-people")).toHaveText("Report Reader");

      // Made now, for them too
      await p.getByTestId("report-start").click();
      const start = p.getByTestId("report-start-dialog");
      await start.getByRole("switch").click();
      await start.getByTestId("report-start-confirm").click();
      const run = p.getByTestId("report-document");
      await expect(run).toHaveAttribute("data-status", "ready", { timeout: 90_000 });
      await expect(run).toContainText("24");
      await axe(p);
      await reader.page.goto("/insights/reports");
      await reader.page.getByTestId("report-received").getByRole("link").first().click();
      await expect(reader.page.getByTestId("report-document").or(reader.page.getByTestId("report-received-page"))).toBeVisible();
      if (await reader.page.getByTestId("report-received-page").isVisible()) await reader.page.getByTestId("report-received-page").getByRole("link", { name: /Last 30 days/ }).first().click();
      await expect(reader.page.getByTestId("run-from-other")).toContainText("These are numbers of Report Writer as others may see them");
      await expect(reader.page.getByTestId("report-document")).toContainText("24");

      // Every Monday at seven, with the next times in words
      await p.goto(`/insights/reports/${id}`);
      await p.getByTestId("report-change-schedule").click();
      const when = p.getByTestId("report-schedule-dialog");
      const itself = when.getByRole("switch");
      if ((await itself.getAttribute("aria-checked")) !== "true") await itself.click();
      await expect(when.getByTestId("schedule-next")).toContainText("Next");
      await when.getByRole("button", { name: "Save" }).click();
      await expect(when).toBeHidden();
      await expect(p.getByTestId("report-schedule")).toHaveText(/^Every Monday at /);

      // Its setup as a file makes another one, that isn't made by itself
      await p.getByTestId("report-menu").click();
      const [download] = await Promise.all([p.waitForEvent("download"), p.getByRole("menuitem", { name: "Save its setup to share" }).click()]);
      const path = await download.path();
      expect(readFileSync(path, "utf8")).not.toMatch(/\b24\b/); // never the numbers
      await p.goto("/insights/reports");
      await p.getByTestId("reports-import").click();
      const importing = p.getByTestId("insights-import");
      await importing.getByTestId("insights-import-file").setInputFiles({ name: "report.json", mimeType: "application/json", buffer: readFileSync(path) });
      await importing.getByRole("textbox", { name: "Name" }).fill("Brought along");
      await importing.getByTestId("insights-import-make").click();
      await expect(p.getByRole("heading", { level: 2, name: "Brought along" })).toBeVisible();
      await expect(p.getByTestId("report-schedule")).not.toHaveText(/^Every/);

      // Deleted: the reader can't open it any more
      await p.goto(`/insights/reports/${id}`);
      await p.getByTestId("report-menu").click();
      await p.getByRole("menuitem", { name: "Delete" }).click();
      await p.getByRole("alertdialog").getByRole("button", { name: "Delete" }).click();
      await expect(p).toHaveURL(/\/insights\/reports$/);
      await reader.page.reload();
      await expect(reader.page.getByText("This report isn’t there")).toBeVisible();
    });
  });

  test("a workflow's step chooses a report by its name", async ({ page }) => {
    await login(page);
    const name = unique("report");
    const report = await makeReport(page, name);
    const workflow = await createWorkflow(page, unique("flow-insights"), { graph: graph([node("start", "trigger.manual"), node("make", "action.insights.run_report")], [edge("start", "make")]) });
    const headers = await headersFor(page);
    try {
      await page.goto(`/flow/${workflow.id}`);
      await page.locator('.react-flow__node[data-id="make"]').click();
      await page.getByRole("button", { name: "Choose instead" }).first().click(); // it starts with the trigger's report
      await page.getByRole("button", { name: /^Report\b/ }).or(page.getByRole("combobox", { name: /^Report\b/ })).first().click();
      const search = page.getByRole("textbox", { name: /^Search: Report/ });
      if (await search.isVisible().catch(() => false)) await search.fill(name);
      await page.getByRole("option", { name }).click();
      await expect
        .poll(async () => (await body<{ draft: { nodes: { id: string; config: Record<string, unknown> }[] } }>(await page.request.get(`/api/v1/flow/workflows/${workflow.id}`))).draft.nodes.find((n) => n.id === "make")?.config.report_id)
        .toBe(report);
      await expect(page.locator('.react-flow__node[data-id="make"]')).toContainText(name);
    } finally {
      await page.request.delete(`/api/v1/flow/workflows/${workflow.id}`, { headers });
      await page.request.delete(`/api/v1/insights/reports/${report}`, { headers });
    }
  });

  test("what a module adds gets nothing until somebody ticks it", async ({ page }) => {
    await login(page);
    // Without a module that adds something, the page says so (or shows those of this server)
    await page.goto("/insights/settings/modules");
    await expect(page.getByTestId("extensions-page")).toBeVisible();
    await axe(page);

    const steps = {
      id: "module:example.steps:steps", module_id: "example.steps", module_name: "Steps", key: "steps", kind: "metric", kind_label: "Number", label: "Steps", description: "How many steps your phone counted.", personal: true,
      inputs: [{ id: "listening_days", label: "Days", description: "How many plays on each day." }, { id: "top_artists", label: "Artists", description: "Your most played artists." }],
      fields: {}, allowed: false, chosen_inputs: [] as string[], settings: {}, available: true, problem: null, unit: "count", file: null, can_refresh: true, computed_at: null as string | null, warning: null,
    }; // prettier-ignore
    let now = steps;
    const asked: unknown[] = [];
    await page.route("**/api/v1/insights/extensions**", async (route: Route) => {
      const request = route.request();
      if (request.method() === "PUT") {
        asked.push(request.postDataJSON());
        now = { ...steps, allowed: true, chosen_inputs: (request.postDataJSON() as { inputs: string[] }).inputs, computed_at: new Date().toISOString() };
        return route.fulfill({ json: now });
      }
      if (request.method() === "DELETE") {
        now = steps;
        return route.fulfill({ status: 204 });
      }
      return route.fulfill({ json: { items: [now] } });
    });
    await page.goto("/insights/settings");
    await page.getByTestId("insights-modules").getByRole("link").click();
    const row = page.getByTestId("extension");
    await row.getByTestId("extension-on").click();
    const dialog = page.getByTestId("extension-dialog");
    for (const box of await dialog.getByRole("checkbox").all()) await expect(box).not.toBeChecked();
    await axe(page, "[data-testid=extension-dialog]");
    await dialog.getByRole("checkbox", { name: "Days" }).click();
    await dialog.getByTestId("extension-save").click();
    expect(asked).toEqual([{ inputs: ["listening_days"], settings: {} }]);
    await expect(row).toContainText("Gets: Days.");
    await expect(row.getByTestId("extension-menu")).toBeFocused();
    await page.setViewportSize({ width: 360, height: 800 });
    await fits(page);
    await axe(page);
    await row.getByTestId("extension-menu").click();
    await page.getByRole("menuitem", { name: "Turn off" }).click();
    await page.getByRole("alertdialog").getByRole("button", { name: "Turn off" }).click();
    await expect(row.getByTestId("extension-on")).toBeFocused();
  });
});
