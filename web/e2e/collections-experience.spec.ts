import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page } from "@playwright/test";
import { deleteUserAccount, findAlbum, login, unique } from "./helpers";

/**
 * Phase 35 (Sonara Collections) experience: the overview (counters, widgets, pinning), a collection's page with its
 * listening modes and matrix, and sharing with another person. Recordings that satisfy requirements come from other
 * parts of Collections, so the listening list and the matrix are served with `page.route` from real library tracks;
 * everything else is the real server. Each test removes what it made.
 */

const TAGS = ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"];

async function csrf(page: Page): Promise<string> {
  return (await page.context().cookies()).find((c) => c.name === "sonara_csrf")?.value ?? "";
}

async function noSeriousViolations(page: Page, include: string) {
  await page.waitForTimeout(300);
  const result = await new AxeBuilder({ page }).withTags(TAGS).include(include).analyze();
  const blocking = result.violations.filter((v) => v.impact === "serious" || v.impact === "critical");
  expect(blocking.map((v) => `${v.id}: ${v.help}`)).toEqual([]);
}

async function createCollection(page: Page, name: string): Promise<string> {
  const created = await page.request.post("/api/v1/collections", { data: { kind: "recording_set", name }, headers: { "X-CSRF-Token": await csrf(page) } });
  expect(created.status(), await created.text()).toBe(201);
  return ((await created.json()) as { id: string }).id;
}

async function removeCollection(page: Page, id: string | null) {
  if (id) await page.request.delete(`/api/v1/collections/${id}`, { headers: { "X-CSRF-Token": await csrf(page) } });
}

test.describe("Sonara Collections experience", () => {
  test.beforeEach(async ({ page }) => {
    await login(page);
  });

  test("the overview: counters, widgets and pinning, also at phone width", async ({ page }) => {
    const headers = { "X-CSRF-Token": await csrf(page) };
    const before = (await (await page.request.get("/api/v1/collections/overview")).json()) as { widgets: { widgets: string[]; hidden: string[] }; pinned: boolean };
    try {
      await page.goto("/collections");
      await expect(page.getByTestId("collections-overview")).toBeVisible();
      await expect(page.getByRole("navigation", { name: "Collections" }).getByRole("link", { name: "Overview" })).toHaveAttribute("aria-current", "page");
      await expect(page.getByTestId("counter-collections")).toBeVisible();
      await expect(page.getByTestId("counter-missing_originals").locator("xpath=..")).toContainText("Whole library");
      await noSeriousViolations(page, '[data-testid="collections-shell"]');

      // Hide a widget; it stays hidden after a reload (saved for the account).
      await page.getByTestId("collections-customize").click();
      const dialog = page.getByTestId("widgets-dialog");
      await noSeriousViolations(page, '[data-testid="widgets-dialog"]');
      await dialog.getByRole("checkbox", { name: "Recently discovered releases" }).uncheck();
      await dialog.getByRole("button", { name: "Save" }).click();
      await expect(page.getByTestId("widget-recently_discovered")).toHaveCount(0);
      await page.reload();
      await expect(page.getByTestId("widget-recently_completed")).toBeVisible();
      await expect(page.getByTestId("widget-recently_discovered")).toHaveCount(0);

      // Pin the center to the sidebar.
      if (!before.pinned) {
        await page.getByRole("button", { name: "Pin to sidebar" }).click();
        await expect(page.getByRole("button", { name: "Unpin from sidebar" })).toBeVisible();
      }

      // 360 px: nothing wider than the screen, targets at least 24 px.
      await page.setViewportSize({ width: 360, height: 760 });
      await page.reload();
      await expect(page.getByTestId("collections-overview")).toBeVisible();
      const overflow = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
      expect(overflow).toBeLessThanOrEqual(1);
      const box = await page.getByTestId("collections-customize").boundingBox();
      expect(box && box.height).toBeGreaterThanOrEqual(24);
    } finally {
      await page.request.put("/api/v1/me/workspace/panels/collections_dashboard", { data: before.widgets, headers });
      if (!before.pinned) await page.request.delete("/api/v1/me/library/pins?key=page%3Acollections", { headers });
    }
  });

  test("a collection's page plays its available recordings and shows the matrix", async ({ page }) => {
    const album = await findAlbum(page.request, 2);
    test.skip(!album, "Needs an album with two tracks. Set E2E_LIBRARY_PATH when running the setup project.");
    const tracks = ((await (await page.request.get(`/api/v1/tracks?album_id=${album!.id}&sort=title&limit=100`)).json()) as { items: { id: string; title: string }[] }).items;
    const name = unique("E2E listening");
    const id = await createCollection(page, name);
    try {
      // The recordings that satisfy this collection, as the identity part of Collections would report them.
      await page.route(`**/api/v1/collections/${id}/listen**`, async (route) => {
        const mode = new URL(route.request().url()).searchParams.get("mode") ?? "in_order";
        const list = mode === "album_marathon" ? [] : tracks.slice(0, 2);
        await route.fulfill({
          json: { mode, label: mode, description: "", tracks: list, total: list.length, truncated: false, skipped_unavailable: 1,
                  message: list.length ? null : "No album in this collection is complete yet.", context: { type: "collection", id, name } },
        });
      });
      await page.route(`**/api/v1/collections/${id}/matrix**`, async (route) => {
        const cells = tracks.slice(0, 2).map((t, i) => ({ requirement_id: `r${i}`, label: String(i + 1), disc: 1, position: i + 1, title: t.title, artist: null,
          state: i === 0 ? "owned" : "missing", state_label: "", satisfaction: i === 0 ? "owned" : "missing", requirement_state: "eligible", exclusion_reason: null,
          playable: i === 0 ? true : null, track_id: i === 0 ? t.id : null, missing_recording_id: null, missing_status: null, length_ms: 200_000, kind: "edition_track" }));
        await route.fulfill({
          json: { rows: [{ id: "edition:1", edition_id: "1", title: album!.title, artist: null, edition_label: null, release_date: "2001", release_types: ["album"], album_id: album!.id,
                          release_group_id: null, catalog_state: "complete", requirements: 2, eligible: 2, owned: 1, excluded: 0, complete: false, completion: 50, truncated: false, cells }],
                  next_cursor: null, total_rows: 1, columns: 2, release_types: ["album"], states: {}, statuses: ["complete", "incomplete"] },
        });
      });
      await page.goto(`/collections/${id}`);
      await expect(page.getByTestId("collection-title")).toHaveText(name);
      await expect(page.getByTestId("collection-listen-summary")).toContainText("2 recordings to play");
      await expect(page.getByTestId("collection-listen-summary")).toContainText("1 can’t play right now");
      await noSeriousViolations(page, '[data-testid="collection-detail"]');

      // Play through the normal player.
      await page.getByTestId("collection-play").click();
      await expect(page.getByTestId("player-bar")).toContainText(tracks[0].title);

      // Another mode: nothing complete yet, and the page says so.
      await page.getByTestId("collection-listen-mode").click();
      await page.getByRole("option", { name: "Album marathon" }).click();
      await expect(page.getByTestId("collection-listen-summary")).toContainText("No album in this collection is complete yet.");

      // The matrix: states in words, a cell's details, and the list view.
      const grid = page.getByTestId("collection-matrix-grid");
      await expect(grid.getByRole("button", { name: `1. ${tracks[0].title}: Owned and available` })).toBeVisible();
      await grid.getByRole("button", { name: `2. ${tracks[1].title}: Missing` }).click();
      await expect(page.getByTestId("matrix-cell-dialog")).toContainText("No recording in the library satisfies it yet.");
      await page.keyboard.press("Escape");
      await page.getByTestId("matrix-view-list").click();
      await expect(page.getByTestId("collection-matrix-list")).toContainText("Owned and available");
      await noSeriousViolations(page, '[data-testid="collection-matrix"]');
    } finally {
      await removeCollection(page, id);
    }
  });

  test("sharing a collection: read-only for the person it's shared with, private again after", async ({ page, browser, baseURL }) => {
    const headers = { "X-CSRF-Token": await csrf(page) };
    const roles = ((await (await page.request.get("/api/v1/roles")).json()) as { items: { code: string; permissions: string[] }[] }).items;
    const role = roles.find((r) => r.code === "user" && r.permissions.includes("collections.use")) ?? roles.find((r) => r.permissions.includes("collections.use") && !r.permissions.includes("users.manage"));
    test.skip(!role, "Needs a non-admin role with collections.use.");
    const username = unique("viewer");
    const password = "e2e viewer passphrase";
    const displayName = `Ivy ${username.slice(-5)}`;
    const made = await page.request.post("/api/v1/users", { data: { username, password, display_name: displayName, roles: [role!.code] }, headers });
    expect(made.ok(), await made.text()).toBeTruthy();
    const viewer = (await made.json()) as { id: string };
    const name = unique("E2E shared collection");
    const id = await createCollection(page, name);
    const contextB = await browser.newContext({ baseURL, viewport: { width: 1280, height: 800 } });
    const b = await contextB.newPage();
    try {
      await page.goto(`/collections/${id}`);
      await page.getByTestId("collection-share").click();
      const dialog = page.getByTestId("collection-share-dialog");
      await expect(dialog).toContainText("No music is copied");
      await dialog.getByLabel("Add people").fill(username);
      await dialog.getByRole("button", { name: new RegExp(displayName) }).click();
      await noSeriousViolations(page, '[data-testid="collection-share-dialog"]');
      await dialog.getByTestId("collection-share-save").click();
      await expect(dialog).toBeHidden();
      await expect(page.getByTestId("collection-fact-visibility")).toHaveText("Shared");

      // The person it's shared with: notified, can open it, can't change or share it.
      await b.goto("/login");
      await b.getByLabel("Username or email").fill(username);
      await b.getByLabel("Password", { exact: true }).fill(password);
      await b.getByRole("button", { name: "Sign in" }).click();
      // the sign-in page has a heading too: wait for home's greeting, so the session cookie is set
      await expect(b.getByRole("heading", { level: 1, name: /(Good (morning|afternoon|evening)|Up late|Welcome), / })).toBeVisible();
      const notes = (await (await b.request.get("/api/v1/notifications")).json()) as { items: { title: string; data: { collection_id?: string } }[] };
      expect(notes.items.some((n) => n.data.collection_id === id)).toBeTruthy();
      await b.goto(`/collections/${id}`);
      await expect(b.getByTestId("collection-title")).toHaveText(name);
      await expect(b.getByTestId("collection-fact-your-access")).toHaveText("View only");
      await expect(b.getByTestId("collection-share")).toHaveCount(0);
      await expect(b.getByTestId("collection-edit")).toHaveCount(0);
      await expect(b.getByTestId("collection-delete")).toHaveCount(0);

      // Unshare: private again, and gone for the other person.
      await page.getByTestId("collection-share").click();
      await dialog.getByRole("button", { name: new RegExp(`Stop sharing with ${displayName}`) }).click();
      await dialog.getByTestId("collection-share-save").click();
      await expect(page.getByTestId("collection-fact-visibility")).toHaveText("Private");
      await b.reload();
      await expect(b.getByText("Couldn’t load the collection")).toBeVisible();
    } finally {
      await contextB.close();
      await removeCollection(page, id);
      await deleteUserAccount(page.request, viewer.id, headers);
    }
  });
});
