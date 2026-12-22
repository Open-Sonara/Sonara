import { expect, test, type Page } from "@playwright/test";
import { login, unique } from "./helpers";

/**
 * Phase 44 (Sonara Visualizer), U2: the center for people. The gallery narrows to what fits a search and a kind, a preset
 * is adjusted and put back, a pasted preset is checked before it's kept, deleted and brought back from the bin; a
 * collection is made, filled, put in another order with the keyboard and saved; a ready-made rule is added, switched off
 * and asked about a song. Everything the spec makes is deleted again.
 */

const API = "/api/v1/visualizer";
const MINIMAL = `${API}/presets/builtin%3Aminimal`;

async function headers(page: Page) {
  return { "X-CSRF-Token": (await page.context().cookies()).find((c) => c.name === "sonara_csrf")?.value ?? "" };
}
async function call(page: Page, method: "patch" | "delete" | "post", url: string, data?: object) {
  const answer = await page.request[method](url, { ...(data ? { data } : {}), headers: await headers(page) });
  expect(answer.ok(), `${method} ${url}: ${answer.status()}`).toBe(true);
  return answer;
}
async function marks(page: Page, url: string) {
  return ((await (await page.request.get(url)).json()) as { marks: { controls: Record<string, unknown> } }).marks;
}

test.beforeEach(async ({ page }) => {
  await login(page);
  await call(page, "patch", `${API}/settings`, { enabled: true, rules_enabled: true });
});

test("presets: search and kinds, adjusting and restoring, an import checked before it's kept, delete and undo", async ({ page }) => {
  test.setTimeout(120_000);
  const name = unique("Pasted lines");
  const made: string[] = [];
  try {
    await page.goto("/visualizer");
    const all = page.getByTestId("viz-presets");
    await expect(all.getByTestId("viz-preset").first()).toBeVisible();

    // A search narrows the grid and says how many fit; "Clear all" goes back. (Tags count too: "minimal" finds Pulse as well.)
    await page.getByRole("searchbox", { name: "Search presets" }).fill("orrery");
    await expect(page.getByTestId("viz-found")).toHaveText("1 preset");
    await expect(all.getByTestId("viz-preset")).toHaveCount(1);
    await page.getByRole("button", { name: "Clear all" }).click();
    await expect(page).toHaveURL(/\/visualizer$/);

    // A kind: the keyboard goes on from the count of what was found.
    await page.getByRole("list", { name: "Kinds of presets" }).getByRole("button", { name: /^Spectrum/ }).click();
    await expect(page).toHaveURL(/category=spectrum/);
    await expect(page.getByTestId("viz-found")).toBeFocused();
    await expect(page.getByRole("button", { name: /^Remove the filter: / })).toBeVisible();
    await page.getByRole("button", { name: "Clear all" }).click();
    await expect(page.getByRole("list", { name: "Kinds of presets" })).toBeVisible(); // the whole gallery again, not the results

    // Adjusting saves for the person as they go; "Restore its own settings" puts it back.
    await call(page, "patch", `${MINIMAL}/marks`, { controls: null });
    // A card by its name: the title of its button (its heading is "Start Minimal" while something plays here, "Minimal" otherwise).
    const card = (title: string) => all.getByTestId("viz-preset").filter({ has: page.getByTitle(title, { exact: true }) });
    const minimal = card("Minimal");
    await minimal.getByTestId("viz-preset-menu").click();
    await page.getByTestId("viz-menu-adjust").click();
    const dialog = page.getByTestId("viz-preset-dialog");
    const slider = dialog.getByRole("slider").first();
    await slider.focus();
    await page.keyboard.press("ArrowRight");
    await expect.poll(async () => Object.keys((await marks(page, MINIMAL)).controls).length).toBe(1);
    await dialog.getByRole("button", { name: "Restore its own settings" }).click();
    await expect.poll(async () => Object.keys((await marks(page, MINIMAL)).controls).length).toBe(0);
    await page.keyboard.press("Escape");

    // A pasted preset: what it is first, then kept with the person's name, then shown.
    const document = ((await (await page.request.get(MINIMAL)).json()) as { document: { meta: Record<string, unknown> } }).document;
    await page.getByTestId("viz-import-open").click();
    const importing = page.getByTestId("viz-import");
    await importing.getByTestId("viz-import-paste").fill(JSON.stringify({ ...document, meta: { ...document.meta, name, author: "E2E" } }));
    await importing.getByRole("button", { name: "Read it" }).click();
    const item = importing.getByTestId("viz-import-item");
    await expect(item).toContainText("Sonara preset");
    await expect(item.getByLabel("Name")).toHaveValue(name);
    await item.getByRole("checkbox").uncheck(); // no still picture: quicker
    await importing.getByTestId("viz-import-save").click();
    await importing.getByRole("link", { name: "Show it" }).click();
    await expect(page).toHaveURL(/preset=preset%3A/);
    const ref = decodeURIComponent(new URL(page.url()).searchParams.get("preset") ?? "");
    made.push(ref);
    await expect(page.getByTestId("viz-opened").getByRole("heading", { name })).toBeVisible();

    // Deleted with undo: it goes to the recycle bin and comes back.
    const mine = card(name);
    await mine.getByTestId("viz-preset-menu").click();
    await page.getByTestId("viz-menu-delete").click();
    await expect(mine).toHaveCount(0);
    await page.getByRole("button", { name: "Undo" }).click();
    await expect(mine).toBeVisible();
  } finally {
    await call(page, "patch", `${MINIMAL}/marks`, { controls: null });
    for (const ref of made) await page.request.delete(`${API}/presets/${encodeURIComponent(ref)}`, { headers: await headers(page) });
  }
});

test("collections: made, filled from the gallery, put in another order with the keyboard and saved", async ({ page }) => {
  test.setTimeout(120_000);
  const name = unique("Evenings");
  let id: string | null = null;
  try {
    await page.goto("/visualizer/collections");
    await page.getByTestId("viz-collection-new").click();
    await page.getByLabel("Name").fill(name);
    await page.getByTestId("viz-collection-create").click();
    await expect(page).toHaveURL(/\/visualizer\/collections\/[0-9a-f-]{36}$/);
    id = page.url().split("/").pop() ?? null;
    await expect(page.getByRole("heading", { level: 2, name })).toBeVisible();

    await page.getByTestId("viz-collection-add").click();
    const picker = page.getByTestId("viz-preset-picker");
    await picker.getByRole("checkbox", { name: "Aurora" }).check();
    await picker.getByRole("checkbox", { name: "Minimal" }).check();
    await picker.getByTestId("viz-picker-add").click();
    const rows = page.getByTestId("viz-collection-items").getByRole("listitem");
    await expect(rows).toHaveCount(2);
    const first = await rows.first().getAttribute("data-row-key");

    await rows.first().focus();
    await page.keyboard.press("Alt+ArrowDown");
    await expect(rows.nth(1)).toHaveAttribute("data-row-key", first ?? "");
    await page.getByLabel("Shuffled, by weight").check();
    await page.getByRole("button", { name: /^More weight for Aurora/ }).click();
    await page.getByTestId("viz-collection-save").click();
    await expect(page.getByTestId("viz-collection-save")).toBeDisabled();

    // The button is disabled while the save is under way too: what counts is what the server has.
    type Saved = { config: { order: string; items: { ref: string; weight: number }[] } };
    const stored = async () => (await (await page.request.get(`${API}/collections/${id}`)).json()) as Saved;
    await expect.poll(async () => (await stored()).config.order).toBe("weighted");
    const saved = await stored();
    expect(saved.config.items[1].ref).toBe(first);
    expect(saved.config.items.find((i) => i.ref === "builtin:aurora")?.weight).toBe(2);

    await page.getByRole("link", { name: "Collections" }).first().click();
    await expect(page.getByTestId("viz-collections").getByRole("heading", { name })).toBeVisible();
  } finally {
    if (id) await page.request.delete(`${API}/collections/${id}`, { headers: await headers(page) });
  }
});

test("rules: a ready-made one added under its own name, switched off, and asked about a song", async ({ page }) => {
  test.setTimeout(120_000);
  const name = unique("Evenings rule");
  let id: string | null = null;
  try {
    await page.goto("/visualizer/rules");
    // Examples already added under their own names aren't offered again: the first of those that need no genre.
    await page.getByTestId("viz-rule-example").filter({ hasText: /^(Evenings|Music videos|Nightcore)/ }).first().getByRole("button", { name: "Use this" }).click();
    const editor = page.getByTestId("viz-rule-editor");
    await expect(editor.getByRole("heading", { name: "New rule" })).toBeVisible();
    await editor.getByLabel(/^Name/).fill(name);
    await editor.getByTestId("viz-rule-save").click();
    await expect(editor).toBeHidden();

    const row = page.getByTestId("viz-rule").filter({ hasText: name });
    await expect(row).toContainText("When");
    id = await row.getAttribute("data-id");
    await row.getByRole("switch", { name: `Use the rule ${name}` }).click();
    await expect.poll(async () => ((await (await page.request.get(`${API}/rules`)).json()) as { items: { id: string; enabled: boolean }[] }).items.find((r) => r.id === id)?.enabled).toBe(false);

    const check = page.getByTestId("viz-rule-check");
    await check.getByLabel("Another song").check();
    await check.getByRole("button", { name: /^Song:/ }).click();
    await page.getByRole("textbox", { name: "Search: Song" }).fill("a");
    await page.getByRole("option").first().click();
    await check.getByTestId("viz-rule-check-run").click();
    await expect(check.getByTestId("viz-rule-check-result")).toContainText("It would show");
    await expect(check.getByTestId("viz-rule-check-result")).toContainText(name);
  } finally {
    if (id) await page.request.delete(`${API}/rules/${id}`, { headers: await headers(page) });
  }
});
