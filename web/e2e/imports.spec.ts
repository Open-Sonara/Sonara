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

    // Upload through the New import dialog.
    await page.goto("/imports");
    await page.getByRole("button", { name: "New import" }).first().click();
    const dialog = page.getByRole("dialog", { name: "New import" });
    await dialog.getByTestId("import-file-input").setInputFiles({ name: "e2e-import.csv", mimeType: "text/csv", buffer: Buffer.from(csv) });
    await dialog.getByRole("textbox", { name: /^Name/ }).fill(name);
    await dialog.getByRole("button", { name: "Import file" }).click();

    await expect(page).toHaveURL(/\/imports\/[0-9a-f-]+$/);
    await expect(page.getByTestId("import-title")).toHaveText(name);
    await expect(page.getByTestId("import-state")).toHaveText("Ready for review", { timeout: 60_000 });
    await expect(page.getByTestId("stat-total")).toHaveText("3");
    await expect(page.getByTestId("stat-matched")).toHaveText("2");
    await expect(page.getByTestId("stat-unmatched")).toHaveText("1");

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
    await expect(page.getByTestId("playlist-entries").getByTestId("track-row")).toHaveCount(3);
    const titles = await page
      .getByTestId("playlist-entries")
      .getByTestId("track-row")
      .evaluateAll((els) => els.map((el) => (el.getAttribute("aria-label") ?? "").split(" by ")[0]));
    expect(titles).toEqual([a.title, b.title, c.title]);

    // Clean up the playlist (imports themselves are kept as history).
    await page.getByRole("button", { name: new RegExp(`^More actions for ${name}`) }).click();
    await page.getByRole("menuitem", { name: "Delete" }).click();
    await page.getByRole("alertdialog").getByRole("button", { name: "Delete playlist" }).click();
    await expect(page).toHaveURL(/\/library\?tab=playlists$/);
  });

  test("explains how to import from Spotify without calling the API", async ({ page }) => {
    await login(page);
    await page.goto("/imports");
    await page.getByRole("button", { name: "New import" }).first().click();
    const dialog = page.getByRole("dialog", { name: "New import" });
    await dialog.getByRole("tab", { name: "Spotify" }).click();
    await expect(dialog.getByText("spotify.com/account/privacy")).toBeVisible();
    await expect(dialog.getByText("Playlist1.json")).toBeVisible();
  });
});
