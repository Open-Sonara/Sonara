import { expect, test, type Page, type Request } from "@playwright/test";
import { findAlbum, login, waitForLibrary } from "./helpers";

/** Phase 43: Insights can tell where music was started from, and which recommendations were on the screen. */

interface Shown {
  lists: { surface: string; set: string }[];
}

const isShown = (request: Request) => request.method() === "POST" && request.url().endsWith("/api/v1/insights/offers/shown");
const isFinal = (request: Request) => request.method() === "POST" && request.url().endsWith("/api/v1/playback/events") && (request.postDataJSON() as { final: boolean }).final;

async function remember(page: Page, on: boolean) {
  const token = (await page.context().cookies()).find((c) => c.name === "sonara_csrf")?.value ?? "";
  const response = await page.request.put("/api/v1/insights/preferences", { data: { record_outcomes: on }, headers: { "X-CSRF-Token": token } });
  expect(response.ok()).toBeTruthy();
}

test.describe("where music comes from", () => {
  test.beforeEach(async ({ page }) => {
    await login(page);
    test.skip((await waitForLibrary(page.request, 2)) < 2, "Needs at least two tracks.");
    await remember(page, true);
  });

  test("the mixes on the home page are said to have been on the screen", async ({ page }) => {
    const request = page.waitForRequest(isShown, { timeout: 20_000 });
    await page.goto("/");
    await expect(page.getByTestId("mix-card").first()).toBeVisible();
    const said = (await request).postDataJSON() as Shown;
    expect(said.lists.length).toBeGreaterThan(0);
    expect(said.lists.every((list) => list.surface === "mix" && list.set)).toBe(true);
  });

  test("nothing is said while it's turned off", async ({ page }) => {
    await remember(page, false);
    let asked = 0;
    page.on("request", (request) => void (asked += isShown(request) ? 1 : 0));
    await page.goto("/");
    await expect(page.getByTestId("mix-card").first()).toBeVisible();
    await page.waitForTimeout(4_000); // longer than a look and the wait before it's sent
    expect(asked).toBe(0);
    await remember(page, true);
  });

  test("a play from a mix says which one, also from a row's menu", async ({ page }) => {
    await page.goto("/");
    const links = page.getByTestId("mix-card").getByRole("link");
    await expect(links.first()).toBeVisible();
    // One with a song whose file can be played (the one-track fixture album holds a stub), and another one to end it with.
    const album = await findAlbum(page.request, 2);
    let id: string | null = null;
    let playable = -1;
    for (const href of await links.evaluateAll((found) => found.map((a) => a.getAttribute("href") ?? ""))) {
      const one = decodeURIComponent(href.split("/mixes/")[1]);
      const mix = (await (await page.request.get(`/api/v1/mixes/${encodeURIComponent(one)}?tz_offset=0`)).json()) as { tracks: { album: { id: string } | null }[] };
      playable = mix.tracks.findIndex((track) => track.album?.id === album?.id);
      if (playable < 0 || mix.tracks.length < 2) continue;
      id = one;
      await page.locator(`[data-testid="mix-card"] a[href="${href}"]`).first().click();
      break;
    }
    test.skip(!id, "Needs a mix with at least two tracks, one of them with a file that can be played.");
    const rows = page.getByRole("list", { name: "Mix tracks" }).getByTestId("track-row");
    const row = rows.nth(playable);
    const title = ((await row.getAttribute("aria-label")) ?? "").split(" by ")[0];
    await row.getByRole("button", { name: `More actions for ${title}` }).click();
    await page.getByRole("menuitem", { name: "Add to queue" }).click();
    await expect
      .poll(async () => ((await (await page.request.get("/api/v1/playback/queue")).json()) as { sources?: string[] }).sources?.at(-1), { timeout: 15_000 })
      .toBe(`mix:${id}`);

    const report = page.waitForRequest(isFinal, { timeout: 60_000 });
    // Its button, not a double click: the middle of a mix's row is the link to the album.
    const play = (one: typeof row) => one.getByRole("button", { name: /^Play / }).first().click();
    await row.hover();
    await play(row);
    await expect
      .poll(() => page.evaluate(() => [...document.querySelectorAll<HTMLAudioElement>('[data-testid="audio-deck"]')].some((a) => !a.paused && a.currentTime > 0.5)), { timeout: 20_000 })
      .toBe(true);
    const another = rows.nth(playable === 0 ? 1 : 0);
    await another.hover();
    await play(another);
    expect((await report).postDataJSON()).toMatchObject({ source_kind: "mix", source_ref: id });
  });

  test("an artist found through another one's page", async ({ page }) => {
    const artists = (await (await page.request.get("/api/v1/artists?limit=50")).json()) as { items: { id: string }[] };
    let from: string | null = null;
    for (const artist of artists.items) {
      const related = (await (await page.request.get(`/api/v1/artists/${artist.id}/related`)).json()) as { items: unknown[] };
      if (related.items.length > 0) {
        from = artist.id;
        break;
      }
    }
    test.skip(!from, "Needs an artist with related ones.");
    await page.goto(`/artists/${from}`);
    await page.getByTestId("related-artists").getByRole("link").first().click();
    await page.waitForURL(new RegExp(`/artists/[^/]+\\?from=${from}$`));
  });
});
