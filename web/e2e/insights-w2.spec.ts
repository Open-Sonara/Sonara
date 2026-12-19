import { randomUUID } from "node:crypto";
import { readFileSync } from "node:fs";
import { join } from "node:path";
import AxeBuilder from "@axe-core/playwright";
import { expect, test, type APIResponse, type Browser, type Page, type Route } from "@playwright/test";
import { deleteUserAccount, findAlbum, login, unique, waitForLibrary } from "./helpers";

/**
 * Phase 43 (Sonara Insights), what is played most, one artist, album and track, taste, discovery, recommendations and
 * achievements. Against the real server, as a fresh listener with four plays of their own: the order of a list, the way from
 * a row to the track, its album, the library and back, comparing, playing and making a playlist, starting one's taste over and
 * undoing it, the switches, every page at 360 px and with axe in light and dark, and a Blend with too few people for numbers
 * about the group. Answered here, from what the server said about a made-up listener: what needs years of listening (a
 * track's story, the search for a sound) and a page that fails. Every account, Blend and playlist is deleted at the end;
 * nothing depends on another spec.
 */

const TAGS = ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"];
const PASSWORD = "e2e insights passphrase";

interface Track {
  id: string;
  title: string;
  duration_ms: number;
}
interface Music {
  album: { id: string; title: string; track_count: number };
  /** Two tracks of the album. */
  tracks: Track[];
  artists: { id: string; name: string }[];
}

// a control that isn't there fails in seconds, not at the end of the long test timeout
test.use({ actionTimeout: 15_000 });

async function headersFor(page: Page): Promise<Record<string, string>> {
  return { "X-CSRF-Token": (await page.context().cookies()).find((c) => c.name === "sonara_csrf")?.value ?? "" };
}

async function body<T>(response: APIResponse): Promise<T> {
  expect(response.ok(), `${response.url()}: ${response.status()} ${await response.text()}`).toBeTruthy();
  return (await response.json()) as T;
}

/** Loaded: nothing says that it is loading, and no part failed. */
async function settled(page: Page, testId: string) {
  await expect(page.getByTestId(testId)).toBeVisible({ timeout: 30_000 });
  await expect(page.getByTestId("insights-shell").locator("[aria-busy=true]")).toHaveCount(0, { timeout: 30_000 });
  await expect(page.getByTestId("insights-shell").getByRole("alert")).toHaveCount(0);
}

async function violations(page: Page, selector = "[data-testid=insights-shell]"): Promise<string[]> {
  await page.waitForTimeout(300); // Radix animations
  const result = await new AxeBuilder({ page }).withTags(TAGS).include(selector).analyze();
  return result.violations.filter((v) => v.impact === "serious" || v.impact === "critical").map((v) => `${v.id}: ${v.nodes.slice(0, 3).map((n) => n.target.join(" ")).join(" | ")}`);
}

/** An album with two tracks, and the artists of the library; null when there's no such album. */
async function musicOf(page: Page): Promise<Music | null> {
  await waitForLibrary(page.request);
  const album = await findAlbum(page.request, 2);
  if (!album) return null;
  const tracks = (await body<{ items: Track[] }>(await page.request.get(`/api/v1/tracks?album_id=${album.id}&sort=title&limit=2`))).items;
  const artists = (await body<{ items: Music["artists"] }>(await page.request.get("/api/v1/artists?limit=5"))).items;
  return { album, tracks, artists };
}

/** A new account that played the first track three times and the second once, within the last hours. Deleted afterwards. */
async function asListener(page: Page, browser: Browser, baseURL: string | undefined, run: (p: Page, music: Music) => Promise<void>) {
  await login(page);
  const music = await musicOf(page);
  test.skip(!music, "Needs an album with two tracks. Set E2E_LIBRARY_PATH when running the setup project.");
  const admin = await headersFor(page);
  const username = unique("insights-w2");
  const person = (await body<{ id: string }>(await page.request.post("/api/v1/users", { data: { username, password: PASSWORD, display_name: "Played listener", roles: ["user"] }, headers: admin }))).id;
  const context = await browser.newContext({ baseURL, viewport: { width: 1280, height: 900 } });
  try {
    const p = await context.newPage();
    await login(p, username, PASSWORD);
    const headers = await headersFor(p);
    const now = Date.now();
    const [first, second] = music!.tracks;
    for (const [track, minutes] of [[first, 200], [first, 150], [first, 100], [second, 50]] as const) {
      const sent = await body<{ counted: boolean }>(
        await p.request.post("/api/v1/playback/events", {
          data: { client_event_id: randomUUID(), track_id: track.id, started_at: new Date(now - minutes * 60_000).toISOString(), played_ms: track.duration_ms, final: true },
          headers,
        }),
      );
      expect(sent.counted, "a whole play counts").toBe(true);
    }
    await run(p, music!);
  } finally {
    await context.close();
    const deleted = await deleteUserAccount(page.request, person, admin);
    expect(deleted.ok(), await deleted.text()).toBeTruthy();
  }
}

test.describe("Insights: what is played, taste and discovery", () => {
  test("a list says what was played most, and leads to the track, its album, the library and back", async ({ page, browser, baseURL }) => {
    test.setTimeout(300_000); // deleting the account may wait for a backup
    await asListener(page, browser, baseURL, async (p, { album, tracks: [first, second] }) => {
      await p.goto("/insights/tracks?period=last_7");
      await settled(p, "insights-tracks");
      await expect(p.getByTestId("ranking-lead")).toContainText("3 plays");
      const rows = p.getByTestId("ranking-row");
      await expect(rows).toHaveCount(2);
      await expect(p.getByTestId("ranking-place")).toHaveText("All 2");
      await expect(rows.nth(0).getByRole("link", { name: first.title, exact: true })).toBeVisible();
      await expect(rows.nth(1).getByRole("link", { name: second.title, exact: true })).toBeVisible();
      // Four plays are too few to say a part of them
      await expect(p.getByRole("columnheader", { name: "Of all you played" })).toHaveCount(0);

      // The order is in the address, and a reload keeps it
      await p.getByRole("combobox", { name: "Order by" }).click();
      await p.getByRole("option", { name: "Active days" }).click();
      await expect(p).toHaveURL(/[?&]order=active_days/);
      await expect(p.getByRole("columnheader", { name: "Active days" })).toHaveAttribute("aria-sort", "descending");
      await p.reload();
      await settled(p, "insights-tracks");
      await expect(p.getByRole("combobox", { name: "Order by" })).toContainText("Active days");

      // A name opens the page about the track, with the same days
      await rows.filter({ hasText: first.title }).first().getByRole("link", { name: first.title, exact: true }).click();
      await expect(p).toHaveURL(new RegExp(`/insights/tracks/${first.id}\\?.*period=last_7`));
      await settled(p, "insights-track");
      await expect(p.getByTestId("track-lead")).toContainText("3 times");
      await expect(p.getByTestId("event-first_listen")).toBeVisible();

      // From there to the album: two of its tracks were played
      await p.getByTestId("insights-track").getByRole("link", { name: album.title, exact: true }).first().click();
      await expect(p).toHaveURL(new RegExp(`/insights/albums/${album.id}`));
      await settled(p, "insights-album");
      await expect(p.getByTestId("album-numbers")).toContainText(`2 of ${album.track_count} tracks`);
      await expect(p.getByTestId("album-tracks").getByTestId("album-track").filter({ hasText: first.title }).first()).toContainText("3");

      // To the library, and back with "Your listening"
      await p.getByTestId("insights-album").getByRole("link", { name: "Open in the library" }).click();
      await expect(p).toHaveURL(new RegExp(`/albums/${album.id}$`));
      await p.getByTestId("album-your-listening").click();
      await expect(p).toHaveURL(new RegExp(`/insights/albums/${album.id}$`));
      await settled(p, "insights-album");
      await p.goto(`/tracks/${first.id}`);
      await p.getByTestId("track-your-listening").click();
      await expect(p).toHaveURL(new RegExp(`/insights/tracks/${first.id}$`));
      await settled(p, "insights-track");
    });
  });

  test("artists: what is behind one, comparing two, a playlist, and a song played from here says so", async ({ page, browser, baseURL }) => {
    test.setTimeout(300_000);
    await asListener(page, browser, baseURL, async (p, { tracks: [first], artists }) => {
      await p.goto("/insights/artists?period=last_7");
      await settled(p, "insights-artists");
      const row = p.getByTestId("ranking-row").first();
      const name = ((await row.getByRole("rowheader").getByRole("link").first().textContent()) ?? "").trim();
      const more = row.getByRole("button", { name: `More for ${name}`, exact: true });

      // What the number is made of, beside the page; the focus comes back
      await more.click();
      await p.getByRole("menuitem", { name: "What you played of it" }).click();
      const behind = p.getByRole("dialog");
      await expect(behind).toContainText(first.title);
      await p.keyboard.press("Escape");
      await expect(behind).toHaveCount(0);
      await expect(more).toBeFocused();

      // A playlist of it (deleted with the account)
      await more.click();
      await p.getByRole("menuitem", { name: "Make a playlist of it" }).click();
      const dialog = p.getByTestId("playlist-dialog");
      await dialog.getByLabel("Name").fill("Played in Insights");
      await dialog.getByTestId("playlist-make").click();
      await expect(p.getByTestId("playlist-made")).toBeVisible();
      const { playlists } = await body<{ playlists: { name: string; entry_count: number }[] }>(await p.request.get("/api/v1/playlists"));
      expect(playlists.find((x) => x.name === "Played in Insights")?.entry_count).toBeGreaterThan(0);
      await p.keyboard.press("Escape");

      // One of two was played: that is what it says, and the two are in the address
      await row.getByRole("rowheader").getByRole("link").first().click();
      await settled(p, "insights-artist");
      const artist = /\/insights\/artists\/([^/?]+)/.exec(p.url())![1];
      await expect(p.getByTestId("artist-lead")).toContainText("4");
      await expect(p.getByTestId("artist-library")).toBeVisible();
      const other = artists.find((a) => a.id !== artist);
      if (other) {
        await p.goto(`/insights/artists/compare?period=last_7&ids=${artist}&ids=${other.id}`);
        await settled(p, "insights-artists-compare");
        await expect(p.getByTestId("artists-table").getByRole("columnheader")).toHaveCount(3);
        await expect(p.getByTestId("compare-plays").getByRole("cell").first()).toHaveText(/^4( plays)?$/);
      }
      await p.goto(`/insights/artists/compare?ids=${artist}`);
      await expect(p.getByText("Choose another artist")).toBeVisible();

      // Played from a row: the report of the play says where it came from
      await p.goto("/insights/tracks?period=last_7");
      await settled(p, "insights-tracks");
      const report = p.waitForRequest((r) => r.method() === "POST" && r.url().endsWith("/api/v1/playback/events") && (r.postDataJSON() as { final: boolean }).final, { timeout: 60_000 });
      await p.getByTestId("ranking-row").first().getByRole("button", { name: `Play ${first.title}`, exact: true }).click();
      await expect
        .poll(() => p.evaluate(() => [...document.querySelectorAll<HTMLAudioElement>('[data-testid="audio-deck"]')].some((a) => !a.paused && a.currentTime > 0.5)), { timeout: 20_000 })
        .toBe(true);
      await p.getByTestId("player-bar").getByRole("button", { name: "Next", exact: true }).click();
      expect((await report).postDataJSON()).toMatchObject({ track_id: first.id, source_kind: "insights" });
    });
  });

  test("a listener's taste starts over and back, and recommendations and achievements are theirs to switch", async ({ page, browser, baseURL }) => {
    test.setTimeout(300_000);
    await asListener(page, browser, baseURL, async (p) => {
      // Four plays say nothing about a taste, and the page says so
      await p.goto("/insights/taste");
      await settled(p, "insights-taste-profile");
      await expect(p.getByTestId("taste-traits")).toHaveCount(0);
      const over = p.getByTestId("taste-start-over");
      await over.getByRole("button", { name: "Start over" }).click();
      const dialog = p.getByRole("dialog", { name: "Start over" });
      await dialog.getByRole("button", { name: "Start over" }).click();
      await expect(dialog).toHaveCount(0);
      await expect(over).toContainText("This page only looks at plays from");
      await p.reload();
      await settled(p, "insights-taste-profile");
      await over.getByRole("button", { name: "Look at all plays again" }).click();
      await expect(over.getByRole("button", { name: "Start over" })).toBeVisible();
      await expect(over.getByRole("button", { name: "Look at all plays again" })).toHaveCount(0);

      // Off until somebody turns it on
      const learns = async () => (await body<{ learn_from_outcomes: boolean }>(await p.request.get("/api/v1/insights/preferences"))).learn_from_outcomes;
      await p.goto("/insights/discovery/recommendations");
      await settled(p, "insights-discovery-recommendations");
      const learning = p.getByTestId("recommendations-learning").getByRole("switch");
      await expect(learning).not.toBeChecked();
      expect(await learns()).toBe(false);
      if (await learning.isEnabled()) {
        await learning.click();
        await expect(learning).toBeChecked();
        await expect.poll(learns).toBe(true);
      }

      // Achievements, from a notification's address: turned off nobody is told of any, and on again they are back
      await p.goto("/insights/achievements");
      await settled(p, "insights-achievements");
      await expect(p.getByTestId("achievements-families")).toBeVisible();
      await p.getByRole("button", { name: "Turn them off" }).click();
      await expect(p.getByText("Achievements are turned off")).toBeVisible();
      await p.reload();
      await p.getByRole("button", { name: "Turn them on" }).click();
      await expect(p.getByTestId("achievements-families")).toBeVisible();
    });
  });

  test("every page opens, fits a phone and passes axe in light and dark", async ({ page, browser, baseURL }) => {
    test.setTimeout(600_000);
    await asListener(page, browser, baseURL, async (p, { album, tracks: [first], artists }) => {
      const ids = artists.slice(0, 2).map((a) => `ids=${a.id}`).join("&"); // prettier-ignore
      const pages: [path: string, testId: string][] = [
        ["/insights/tracks?period=last_30", "insights-tracks"],
        ["/insights/artists?period=last_30&order=listened_ms", "insights-artists"],
        ["/insights/albums?period=last_30", "insights-albums"],
        ["/insights/genres?period=last_30", "insights-genres"],
        [`/insights/tracks/${first.id}`, "insights-track"],
        [`/insights/albums/${album.id}`, "insights-album"],
        ...(artists.length > 0 ? ([[`/insights/artists/${artists[0].id}`, "insights-artist"]] as [string, string][]) : []),
        [`/insights/artists/compare?${ids}`, "insights-artists-compare"],
        ["/insights/albums/unfinished", "insights-unfinished-albums"],
        ["/insights/tracks/favorites", "insights-unplayed-favorites"],
        ["/insights/taste", "insights-taste-profile"],
        ["/insights/taste/changes", "insights-taste-changes"],
        ["/insights/taste/diversity", "insights-taste-diversity"],
        ["/insights/taste/sound", "insights-taste-sound"],
        ["/insights/taste/versions", "insights-taste-versions"],
        ["/insights/discovery", "insights-discovery-new"],
        ["/insights/discovery/recommendations", "insights-discovery-recommendations"],
        ["/insights/achievements", "insights-achievements"],
      ];
      const found: string[] = [];
      for (const theme of ["light", "dark"] as const) {
        await p.emulateMedia({ colorScheme: theme, reducedMotion: "reduce" });
        for (const [path, testId] of pages) {
          await p.setViewportSize({ width: 1280, height: 900 });
          await p.goto(path);
          await settled(p, testId);
          found.push(...(await violations(p)).map((v) => `${path} (${theme}): ${v}`));
          await p.setViewportSize({ width: 360, height: 740 });
          await p.waitForTimeout(200);
          const [content, window] = await p.evaluate(() => [document.documentElement.scrollWidth, document.documentElement.clientWidth]);
          if (content > window) found.push(`${path}: scrolls sideways at 360 px (${content})`);
        }
      }
      expect(found, found.join("\n")).toEqual([]);
    });
  });

  test("a Blend with fewer than three people says why there are no numbers about the group", async ({ page }) => {
    await login(page);
    const headers = await headersFor(page);
    const { switches } = await body<{ switches: { id: string }[] }>(await page.request.get("/api/v1/blends/options"));
    const sharing = Object.fromEntries(switches.map((s) => [s.id, true]));
    const { id } = await body<{ id: string }>(await page.request.post("/api/v1/blends", { data: { name: unique("Insights"), type: "group", choices: { sharing, anonymous: false } }, headers }));
    try {
      await page.goto(`/blends/${id}/history/statistics`);
      await expect(page.getByTestId("statistics-counted")).toBeVisible({ timeout: 30_000 });
      await expect(page.getByTestId("statistics-group")).toContainText("Each number needs 3 people");
      await expect(page.getByTestId("group-too-few")).toContainText("Fewer than 3 people");
      expect(await violations(page, "[data-testid=statistics-group]")).toEqual([]);
    } finally {
      const deleted = await page.request.delete(`/api/v1/blends/${id}`, { headers });
      expect(deleted.ok(), await deleted.text()).toBeTruthy();
    }
  });
});

// --- answered here ------------------------------------------------------------------------------------------------------------

/** What the server said about a made-up listener with twelve years of plays (the website's own tests draw the same). */
// eslint-disable-next-line @typescript-eslint/no-explicit-any -- an answer is changed here in ways its type doesn't allow
const answer = (key: string): any => (JSON.parse(readFileSync(join(test.info().project.testDir, "../src/lib/insights/w2/answers.json"), "utf8")) as Record<string, unknown>)[key];
const json = (route: Route, data: unknown, status = 200) => route.fulfill({ status, contentType: "application/json", body: JSON.stringify(data) });

test.describe("Insights: years of listening (answered here)", () => {
  test.beforeEach(async ({ page }) => {
    await login(page);
    // Whoever signed in may not have played anything yet, and then these pages only say that.
    await page.route("**/api/v1/insights/status", async (route) => {
      const response = await route.fetch();
      const status = (await response.json()) as { history: object };
      await route.fulfill({ response, json: { ...status, history: { ...status.history, first_day: "2014-12-24" } } });
    });
  });
  test.afterEach(async ({ page }) => page.unrouteAll({ behavior: "ignoreErrors" }));

  test("a track's page is tried again after it failed, and its whole story opens where one was reading", async ({ page }) => {
    const track = answer("track");
    const id: string = track.track.track_id;
    const asked: string[] = [];
    let down = true;
    await page.route(new RegExp(`/api/v1/insights/tracks/${id}(\\?|$)`), (route) => {
      asked.push(new URL(route.request().url()).search);
      return down ? json(route, { error: { code: "internal_error", message: "Something went wrong.", details: null, request_id: "e2e" } }, 500) : json(route, track);
    });
    await page.goto(`/insights/tracks/${id}?period=year:2015`);
    const alert = page.getByTestId("insights-shell").getByRole("alert");
    await expect(alert).toContainText("Couldn’t load this track", { timeout: 30_000 });
    down = false;
    await alert.getByRole("button", { name: /try again/i }).click();
    await settled(page, "insights-track");
    expect(new URLSearchParams(asked[0]).get("period")).toBe("year:2015");

    const story = page.getByTestId("track-story").getByRole("listitem");
    await expect(story).toHaveCount(12);
    await page.getByTestId("track-story").getByRole("button", { name: `Show all ${track.timeline.length}` }).click();
    await expect(story).toHaveCount(track.timeline.length);
    await expect(story.nth(12)).toBeFocused();
    await expect(page.getByTestId("track-versions").getByText("This track")).toHaveCount(1);
    expect(await violations(page)).toEqual([]);
  });

  test("songs with a sound are asked for in the address, and a mistake is said before anything is asked", async ({ page }) => {
    const sound = answer("sound");
    const asked: URLSearchParams[] = [];
    await page.route(/\/api\/v1\/insights\/taste\/audio(\?|$)/, (route) => {
      const params = new URL(route.request().url()).searchParams;
      asked.push(params);
      return json(route, params.has("bpm_min") ? sound : { ...sound, combination: null });
    });
    await page.goto("/insights/taste/sound?period=last_30");
    await settled(page, "insights-taste-sound");
    await expect(page.getByTestId("sound-found")).toHaveCount(0);
    const form = page.getByTestId("sound-combination");
    const from = form.getByLabel("From BPM");
    await from.fill("200");
    await form.getByLabel("To BPM").fill("100");
    const before = asked.length;
    await form.getByRole("button", { name: "Find songs" }).click();
    await expect(form.locator("[aria-invalid=true]").first()).toBeVisible();
    expect(asked.length).toBe(before);

    await from.fill("100");
    await form.getByLabel("To BPM").fill("");
    await form.getByRole("combobox", { name: "Energy" }).click();
    await page.getByRole("option", { name: "Medium" }).click();
    await form.getByRole("button", { name: "Find songs" }).click();
    await expect(page).toHaveURL(/bpm_min=100/);
    await expect(page).toHaveURL(/energy_level=medium/);
    const found = page.getByTestId("sound-found");
    await expect(found.getByRole("status")).toContainText(`${sound.combination.tracks} songs`);
    expect(asked.at(-1)!.get("energy_level")).toBe("medium");
    await page.reload();
    await expect(found).toBeVisible({ timeout: 30_000 });
    await expect(from).toHaveValue("100");

    await form.getByRole("button", { name: "Clear" }).click();
    await expect(found).toHaveCount(0);
    await expect(from).toBeFocused();
    await expect(page).toHaveURL(/\/insights\/taste\/sound\?period=last_30$/);
  });

  test("achievements show their day and what was played on it, and nothing about how far the next one is", async ({ page }) => {
    const reached = answer("achievements");
    reached.items[0].seen = false;
    const seen: string[][] = [];
    await page.route(/\/api\/v1\/insights\/achievements\/seen$/, (route) => {
      const { ids } = route.request().postDataJSON() as { ids: string[] };
      seen.push(ids);
      return json(route, { marked: ids.length, unseen: 0 });
    });
    await page.route(/\/api\/v1\/insights\/achievements(\?|$)/, (route) => json(route, reached));
    await page.goto("/insights/achievements");
    await settled(page, "insights-achievements");
    const rows = page.getByTestId("achievement");
    await expect(rows).toHaveCount(reached.items.length);
    for (const [i, item] of (reached.items as { reached_on: string }[]).entries()) await expect(rows.nth(i).locator("time")).toHaveAttribute("datetime", item.reached_on);
    // The one that is new is marked while the page is open, and told to be seen
    await expect.poll(() => seen.flat()).toEqual([reached.items[0].id]);
    await expect(rows.nth(0).getByText("New", { exact: true })).toBeVisible();
    await expect(rows.getByText("New", { exact: true })).toHaveCount(1);
    await expect(page.getByTestId("insights-achievements").getByRole("progressbar")).toHaveCount(0);
    expect(await violations(page)).toEqual([]);
  });
});
