import { expect, test, type Page } from "@playwright/test";
import { login, unique, waitForLibrary } from "./helpers";

interface TrackSummary {
  id: string;
  title: string;
  year: number | null;
  album: { id: string; title: string } | null;
}

async function api<T>(page: Page, path: string): Promise<T> {
  const response = await page.request.get(`/api/v1${path}`);
  expect(response.ok(), `GET ${path}`).toBeTruthy();
  return (await response.json()) as T;
}

async function csrf(page: Page): Promise<string> {
  return (await page.context().cookies()).find((c) => c.name === "sonara_csrf")?.value ?? "";
}

async function pick(page: Page, combobox: ReturnType<Page["getByRole"]>, option: string | RegExp) {
  await combobox.click();
  await page.getByRole("option", { name: option }).first().click();
}

async function savedPlaylistId(page: Page): Promise<string> {
  await page.waitForURL(/\/playlists\/[^/]+$/);
  return page.url().split("/playlists/")[1];
}

test.describe("smart playlists, tags and ratings", () => {
  const playlists: string[] = [];
  const tags: string[] = [];
  const rated: string[] = [];

  test.beforeEach(async ({ page }) => {
    await login(page);
    const count = await waitForLibrary(page.request, 2);
    test.skip(count < 2, "Needs at least two tracks. Set E2E_LIBRARY_PATH when running the setup project.");
  });

  test.afterEach(async ({ page }) => {
    const token = await csrf(page);
    const headers = { "X-CSRF-Token": token };
    for (const id of playlists.splice(0)) await page.request.delete(`/api/v1/playlists/${id}`, { headers });
    for (const id of tags.splice(0)) await page.request.delete(`/api/v1/tags/${id}`, { headers });
    for (const id of rated.splice(0)) await page.request.delete(`/api/v1/me/ratings/track/${id}`, { headers });
  });

  test("creates a smart playlist from the Recently Added template, and manual adds are blocked", async ({ page }) => {
    const name = unique("E2E Recent");
    await page.goto("/smart-playlists");
    await page.getByRole("list", { name: "Templates" }).getByRole("link", { name: "Recently Added" }).click();
    await expect(page.getByRole("heading", { level: 1, name: "New smart playlist" })).toBeVisible();
    const nameField = page.getByLabel("Name", { exact: true });
    await expect(nameField).toHaveValue("Recently Added");
    await nameField.fill(name);
    await expect(page.getByTestId("rule-condition")).toHaveCount(1);
    await expect(page.getByTestId("preview-matched")).not.toHaveText("0");
    await page.getByRole("button", { name: "Create smart playlist" }).click();
    const id = await savedPlaylistId(page);
    playlists.push(id);

    await expect(page.getByTestId("playlist-title")).toHaveText(name);
    await expect(page.getByTestId("smart-badge")).toHaveText(/Auto-updating/);
    await expect(page.getByTestId("smart-summary")).toContainText("Date added in the last 30 days");
    await expect(page.getByTestId("playlist-entries").getByTestId("track-row").first()).toBeVisible();
    // No selection or removal on a smart playlist.
    await expect(page.getByTestId("playlist-entries").getByRole("checkbox")).toHaveCount(0);

    // It isn't offered as a target for "Add to playlist"…
    const albums = await api<{ items: { id: string }[] }>(page, "/albums?sort=title&limit=1");
    await page.goto(`/albums/${albums.items[0].id}`);
    const row = page.getByTestId("track-row").first();
    const title = ((await row.getAttribute("aria-label")) ?? "").split(" by ")[0];
    await row.getByRole("button", { name: `More actions for ${title}` }).click();
    await page.getByRole("menuitem", { name: "Add to playlist" }).hover();
    await expect(page.getByRole("menuitem", { name })).toHaveCount(0);
    await page.keyboard.press("Escape");
    // …and the API refuses it.
    const tracks = await api<{ items: TrackSummary[] }>(page, "/tracks?limit=1");
    const add = await page.request.post(`/api/v1/playlists/${id}/tracks`, { data: { track_ids: [tracks.items[0].id] }, headers: { "X-CSRF-Token": await csrf(page) } });
    expect(add.status()).toBe(403);
  });

  test("builds a nested rule with a live preview, then picks up a rated track after editing the rules", async ({ page }) => {
    const all = await api<{ items: TrackSummary[] }>(page, "/tracks?sort=title&limit=200");
    const years = [...new Set(all.items.map((t) => t.year).filter((y): y is number => typeof y === "number"))].sort();
    test.skip(years.length === 0, "Needs tracks with a release year.");
    const year = years[0];
    const expected = all.items.filter((t) => t.year === year).length;

    const name = unique("E2E Nested");
    await page.goto("/smart-playlists/new");
    await page.getByLabel("Name", { exact: true }).fill(name);
    const root = page.getByTestId("rule-root");
    // Match any of: genre is Rock, or (all of: release year between year and year).
    await pick(page, root.getByRole("combobox", { name: "Match" }).first(), "any");
    await root.getByRole("button", { name: "Genre" }).click();
    await page.getByRole("textbox", { name: "Search: Genre" }).fill("Rock");
    await page.getByRole("option", { name: "Rock", exact: true }).click();
    await root.getByRole("button", { name: "Add group" }).last().click();
    const group = page.getByTestId("rule-group");
    await expect(group).toHaveCount(1);
    await pick(page, group.getByRole("combobox", { name: "Field" }), "Release year");
    await pick(page, group.getByRole("combobox", { name: "Operator" }), "between");
    await group.getByLabel("Release year from").fill(String(year));
    await group.getByLabel("Release year to").fill(String(year));
    await expect(page.getByTestId("preview-matched")).toHaveText(String(expected));
    await page.getByRole("button", { name: "Create smart playlist" }).click();
    const id = await savedPlaylistId(page);
    playlists.push(id);
    await expect(page.getByTestId("smart-summary")).toContainText(`Release year between ${year} and ${year}`);
    await expect(page.getByTestId("playlist-entries").getByTestId("track-row")).toHaveCount(expected);

    // Rate a track 4 stars from its menu.
    const target = all.items.find((t) => t.year !== year && t.album) ?? all.items[0];
    rated.push(target.id);
    await page.goto(`/albums/${target.album!.id}`);
    const row = page.getByTestId("track-row").filter({ hasText: target.title }).first();
    await row.getByRole("button", { name: `More actions for ${target.title}` }).click();
    await page.getByRole("menuitem", { name: "Rate" }).hover();
    await page.getByRole("menuitem", { name: "4 stars" }).click();
    await expect(page.getByText("Rated 4 stars").first()).toBeVisible();

    // Change the rules to "rating greater than 3".
    await page.goto(`/playlists/${id}`);
    await page.getByRole("link", { name: "Edit rules" }).click();
    await expect(page.getByRole("heading", { level: 1, name: "Edit smart playlist" })).toBeVisible();
    await page.getByTestId("rule-group").getByRole("button", { name: "Remove group" }).click();
    const rootEdit = page.getByTestId("rule-root");
    const condition = rootEdit.getByTestId("rule-condition").first();
    await pick(page, condition.getByRole("combobox", { name: "Field" }), /^Rating/);
    await pick(page, condition.getByRole("combobox", { name: "Operator" }), "greater than");
    await condition.getByLabel("Rating", { exact: true }).fill("3");
    await expect(condition.getByText("Uses your listening history")).toBeVisible();
    await expect(page.getByTestId("preview-matched")).toHaveText("1");
    await page.getByRole("button", { name: "Save rules" }).click();
    await savedPlaylistId(page);
    await expect(page.getByTestId("smart-summary")).toContainText("Rating greater than 3 stars");
    await expect(page.getByTestId("playlist-entries").getByTestId("track-row")).toHaveCount(1);
    await expect(page.getByTestId("playlist-entries")).toContainText(target.title);
  });

  test("rules go by a period, and a playlist that Insights fills has none to edit", async ({ page }) => {
    const every = await page.request.post("/api/v1/smart-playlists/preview", { data: { rules: { match: "all", rules: [] } }, headers: { "X-CSRF-Token": await csrf(page) } });
    const { matched: total } = (await every.json()) as { matched: number };
    const name = unique("E2E Period");
    await page.goto("/smart-playlists/new");
    await page.getByLabel("Name", { exact: true }).fill(name);
    const condition = page.getByTestId("rule-condition").first();
    await pick(page, condition.getByRole("combobox", { name: "Field" }), /^Plays in a period/);
    await expect(condition.getByRole("combobox", { name: "Period" })).toHaveText("This year");
    await pick(page, condition.getByRole("combobox", { name: "Operator" }), "less than");
    await condition.getByLabel("Plays in a period", { exact: true }).fill("1");
    await pick(page, condition.getByRole("combobox", { name: "Period" }), "Between two dates");
    await condition.getByLabel("First day").fill("2001-01-01");
    await condition.getByLabel("Last day").fill("2001-12-31");
    // Nobody played anything here in 2001.
    await expect(page.getByTestId("preview-matched")).toHaveText(total.toLocaleString());
    await page.getByRole("button", { name: "Create smart playlist" }).click();
    playlists.push(await savedPlaylistId(page));
    await expect(page.getByTestId("smart-summary")).toContainText("Plays less than 1 (");
    await expect(page.getByTestId("smart-summary")).toContainText("2001");

    const asked = { dataset: "history_days", period: { preset: "lifetime" }, filters: { field: "weekday", op: "in", value: ["1", "2", "3", "4", "5", "6", "7"] } };
    const made = await page.request.post("/api/v1/insights/playlists", { data: { kind: "smart", name: unique("E2E Insights"), items: asked }, headers: { "X-CSRF-Token": await csrf(page) } });
    expect(made.status(), await made.text()).toBe(201);
    const { playlist_id: id, rules } = (await made.json()) as { playlist_id: string; rules: boolean };
    expect(rules).toBe(false);
    playlists.push(id);
    await page.goto(`/playlists/${id}`);
    await expect(page.getByTestId("smart-summary")).toContainText("From Sonara Insights:");
    await expect(page.getByRole("button", { name: "Refresh now" })).toBeVisible();
    await expect(page.getByRole("link", { name: "Edit rules" })).toHaveCount(0);
  });

  test("creates a tag, tags a track and finds it under the tag", async ({ page }) => {
    const tagName = unique("e2e-tag");
    await page.goto("/settings/tags");
    await page.getByLabel("Name", { exact: true }).fill(tagName);
    await page.getByRole("button", { name: "Create", exact: true }).click();
    await expect(page.getByTestId("tag-row").filter({ hasText: tagName })).toBeVisible();
    const tagList = await api<{ items: { id: string; name: string }[] }>(page, "/tags");
    const tag = tagList.items.find((t) => t.name === tagName)!;
    tags.push(tag.id);

    const all = await api<{ items: TrackSummary[] }>(page, "/tracks?sort=title&limit=1");
    const track = all.items[0];
    await page.goto(`/albums/${track.album!.id}`);
    const row = page.getByTestId("track-row").filter({ hasText: track.title }).first();
    await row.getByRole("button", { name: `More actions for ${track.title}` }).click();
    await page.getByRole("menuitem", { name: "Edit details…" }).click();
    const editor = page.getByTestId("track-editor");
    await editor.getByRole("button", { name: "Add tags" }).click();
    await page.getByRole("textbox", { name: "Search tags" }).fill(tagName);
    await page.getByRole("option", { name: new RegExp(tagName) }).click();
    await page.keyboard.press("Escape");
    await expect(editor.getByRole("list", { name: "Selected tags" })).toContainText(tagName);
    await editor.getByRole("button", { name: "Save" }).click();
    await expect(editor).toBeHidden();

    await page.goto(`/tags/${tag.id}`);
    await expect(page.getByTestId("browse-title")).toHaveText(tagName);
    await expect(page.getByRole("list", { name: "Tracks" }).getByTestId("track-row").filter({ hasText: track.title })).toBeVisible();
    await page.goto("/genres");
    await expect(page.getByTestId("tag-tile").filter({ hasText: tagName })).toBeVisible();
  });
});
