import { expect, test, type Page } from "@playwright/test";
import { closeSidePanel, findAlbum, login, unique } from "./helpers";

/**
 * Phase 17: the workspace. Everything is created through the API or the UI and removed afterwards; layouts and
 * panel preferences are put back the way they were.
 */

interface Entry {
  key: string;
  title: string;
  folder_id: string | null;
  pinned: boolean;
}

async function csrf(page: Page): Promise<string> {
  return (await page.context().cookies()).find((c) => c.name === "sonara_csrf")?.value ?? "";
}

async function library(page: Page): Promise<Entry[]> {
  return ((await (await page.request.get("/api/v1/me/library?sort=custom")).json()) as { items: Entry[] }).items;
}

async function workspace(page: Page) {
  return (await (await page.request.get("/api/v1/me/workspace")).json()) as {
    layout: Record<string, unknown>;
    active_layout_id: string | null;
    layouts: { id: string; name: string; active: boolean }[];
    panels: Record<string, unknown>;
  };
}

/** Restores the live layout, saved layouts and panels captured before a test (new saved layouts are deleted). */
async function restore(page: Page, before: Awaited<ReturnType<typeof workspace>>) {
  const headers = { "X-CSRF-Token": await csrf(page) };
  const now = await workspace(page);
  for (const l of now.layouts) if (!before.layouts.some((b) => b.id === l.id)) await page.request.delete(`/api/v1/me/workspace/layouts/${l.id}`, { headers });
  if (before.active_layout_id && now.active_layout_id !== before.active_layout_id && now.layouts.some((l) => l.id === before.active_layout_id)) {
    await page.request.post(`/api/v1/me/workspace/layouts/${before.active_layout_id}/activate`, { headers });
  }
  // The live layout is kept apart from saved layouts, so it is always put back on its own.
  await page.request.patch("/api/v1/me/workspace/layout", { data: before.layout, headers });
  for (const panel of ["library", "mobile_nav", "top_nav"]) {
    const value = (before.panels as Record<string, unknown>)[panel];
    if (value) await page.request.put(`/api/v1/me/workspace/panels/${panel}`, { data: value, headers });
  }
}

test.describe("workspace", () => {
  let before: Awaited<ReturnType<typeof workspace>>;
  test.beforeEach(async ({ page }) => {
    await login(page);
    before = await workspace(page);
  });
  test.afterEach(async ({ page }) => {
    await restore(page, before);
  });

  test("Your Library: drag and keyboard reordering, folders, pins and removing a saved album", async ({ page }) => {
    test.setTimeout(90_000);
    const headers = { "X-CSRF-Token": await csrf(page) };
    const a = unique("E2E A");
    const b = unique("E2E B");
    const folderName = unique("E2E folder");
    const pa = (await (await page.request.post("/api/v1/playlists", { data: { name: a }, headers })).json()) as { id: string };
    const pb = (await (await page.request.post("/api/v1/playlists", { data: { name: b }, headers })).json()) as { id: string };
    const folder = (await (await page.request.post("/api/v1/playlist-folders", { data: { name: folderName }, headers })).json()) as { id: string };
    const album = await findAlbum(page.request, 1);
    if (album) await page.request.put(`/api/v1/me/library/items?key=album:${album.id}`, { headers });
    try {
      await page.goto("/");
      const sidebar = page.getByTestId("library-sidebar");
      const item = (name: string) => sidebar.getByTestId("library-item").filter({ hasText: name });
      await expect(item(a)).toBeVisible();
      await expect(item(b)).toBeVisible();
      const order = async () => (await library(page)).map((e) => e.key);

      // Drag B above A.
      await item(b).dragTo(item(a), { targetPosition: { x: 40, y: 3 } });
      await expect.poll(async () => (await order()).indexOf(`playlist:${pb.id}`) < (await order()).indexOf(`playlist:${pa.id}`)).toBe(true);

      // Keyboard: Alt+ArrowUp moves A back above B.
      await item(a).getByRole("link").focus();
      await page.keyboard.press("Alt+ArrowUp");
      await expect.poll(async () => (await order()).indexOf(`playlist:${pa.id}`) < (await order()).indexOf(`playlist:${pb.id}`)).toBe(true);

      // The menu offers the same moves, and "Move to folder…".
      await item(a).hover();
      await item(a).getByRole("button", { name: `Actions for ${a}` }).click();
      await expect(page.getByRole("menuitem", { name: "Move down" })).toBeVisible();
      await page.getByRole("menuitem", { name: "Move to folder…" }).click();
      await page.getByTestId("move-to-folder").getByRole("button", { name: folderName }).click();
      await expect.poll(async () => (await library(page)).find((e) => e.key === `playlist:${pa.id}`)?.folder_id).toBe(folder.id);
      // Inside the closed folder it's hidden; opening the folder shows it.
      await expect(item(a)).toHaveCount(0);
      await item(folderName).getByRole("button", { name: `Open folder ${folderName}` }).click();
      await expect(item(a)).toBeVisible();

      // Pin B: it goes to the top with a pin.
      await item(b).hover();
      await item(b).getByRole("button", { name: `Actions for ${b}` }).click();
      await page.getByRole("menuitem", { name: "Pin to the top" }).click();
      await expect(item(b).getByLabel("Pinned")).toBeVisible();
      await expect.poll(async () => (await library(page))[0]?.key).toBe(`playlist:${pb.id}`);
      await item(b).getByRole("button", { name: `Actions for ${b}` }).click();
      await page.getByRole("menuitem", { name: "Unpin" }).click();
      await expect(item(b).getByLabel("Pinned")).toHaveCount(0);

      // Remove the saved album: it's unsaved, nothing is deleted.
      if (album) {
        const row = item(album.title);
        await row.hover();
        await row.getByRole("button", { name: `Actions for ${album.title}` }).click();
        await page.getByRole("menuitem", { name: "Remove from Your Library" }).click();
        await expect(page.getByRole("alertdialog")).toContainText("unsaved");
        await page.getByRole("button", { name: "Remove" }).click();
        await expect(row).toHaveCount(0);
      }
    } finally {
      await page.request.delete(`/api/v1/me/library/pins?key=playlist:${pb.id}`, { headers });
      await page.request.delete(`/api/v1/playlists/${pa.id}`, { headers });
      await page.request.delete(`/api/v1/playlists/${pb.id}`, { headers });
      await page.request.delete(`/api/v1/playlist-folders/${folder.id}`, { headers });
      if (album) await page.request.delete(`/api/v1/me/library/items?key=album:${album.id}`, { headers });
    }
  });

  test("dividers: from + and from right-clicking the list, then removed from their menu", async ({ page }) => {
    const headers = { "X-CSRF-Token": await csrf(page) };
    const dividers = async () => (await library(page)).filter((e) => e.key.startsWith("divider:")).map((e) => e.key);
    const existing = await dividers();
    try {
      await page.goto("/");
      const sidebar = page.getByTestId("library-sidebar");
      await expect(sidebar.getByTestId("library-items")).toBeVisible();
      const shown = sidebar.getByTestId("library-divider");
      const start = await shown.count();
      await sidebar.getByTestId("library-plus").click();
      await page.getByRole("menuitem", { name: "Add divider" }).click();
      await expect(shown).toHaveCount(start + 1);
      // Right-clicking the list itself (not an entry) offers the same.
      await sidebar.getByTestId("sidebar-playlists").dispatchEvent("contextmenu", { clientX: 40, clientY: 400 });
      await page.getByTestId("library-context-menu").getByRole("menuitem", { name: "Add divider" }).click();
      await expect(shown).toHaveCount(start + 2);
      expect((await dividers()).length).toBe(existing.length + 2);
      // A divider's menu removes it.
      await shown.first().getByRole("button", { name: "Actions for Divider" }).click();
      await page.getByRole("menuitem", { name: "Remove divider" }).click();
      await expect(shown).toHaveCount(start + 1);
    } finally {
      for (const key of await dividers()) if (!existing.includes(key)) await page.request.delete(`/api/v1/me/library/items?key=${key}`, { headers });
    }
  });

  test("a page shortcut, from + → Add library shortcut, is listed and removed again", async ({ page }) => {
    const headers = { "X-CSRF-Token": await csrf(page) };
    try {
      await page.goto("/");
      const sidebar = page.getByTestId("library-sidebar");
      await sidebar.getByRole("button", { name: "Create or add to Your Library" }).click();
      // Phase 20: the compilation importer is here.
      await expect(page.getByRole("menuitem", { name: "Import compilation" })).not.toHaveAttribute("aria-disabled", "true");
      await page.getByRole("menuitem", { name: "Add library shortcut…" }).click();
      const dialog = page.getByTestId("add-shortcut");
      await dialog.getByRole("button", { name: "Add Rewind" }).click();
      await expect(dialog).toContainText("Added");
      await page.keyboard.press("Escape");
      const shortcut = sidebar.getByTestId("library-item").filter({ hasText: "Rewind" });
      await expect(shortcut).toBeVisible();
      await shortcut.getByRole("link").click();
      await expect(page).toHaveURL(/\/rewind$/);
    } finally {
      await page.request.delete("/api/v1/me/library/items?key=page:rewind", { headers });
    }
  });

  test("Liked Songs comes back from + → Add library shortcut after removing it", async ({ page }) => {
    const headers = { "X-CSRF-Token": await csrf(page) };
    try {
      expect((await page.request.delete("/api/v1/me/library/items?key=liked", { headers })).status()).toBe(204);
      await page.goto("/");
      const sidebar = page.getByTestId("library-sidebar");
      const liked = sidebar.getByTestId("library-item").filter({ hasText: "Liked Songs" });
      await expect(liked).toHaveCount(0);
      await sidebar.getByRole("button", { name: "Create or add to Your Library" }).click();
      await page.getByRole("menuitem", { name: "Add library shortcut…" }).click();
      const own = page.getByTestId("add-shortcut").getByTestId("shortcut-own");
      await own.getByRole("button", { name: "Add Liked Songs" }).click();
      await expect(own).toContainText("Added");
      await page.keyboard.press("Escape");
      await expect(liked).toBeVisible();
    } finally {
      await page.request.put("/api/v1/me/library/items?key=liked", { headers });
    }
  });

  test("albums: details when expanded, Edit details… opens the album editor, dragging into the pins, and menus when collapsed", async ({ page }) => {
    test.setTimeout(90_000);
    const headers = { "X-CSRF-Token": await csrf(page) };
    const album = await findAlbum(page.request, 1);
    test.skip(!album, "needs an album");
    const key = `album:${album!.id}`;
    await page.request.put(`/api/v1/me/library/items?key=${key}`, { headers });
    await page.request.patch("/api/v1/me/workspace/layout", { data: { left: { style: "library", mode: "expanded", view: "list", width: 440 } }, headers });
    try {
      await page.goto("/");
      const sidebar = page.getByTestId("library-sidebar");
      const row = sidebar.getByTestId("library-item").filter({ hasText: album!.title }).first();
      // Expanded rows show the album's tracks and length (and its year when it has one).
      await expect(row.getByTestId("library-item-details")).toContainText(/\d+ tracks?/);
      await expect(row.getByTestId("library-item-details")).toContainText(/\d+ (min|s)\b/);

      // "Edit details…" opens the album's editor (not a playlist lookup that fails).
      await row.hover();
      await row.getByRole("button", { name: `Actions for ${album!.title}` }).click();
      await page.getByRole("menuitem", { name: "Edit details…" }).click();
      await expect(page.getByRole("dialog", { name: "Edit album" })).toBeVisible();
      await page.keyboard.press("Escape");

      // Dragging it onto "Drop here to pin" pins it; the menu unpins it again.
      await row.hover();
      await page.mouse.down();
      await page.mouse.move(40, 300, { steps: 5 });
      const zone = sidebar.getByTestId("library-pin-zone");
      await expect(zone).toBeVisible();
      await zone.hover();
      await page.mouse.up();
      await expect.poll(async () => (await library(page)).find((e) => e.key === key)?.pinned).toBe(true);
      await expect(row.getByLabel("Pinned")).toBeVisible();

      // Collapsed to icons: right-click still opens the entry's menu.
      await sidebar.getByTestId("library-collapse").click();
      await expect(sidebar).toHaveAttribute("data-mode", "collapsed");
      await sidebar.locator(`[data-key="${key}"]`).click({ button: "right" });
      await expect(page.getByRole("menuitem", { name: "Unpin" })).toBeVisible();
      await page.getByRole("menuitem", { name: "Unpin" }).click();
      await expect.poll(async () => (await library(page)).find((e) => e.key === key)?.pinned).toBe(false);
    } finally {
      await page.request.delete(`/api/v1/me/library/pins?key=${key}`, { headers });
      await page.request.delete(`/api/v1/me/library/items?key=${key}`, { headers });
    }
  });

  test("an artist followed from its page is listed in Your Library, marked as followed", async ({ page }) => {
    const headers = { "X-CSRF-Token": await csrf(page) };
    const album = await findAlbum(page.request, 1);
    test.skip(!album, "needs an album");
    const detail = (await (await page.request.get(`/api/v1/albums/${album!.id}`)).json()) as { artist: { id: string; name: string } | null };
    test.skip(!detail.artist, "needs an album with an artist");
    const artist = detail.artist!;
    const before = ((await (await page.request.get("/api/v1/me/following")).json()) as { items: { id: string; artist_id: string | null }[] }).items;
    const already = before.find((f) => f.artist_id === artist.id);
    let followId: string | null = null;
    try {
      await page.goto(`/artists/${artist.id}`);
      const follow = page.getByTestId("follow-artist");
      if (!already) {
        await follow.click();
        await expect(follow).toHaveAttribute("aria-pressed", "true");
      }
      const row = page.getByTestId("library-sidebar").locator(`[data-key="artist:${artist.id}"]`);
      await expect(row).toBeVisible();
      await expect(row.getByTestId("library-following")).toBeVisible();
      await expect(row).toContainText("Following");
      followId = already ? null : (((await (await page.request.get("/api/v1/me/following")).json()) as { items: { id: string; artist_id: string | null }[] }).items.find((f) => f.artist_id === artist.id)?.id ?? null);
    } finally {
      if (followId) await page.request.delete(`/api/v1/me/following/${followId}`, { headers });
    }
  });

  test("recently played collections have their own section, which stays open or closed", async ({ page }) => {
    const recent = ((await (await page.request.get("/api/v1/me/library/recent")).json()) as { items: { key: string }[] }).items;
    test.skip(recent.length === 0, "needs something played from a playlist, album, artist or Liked Songs");
    await page.goto("/");
    const section = page.getByTestId("library-sidebar").getByTestId("library-recent");
    await expect(section).toBeVisible();
    const toggle = section.getByRole("button", { name: "Recently played" });
    const wasOpen = (await toggle.getAttribute("aria-expanded")) === "true";
    if (!wasOpen) await toggle.click();
    await expect(section.getByTestId("library-recent-item").first()).toBeVisible();
    await toggle.click();
    await expect(section.getByTestId("library-recent-item")).toHaveCount(0);
    await page.reload();
    await expect(page.getByTestId("library-recent").getByRole("button", { name: "Recently played" })).toHaveAttribute("aria-expanded", "false");
  });

  test("resizing and switching modes is kept across reloads; presets and saved layouts apply right away", async ({ page }) => {
    await page.goto("/");
    const sidebar = page.getByTestId("library-sidebar");
    const handle = page.getByTestId("library-resize");
    // Wait until the saved layout is applied (the account may not use the default width).
    const savedWidth = ((await workspace(page)).layout.left as { width: number }).width;
    await expect.poll(async () => Math.round((await sidebar.boundingBox())?.width ?? 0)).toBe(savedWidth);
    const box = (await handle.boundingBox())!;
    const startWidth = (await sidebar.boundingBox())!.width;
    await page.mouse.move(box.x + box.width / 2, box.y + 200);
    await page.mouse.down();
    await page.mouse.move(box.x + 120, box.y + 200, { steps: 5 });
    await page.mouse.up();
    await expect.poll(async () => ((await workspace(page)).layout.left as { width: number }).width).toBeGreaterThan(startWidth + 60);
    expect((await workspace(page)).layouts.length).toBe(before.layouts.length);
    await page.reload();
    await expect.poll(async () => (await page.getByTestId("library-sidebar").boundingBox())?.width ?? 0).toBeGreaterThan(startWidth + 60);

    await page.getByTestId("library-display").click();
    await page.getByRole("menuitemradio", { name: "Icons only" }).click();
    await expect(page.getByTestId("library-sidebar")).toHaveAttribute("data-mode", "collapsed");
    await page.reload();
    await expect(page.getByTestId("library-sidebar")).toHaveAttribute("data-mode", "collapsed");

    await page.goto("/settings/workspace");
    await page.getByTestId("workspace-presets").getByRole("button", { name: "Apply Library Focus" }).click();
    await expect(page.getByTestId("library-sidebar")).toHaveAttribute("data-mode", "expanded");
    const name = unique("E2E layout");
    await page.getByLabel("Save the current layout as").fill(name);
    await page.getByRole("button", { name: "Save layout" }).click();
    const saved = page.getByTestId("workspace-layout").filter({ hasText: name });
    await expect(saved).toContainText("In use");
    const snapshot = (await workspace(page)).layouts.find((l) => l.name === name) as unknown as { config: { left: { mode: string } } };
    expect(snapshot.config.left.mode).toBe("expanded");
    await page.getByTestId("workspace-presets").getByRole("button", { name: "Apply Compact" }).click();
    await expect(page.getByTestId("library-sidebar")).toHaveAttribute("data-mode", "compact");
    await expect.poll(async () => ((await workspace(page)).layouts.find((l) => l.name === name) as unknown as { config: { left: { mode: string } } }).config.left.mode).toBe("expanded");
    // Deleting the saved layout leaves what is on screen alone.
    await saved.getByRole("button", { name: `Delete ${name}` }).click();
    await page.getByRole("alertdialog").getByRole("button", { name: /Delete/ }).click();
    await expect(saved).toHaveCount(0);
    await expect(page.getByTestId("library-sidebar")).toHaveAttribute("data-mode", "compact");
    expect(((await workspace(page)).layout.left as { mode: string }).mode).toBe("compact");
  });

  test("the simple sidebar style: main pages, a plain list of playlists, collapsing, the preset, and back to Your Library", async ({ page }) => {
    const headers = { "X-CSRF-Token": await csrf(page) };
    const name = unique("E2E simple");
    const created = await page.request.post("/api/v1/playlists", { data: { name }, headers });
    expect(created.ok()).toBeTruthy();
    const playlist = (await created.json()) as { id: string };
    try {
      await page.goto("/settings/workspace");
      await expect(page.getByTestId("workspace-presets")).toContainText("Simple Sidebar");
      const style = page.getByTestId("sidebar-style");
      await expect(style.getByRole("radio", { name: /Your Library/ })).toBeChecked();
      await style.getByRole("radio", { name: /Simple/ }).click();
      const sidebar = page.getByTestId("simple-sidebar");
      await expect(sidebar).toBeVisible();
      await expect(page.getByTestId("library-sidebar")).toHaveCount(0);
      await expect.poll(async () => ((await workspace(page)).layout.left as { style: string }).style).toBe("simple");

      // The main pages, in order, as links with icons; the logo sits at the top.
      await expect(sidebar.getByRole("link", { name: "Sonara home" })).toBeVisible();
      const nav = sidebar.getByRole("navigation", { name: "Main" });
      await expect(nav.getByRole("link")).toHaveText(["Home", "Search", "Discover", "Library", "Genres & moods", "Imports"]);

      // Playlists: Liked Songs first (unless hidden), then names only, no artwork.
      const list = sidebar.getByTestId("simple-playlists");
      const items = (await (await page.request.get("/api/v1/me/library?filter=playlists&sort=alphabetical")).json()) as { items: { kind: string }[] };
      if (items.items.some((e) => e.kind === "liked")) await expect(list.getByTestId("simple-playlist").first()).toHaveText("Liked Songs");
      const row = list.getByTestId("simple-playlist").filter({ hasText: name });
      await expect(row).toHaveCount(1);
      await expect(list.locator("img")).toHaveCount(0);
      await row.getByRole("link", { name }).click();
      await expect(page).toHaveURL(new RegExp(`/playlists/${playlist.id}$`));
      await expect(row.getByRole("link", { name })).toHaveAttribute("aria-current", "page");
      // Right-click opens the same actions as Your Library.
      await row.click({ button: "right" });
      await expect(page.getByRole("menuitem", { name: "Rename…" })).toBeVisible();
      await page.keyboard.press("Escape");

      // Keyboard: the arrow keys move between the links.
      await nav.getByRole("link", { name: "Home" }).focus();
      await page.keyboard.press("ArrowDown");
      await expect(nav.getByRole("link", { name: "Search" })).toBeFocused();
      await page.keyboard.press("End");
      await expect(list.getByRole("link").last()).toBeFocused();
      await nav.getByRole("link", { name: "Genres & moods" }).click();
      await expect(page).toHaveURL(/\/genres$/);
      await expect(nav.getByRole("link", { name: "Genres & moods" })).toHaveAttribute("aria-current", "page");

      // Collapsed: icons only.
      await sidebar.getByTestId("simple-sidebar-collapse").click();
      await expect(sidebar).toHaveAttribute("data-mode", "collapsed");
      await expect(sidebar.getByText("Playlists", { exact: true })).toHaveCount(0);
      await expect(nav.getByRole("link", { name: "Search" })).toHaveAttribute("title", "Search");
      await expect.poll(async () => Math.round((await sidebar.boundingBox())?.width ?? 0)).toBe(72);
      await sidebar.getByTestId("simple-sidebar-collapse").click();
      await expect(sidebar).toHaveAttribute("data-mode", "open");

      // The preset applies the simple style at 240 px with the right panel closed; then back to Your Library.
      await page.goto("/settings/workspace");
      await page.getByTestId("workspace-presets").getByRole("button", { name: "Apply Simple Sidebar" }).click();
      await expect.poll(async () => ((await workspace(page)).layout.left as { style: string; width: number }).width).toBe(240);
      await expect.poll(async () => Math.round((await page.getByTestId("simple-sidebar").boundingBox())?.width ?? 0)).toBe(240);
      await page.getByTestId("sidebar-style").getByRole("radio", { name: /Your Library/ }).click();
      await expect(page.getByTestId("library-sidebar")).toBeVisible();
      await expect(page.getByTestId("simple-sidebar")).toHaveCount(0);
      await expect.poll(async () => ((await workspace(page)).layout.left as { style: string }).style).toBe("library");
    } finally {
      await page.request.delete(`/api/v1/playlists/${playlist.id}`, { headers });
    }
  });

  test("the side panel switches views and the choice is remembered", async ({ page }) => {
    await page.goto("/");
    const panel = page.getByTestId("right-panel");
    // A test before this one may have left the panel open; the Queue button would then close it instead.
    if (((await workspace(page)).layout.right as { open?: boolean } | undefined)?.open) {
      await expect(panel).toBeVisible();
      await panel.getByRole("button", { name: "Close panel" }).click();
      await expect(panel).toBeHidden();
    }
    await page.getByTestId("player-bar").getByRole("button", { name: "Queue" }).click();
    await expect(panel).toBeVisible();
    await panel.getByTestId("panel-view").click();
    await page.getByRole("option", { name: "Listening history" }).click();
    // While the views swap, the old and new panels can both be in the page for a moment.
    await expect(panel.getByTestId("panel-history")).toHaveCount(1);
    await expect(panel.getByTestId("panel-history")).toBeVisible();
    await expect.poll(async () => ((await workspace(page)).layout.right as { view: string; open: boolean }).view).toBe("history");
    await page.reload();
    await expect(page.getByTestId("right-panel").getByTestId("panel-history")).toBeVisible();
    await page.getByTestId("right-panel").getByRole("button", { name: "Close panel" }).click();
    await expect.poll(async () => ((await workspace(page)).layout.right as { open: boolean }).open).toBe(false);
  });

  test("tablets: a side panel left open on a big screen doesn't cover the page", async ({ page }) => {
    const savedOpen = async () => ((await workspace(page)).layout.right as { open?: boolean } | undefined)?.open ?? false;
    const beside = page.getByTestId("right-panel");
    const sheet = page.getByRole("dialog", { name: "Side panel" });
    const queue = page.getByTestId("player-bar").getByRole("button", { name: "Queue" });
    await page.goto("/");
    if (!(await savedOpen())) await queue.click();
    await expect(beside).toBeVisible();
    await expect.poll(savedOpen).toBe(true);
    try {
      // The tablet is turned (or the window gets narrow), and the page is opened again there.
      await page.setViewportSize({ width: 820, height: 1180 });
      await expect(beside).toHaveCount(0);
      await expect(sheet).toHaveCount(0);
      const layout = page.waitForResponse((r) => r.url().endsWith("/api/v1/me/workspace") && r.ok());
      await page.reload();
      await layout;
      await expect(queue).toBeVisible();
      await expect(sheet).toHaveCount(0);
      // Asked for, it's there; closing it leaves the big screen's as it was.
      await queue.click();
      await expect(sheet).toBeVisible();
      await page.keyboard.press("Escape");
      await expect(sheet).toHaveCount(0);
      await page.waitForTimeout(600); // longer than a change waits to be saved
      expect(await savedOpen()).toBe(true);
      await page.setViewportSize({ width: 1280, height: 800 });
      await expect(beside).toBeVisible();
    } finally {
      await closeSidePanel(page);
    }
  });

  test("phones: tabs from the layout, Your Library in its own view, and menus as bottom sheets", async ({ page }) => {
    await page.setViewportSize({ width: 360, height: 780 });
    await page.goto("/");
    const tabs = page.getByTestId("mobile-tab-bar");
    for (const label of ["Home", "Search", "Discover", "Library"]) await expect(tabs.getByRole("link", { name: label })).toBeVisible();
    await tabs.getByRole("link", { name: "Library" }).click();
    await expect(page).toHaveURL(/\/your-library$/);
    const liked = page.getByTestId("library-item").filter({ hasText: "Liked Songs" }).first();
    await liked.getByRole("button", { name: "Actions for Liked Songs" }).click();
    await expect(page.getByTestId("library-sheet")).toBeVisible();
    await expect(page.getByTestId("library-sheet").getByRole("button", { name: "Play" })).toBeVisible();
    await page.keyboard.press("Escape");
    expect(await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth)).toBeLessThanOrEqual(0);

    // Track and collection menus are bottom sheets too.
    const album = await findAlbum(page.request, 1);
    if (album) {
      await page.goto(`/albums/${album.id}`);
      const firstRow = page.getByTestId("track-row").first();
      const title = await firstRow.getAttribute("aria-label");
      await firstRow.getByRole("button", { name: /^More actions for / }).click();
      const sheet = page.getByTestId("track-sheet");
      await expect(sheet).toBeVisible();
      await expect(sheet.getByRole("button", { name: /Play next/ })).toBeVisible();
      expect(title).toBeTruthy();
      await page.keyboard.press("Escape");
      await page.getByRole("button", { name: `More actions for ${album.title}` }).click();
      await expect(page.getByTestId("collection-sheet")).toBeVisible();
      await expect(page.getByTestId("collection-sheet").getByRole("button", { name: /Add to queue/ })).toBeVisible();
      await page.keyboard.press("Escape");
    }
  });
});
