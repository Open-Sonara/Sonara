import { expect, test } from "@playwright/test";
import { login, unique, waitForLibrary } from "./helpers";

interface ApiTrack {
  id: string;
  title: string;
  artists: { name: string }[];
  album: { title: string } | null;
  duration_ms: number;
}

const NONSENSE = { title: "Qwxzv Nonexistent Anthem", artist: "Zzyzx Imaginary Band" };

function csvCell(value: string): string {
  return /[",\n]/.test(value) ? `"${value.replace(/"/g, '""')}"` : value;
}

function mmss(ms: number): string {
  const s = Math.round(ms / 1000);
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;
}

test.describe("playlist imports", () => {
  test("imports a CSV, resolves the unmatched row and creates the playlist in order", async ({ page }) => {
    await login(page);
    const count = await waitForLibrary(page.request, 2);
    test.skip(count < 2, "Needs at least two tracks. Set E2E_LIBRARY_PATH when running the setup project.");

    // Real titles from the library; prefer titles that occur once so they auto-link.
    const response = await page.request.get("/api/v1/tracks?sort=title&limit=200");
    const all = ((await response.json()) as { items: ApiTrack[] }).items;
    const titleCount = new Map<string, number>();
    for (const t of all) titleCount.set(t.title.toLowerCase(), (titleCount.get(t.title.toLowerCase()) ?? 0) + 1);
    const distinct = all.filter((t) => titleCount.get(t.title.toLowerCase()) === 1);
    test.skip(distinct.length < 2, "Needs two tracks with distinct titles.");
    const [a, b] = distinct;
    const c = distinct[2] ?? a; // what the unmatched row gets resolved to

    const rows = [a, b].map((t) => [t.title, t.artists[0]?.name ?? "", t.album?.title ?? "", mmss(t.duration_ms)].map(csvCell).join(","));
    rows.push([NONSENSE.title, NONSENSE.artist, "", ""].map(csvCell).join(","));
    const csv = ["title,artist,album,duration", ...rows].join("\n");
    const name = unique("E2E import");

    // The page says what each kind of import does.
    await page.goto("/imports");
    await expect(page.getByTestId("tab-imports")).toContainText("Later changes to the original aren’t followed");
    await expect(page.getByTestId("tab-subscriptions")).toContainText("adds what’s new on a schedule");

    // Upload through the New import dialog. It asks what to do with missing tracks; matching only is the default.
    await page.getByRole("button", { name: "New import" }).first().click();
    const dialog = page.getByRole("dialog", { name: "New import" });
    await dialog.getByTestId("import-file-input").setInputFiles({ name: "e2e-import.csv", mimeType: "text/csv", buffer: Buffer.from(csv) });
    const missing = dialog.getByRole("radiogroup", { name: "Tracks you don’t have yet" });
    await expect(missing.getByRole("radio", { name: /Only check my library/ })).toBeChecked();
    await expect(missing.getByRole("radio", { name: /Look for the missing tracks/ })).toBeVisible();
    await expect(missing.getByRole("radio", { name: /Download the missing tracks/ })).toBeVisible();
    await dialog.getByRole("textbox", { name: /^Name/ }).fill(name);
    await dialog.getByRole("button", { name: "Import file" }).click();

    await expect(page).toHaveURL(/\/imports\/[0-9a-f-]+$/);
    const importUrl = page.url();
    await expect(page.getByTestId("import-title")).toHaveText(name);
    await expect(page.getByTestId("import-state")).toHaveText("Ready for review", { timeout: 60_000 });
    await expect(page.getByTestId("stat-total")).toHaveText("3");
    await expect(page.getByTestId("stat-matched")).toHaveText("2");
    await expect(page.getByTestId("stat-unmatched")).toHaveText("1");

    // Find the unmatched row on YouTube. Without network no candidates are recorded; either way the
    // nonsense title has no confident match.
    await page.getByTestId("find-on-youtube").click();
    const finder = page.getByRole("dialog", { name: "Find on YouTube" });
    const autoDownload = finder.getByRole("checkbox", { name: "Download confident matches automatically" });
    if (await autoDownload.count()) await autoDownload.uncheck();
    const started = page.waitForResponse((r) => r.url().endsWith("/find") && r.request().method() === "POST");
    await finder.getByRole("button", { name: "Search YouTube" }).click();
    expect((await started).status()).toBe(202);
    await expect(page.getByTestId("find-progress").or(page.getByTestId("find-summary"))).toBeVisible();
    await expect(page.getByTestId("find-summary")).toContainText("of 1 track", { timeout: 90_000 });
    await expect(page.getByTestId("import-state")).toHaveText("Ready for review");
    const nonsenseRow = page.getByRole("listitem", { name: new RegExp(NONSENSE.title) });
    await expect(nonsenseRow.getByTestId("youtube-section")).toHaveAttribute("data-verdict", "none");

    // Resolve the unmatched row by searching the library.
    await page.getByRole("tab", { name: /Not found/ }).click();
    const row = page.getByRole("listitem", { name: new RegExp(NONSENSE.title) });
    await expect(row).toBeVisible();
    await row.getByRole("button", { name: `Find a track for ${NONSENSE.title}` }).click();
    const search = page.getByRole("dialog", { name: "Choose a track" });
    await search.getByRole("searchbox", { name: "Search your library" }).fill(c.title);
    await search
      .getByRole("button", { name: `Select ${c.title} by ${c.artists.map((x) => x.name).join(", ")}` })
      .first()
      .click();
    await expect(search).toBeHidden();
    await expect(row).toHaveAttribute("data-status", "matched");
    await expect(page.getByTestId("stat-matched")).toHaveText("3");
    await expect(page.getByTestId("stat-unmatched")).toHaveText("0");

    // Create the playlist; it keeps the original order.
    await page.getByTestId("create-playlist").click();
    await page.getByRole("dialog", { name: "Create playlist" }).getByRole("button", { name: "Create playlist" }).click();
    await page.getByTestId("open-playlist").click();
    await expect(page).toHaveURL(/\/playlists\/[0-9a-f-]+$/);
    const playlistUrl = page.url();
    await expect(page.getByTestId("playlist-entries").getByTestId("track-row")).toHaveCount(3);
    const titles = await page
      .getByTestId("playlist-entries")
      .getByTestId("track-row")
      .evaluateAll((els) => els.map((el) => (el.getAttribute("aria-label") ?? "").split(" by ")[0]));
    expect(titles).toEqual([a.title, b.title, c.title]);

    // Clean up: delete the import (its playlist is kept), then the playlist.
    await page.goto(importUrl);
    await page.getByRole("button", { name: "Delete import" }).click();
    await page.getByRole("alertdialog").getByRole("button", { name: "Delete import" }).click();
    await expect(page).toHaveURL(/\/imports$/);
    await expect(page.getByTestId("import-row").filter({ hasText: name })).toHaveCount(0);
    await page.goto(playlistUrl);
    await expect(page.getByTestId("playlist-entries").getByTestId("track-row")).toHaveCount(3);
    await page.getByRole("button", { name: new RegExp(`^More actions for ${name}`) }).click();
    await page.getByRole("menuitem", { name: "Delete" }).click();
    await page.getByRole("alertdialog").getByRole("button", { name: "Delete playlist" }).click();
    await expect(page).toHaveURL(/\/library\?tab=playlists$/);
  });

  test("offers Spotify connection or a data export when not connected", async ({ page }) => {
    await login(page);
    await page.goto("/imports");
    await page.getByRole("button", { name: "New import" }).first().click();
    const dialog = page.getByRole("dialog", { name: "New import" });
    await dialog.getByRole("tab", { name: "Spotify" }).click();
    // The e2e stack has no connected Spotify account: no link field, a pointer to Settings → Integrations instead.
    const notConnected = dialog.getByTestId("spotify-not-connected");
    await expect(notConnected).toBeVisible();
    await expect(notConnected.getByRole("link")).toHaveAttribute("href", "/settings/integrations?settings=spotify"); // opens Spotify's settings
    await expect(dialog.getByLabel("Spotify playlist link")).toHaveCount(0);
    await expect(dialog.getByText("spotify.com/account/privacy")).toBeVisible();
    await expect(dialog.getByText("Playlist1.json")).toBeVisible();
  });
});
