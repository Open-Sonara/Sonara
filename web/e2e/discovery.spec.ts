import { expect, test, type Page } from "@playwright/test";
import { login, waitForLibrary } from "./helpers";

async function api<T>(page: Page, path: string): Promise<T> {
  const response = await page.request.get(`/api/v1${path}`);
  expect(response.ok(), `GET ${path}`).toBeTruthy();
  return (await response.json()) as T;
}

async function csrf(page: Page): Promise<string> {
  return (await page.context().cookies()).find((c) => c.name === "sonara_csrf")?.value ?? "";
}

async function openFirstMix(page: Page): Promise<string> {
  await page.goto("/");
  await expect(page.getByTestId("home-recommendations")).toBeVisible();
  const card = page.getByTestId("mix-card").first();
  await expect(card).toBeVisible();
  const title = (await card.getByRole("link").textContent())?.trim() ?? "";
  await card.getByRole("link").click();
  await expect(page.getByTestId("mix-title")).toHaveText(title);
  return title;
}

test.describe("recommendations, radio and phrase search", () => {
  test.beforeEach(async ({ page }) => {
    await login(page);
    const count = await waitForLibrary(page.request, 2);
    test.skip(count < 2, "Needs at least two tracks. Set E2E_LIBRARY_PATH when running the setup project.");
  });

  test("home shows today's mixes; a mix opens and saves as a playlist", async ({ page }) => {
    const home = await api<{ cold_start: boolean }>(page, `/recommendations/home?tz_offset=${-new Date().getTimezoneOffset()}`);
    await page.goto("/");
    await expect(page.getByTestId("home-recommendations")).toBeVisible();
    if (home.cold_start) await expect(page.getByTestId("cold-start")).toContainText("Start here");
    await expect(page.getByTestId("home-section").first()).toBeVisible();

    await openFirstMix(page);
    await expect(page.getByRole("list", { name: "Mix tracks" }).getByTestId("track-row").first()).toBeVisible();
    await page.getByRole("button", { name: "Save as playlist" }).click();
    await page.waitForURL(/\/playlists\/[^/]+$/);
    const id = page.url().split("/playlists/")[1];
    await expect(page.getByTestId("playlist-entries").getByTestId("track-row").first()).toBeVisible();
    await page.request.delete(`/api/v1/playlists/${id}`, { headers: { "X-CSRF-Token": await csrf(page) } });
  });

  test("starting radio from a track fills the queue", async ({ page }) => {
    const albums = await api<{ items: { id: string; track_count: number }[] }>(page, "/albums?sort=title&limit=50");
    const album = [...albums.items].sort((a, b) => b.track_count - a.track_count)[0];
    await page.goto(`/albums/${album.id}`);
    const row = page.getByTestId("track-row").first();
    const title = ((await row.getAttribute("aria-label")) ?? "").split(" by ")[0];
    await row.getByRole("button", { name: `More actions for ${title}` }).click();
    await page.getByRole("menuitem", { name: "Start radio" }).click();
    await expect(page.getByText(`Radio: ${title}`).first()).toBeVisible();
    await expect(page.getByTestId("player-bar").getByTestId("now-playing")).toContainText(title);
    // The queue (synced to the server) holds the seed and similar tracks.
    await expect.poll(async () => (await api<{ tracks: unknown[] }>(page, "/playback/queue")).tracks.length, { timeout: 15_000 }).toBeGreaterThan(1);
  });

  test("a phrase becomes a removable chip, and recent searches appear and clear", async ({ page }) => {
    await page.request.delete("/api/v1/search/recent", { headers: { "X-CSRF-Token": await csrf(page) } });
    const artist = (await api<{ items: { artists: { name: string }[] }[] }>(page, "/tracks?sort=title&limit=1")).items[0].artists[0].name;
    const word = artist.split(/\s+/)[0].toLowerCase();

    await page.goto("/search");
    const box = page.getByRole("combobox", { name: "Search your library" });
    await box.fill(`${word} recently added`);
    const chip = page.getByTestId("search-chip");
    await expect(chip).toHaveCount(1);
    await expect(chip).toContainText("added in the last 30 days");
    await expect(page.getByTestId("search-matched")).toContainText("match");
    await expect(page.getByRole("link", { name: "Save as smart playlist" })).toBeVisible();

    await chip.getByRole("button", { name: /^Remove/ }).click();
    await expect(box).toHaveValue(word);
    await expect(page.getByTestId("search-chip")).toHaveCount(0);
    await expect(page.getByRole("region", { name: "Tracks" })).toBeVisible();

    // Enter records the search; it's listed when the box is empty.
    await box.press("Enter");
    await expect.poll(async () => (await api<{ items: string[] }>(page, "/search/recent")).items).toContain(word);
    await box.fill("");
    const recent = page.getByTestId("recent-searches");
    await expect(recent).toContainText(word);
    await recent.getByRole("button", { name: "Clear" }).click();
    await expect(recent).toBeHidden();
    expect((await api<{ items: string[] }>(page, "/search/recent")).items).toHaveLength(0);
  });

  test("hides a track from a mix, then unhides it in settings", async ({ page }) => {
    let hiddenId: string | null = null;
    try {
      await openFirstMix(page);
      const row = page.getByRole("list", { name: "Mix tracks" }).getByTestId("track-row").first();
      const title = ((await row.getAttribute("aria-label")) ?? "").split(" by ")[0];
      const tracks = await api<{ items: { id: string; title: string }[] }>(page, "/tracks?sort=title&limit=200");
      hiddenId = tracks.items.find((t) => t.title === title)?.id ?? null;
      await row.getByRole("button", { name: `More actions for ${title}` }).click();
      await page.getByRole("menuitem", { name: "Don’t recommend" }).hover();
      await page.getByRole("menuitem", { name: "This track" }).click();
      await expect(page.getByText(/won’t be recommended any more/).first()).toBeVisible();

      await page.goto("/settings/recommendations");
      const item = page.getByTestId("hidden-item").filter({ hasText: title });
      await expect(item).toBeVisible();
      await item.getByRole("button", { name: `Unhide ${title}` }).click();
      await expect(item).toHaveCount(0);
      hiddenId = null;
    } finally {
      if (hiddenId) await page.request.delete(`/api/v1/recommendations/hidden/track/${hiddenId}`, { headers: { "X-CSRF-Token": await csrf(page) } });
    }
  });
});
