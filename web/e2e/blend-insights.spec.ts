import { randomUUID } from "node:crypto";
import AxeBuilder from "@axe-core/playwright";
import { expect, test, type APIRequestContext, type Page } from "@playwright/test";
import { deleteUserAccount, login, unique, waitForLibrary } from "./helpers";

/**
 * Phase 42 (Sonara Blend), W3: what a Blend's music says. Two fresh people like some of the same tracks and have played
 * the library a lot, each more of their own favorites; one makes a Blend and invites the other. Musical compatibility then
 * has a score with categories; when the second person turns their switch off they drop out of it. The Blend's history,
 * statistics of plays started from it, the playlist on a day and a reconstruction (which always says it was never the
 * playlist), a challenge played to the end by keyboard and pointer when this library allows one, the running month's
 * Blend Rewind and the taste page with its download. Axe on each page. Works with CI's library of five tracks: a profile
 * is sure enough to be compared after 50 plays or 10 likes, so plays do it. Everything the spec makes is deleted at the
 * end, and the server's cooldown for new playlists is put back as it was; it depends on no other spec.
 */

const TAGS = ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"];
const RECONSTRUCTED = "Reconstructed from listening history, not a past playlist";

interface Track {
  id: string;
  duration_ms: number | null;
}

// a control that isn't there fails in seconds, not at the end of the long test timeout
test.use({ actionTimeout: 15_000 });

async function headersFor(page: Page): Promise<Record<string, string>> {
  return { "X-CSRF-Token": (await page.context().cookies()).find((c) => c.name === "sonara_csrf")?.value ?? "" };
}

async function axe(page: Page, selector: string) {
  await page.waitForTimeout(300);
  const result = await new AxeBuilder({ page }).withTags(TAGS).include(selector).analyze();
  expect(result.violations.filter((v) => v.impact === "serious" || v.impact === "critical").map((v) => `${v.id}: ${v.help}`)).toEqual([]);
}

/** Every switch on: this spec needs history, older listening and compatibility from both. */
async function allSwitches(request: APIRequestContext): Promise<Record<string, boolean>> {
  const options = (await (await request.get("/api/v1/blends/options")).json()) as { switches: { id: string }[] };
  return Object.fromEntries(options.switches.map((s) => [s.id, true]));
}

/** A taste: likes, and `plays[i]` finished plays of `tracks[i]`. A profile is sure enough to be compared after 50 plays or
 * 10 likes; a library of five tracks has too few to like, so the plays do it. They lie three hours ago and earlier, one
 * after the other, so no two plays of a track overlap (each counts) and none overlaps the plays from the Blend later. */
async function seedTaste(page: Page, liked: readonly Track[], tracks: readonly Track[], plays: readonly number[]) {
  const headers = await headersFor(page);
  for (const track of liked) {
    const done = await page.request.put(`/api/v1/me/favorites/track/${track.id}`, { headers });
    expect(done.status(), await done.text()).toBe(204);
  }
  const gap = Math.max(...tracks.map((t) => t.duration_ms ?? 180_000)) + 60_000;
  const order = Array.from({ length: Math.max(...plays) }, (_, round) => tracks.filter((_, i) => round < plays[i])).flat();
  let at = Date.now() - 3 * 3_600_000;
  for (const track of order) {
    at -= gap;
    const played = await page.request.post("/api/v1/playback/events", {
      data: { client_event_id: randomUUID(), track_id: track.id, started_at: new Date(at).toISOString(), played_ms: track.duration_ms ?? 180_000, final: true },
      headers,
    });
    expect(played.ok(), await played.text()).toBeTruthy();
    expect(((await played.json()) as { counted: boolean }).counted, "a seeded play counts").toBe(true);
  }
}

/** Plays started from the Blend's playlist, the way the player reports them: they began after `from` (when the playlist
 * was there) and were listened to until now, which must be long enough for a play to count. */
async function playFromBlend(page: Page, tracks: readonly Track[], id: string, from: number) {
  const headers = await headersFor(page);
  for (const [i, track] of tracks.entries()) {
    const played = await page.request.post("/api/v1/playback/events", {
      data: { client_event_id: randomUUID(), track_id: track.id, started_at: new Date(from + (i + 1) * 1000).toISOString(), played_ms: track.duration_ms ?? 180_000, final: true, context: { type: "blend", id } },
      headers,
    });
    expect(played.ok(), await played.text()).toBeTruthy();
    expect(((await played.json()) as { counted: boolean }).counted, "a play from the Blend counts").toBe(true);
  }
}

test.describe("Sonara Blend: compatibility, history, challenges and taste", () => {
  test("two people compared, the history, a reconstruction, a challenge, a recap and the taste page", async ({ page, browser, baseURL }) => {
    test.setTimeout(900_000); // profiles, a comparison, a playlist, a reconstruction and two account deletions
    await login(page);
    const admin = await headersFor(page);
    const library = await waitForLibrary(page.request, 5);
    test.skip(library < 5, "Needs a library of five tracks or more (CI's has five). Set E2E_LIBRARY_PATH when running the setup project.");
    const tracks = ((await (await page.request.get("/api/v1/tracks?sort=title&limit=5")).json()) as { items: Track[] }).items;
    const roles = ((await (await page.request.get("/api/v1/roles")).json()) as { items: { code: string; permissions: string[] }[] }).items;
    const needs = ["blend.use", "library.stream", "playlists.create"];
    const role = roles.find((r) => r.code === "user" && needs.every((p) => r.permissions.includes(p)));
    test.skip(!role, "Needs the standard user role with Blend, streaming and playlists.");

    const password = "e2e blend insights passphrase";
    const people: { id: string; username: string }[] = [];
    for (const name of ["Ana Insights", "Ben Insights"]) {
      const username = unique("blend-insights");
      const made = await page.request.post("/api/v1/users", { data: { username, password, display_name: name, roles: [role!.code] }, headers: admin });
      expect(made.ok(), await made.text()).toBeTruthy();
      people.push({ id: ((await made.json()) as { id: string }).id, username });
    }
    const before = (await (await page.request.get("/api/v1/settings/blend")).json()) as Record<string, unknown> & { manual_cooldown_minutes: number };
    const contextA = await browser.newContext({ baseURL, viewport: { width: 1280, height: 900 } });
    const contextB = await browser.newContext({ baseURL, viewport: { width: 1280, height: 900 } });
    let blendId: string | null = null;
    const a = await contextA.newPage();
    const b = await contextB.newPage();
    try {
      await login(a, people[0].username, password);
      await login(b, people[1].username, password);
      // both like three tracks, and each one more of their own; each played the library sixty times, most of all what the
      // other played least
      const shared = tracks.slice(0, 3);
      await seedTaste(a, [...shared, tracks[3]], tracks, [16, 14, 12, 10, 8]);
      await seedTaste(b, [...shared, tracks[4]], tracks, [8, 10, 12, 14, 16]);

      // Ana makes the Blend and invites Ben, who joins with every switch on
      const headersA = await headersFor(a);
      const headersB = await headersFor(b);
      const sharing = await allSwitches(a.request);
      const made = await a.request.post("/api/v1/blends", { data: { name: unique("Insights"), type: "group", choices: { sharing, anonymous: false } }, headers: headersA });
      expect(made.ok(), await made.text()).toBeTruthy();
      const id = ((await made.json()) as { id: string }).id;
      blendId = id;
      const invited = await a.request.post(`/api/v1/blends/${id}/invitations`, { data: { user_id: people[1].id }, headers: headersA });
      expect(invited.ok(), await invited.text()).toBeTruthy();
      const consent = (await (await b.request.get(`/api/v1/blends/${id}/consent`)).json()) as { consent: { consent_version: number } };
      const joined = await b.request.post(`/api/v1/blends/${id}/join`, { data: { consent_version: consent.consent.consent_version, choices: { sharing, anonymous: false } }, headers: headersB });
      expect(joined.ok(), await joined.text()).toBeTruthy();

      // a playlist (the one made when Ben joined, or a new one: no wait between them while the spec runs)
      const quick = await page.request.put("/api/v1/settings/blend", { data: { ...before, manual_cooldown_minutes: 0 }, headers: admin });
      expect(quick.ok(), await quick.text()).toBeTruthy();
      const refreshed = await a.request.post(`/api/v1/blends/${id}/refresh`, { headers: headersA });
      expect(refreshed.status(), await refreshed.text()).toBe(202);
      await expect
        .poll(
          async () => {
            const blend = (await (await a.request.get(`/api/v1/blends/${id}`)).json()) as { has_playlist: boolean; job: unknown };
            return blend.has_playlist && blend.job === null;
          },
          { timeout: 180_000, intervals: [1000, 2000, 5000] },
        )
        .toBe(true);
      const playlistAt = Date.now(); // plays started from here on were plays of this playlist
      const inBlend = ((await (await a.request.get(`/api/v1/blends/${id}/tracks`)).json()) as { items: { track: Track | null }[] }).items.flatMap((i) => (i.track ? [i.track] : []));
      expect(inBlend.length, "the playlist has tracks").toBeGreaterThan(0);

      // --- musical compatibility: a score with categories --------------------------------------------------------------
      await expect
        .poll(async () => ((await (await a.request.get(`/api/v1/blends/${id}/compatibility`)).json()) as { score: number | null }).score, { timeout: 240_000, intervals: [2000, 5000] })
        .not.toBeNull();
      await a.goto(`/blends/${id}/compatibility`);
      await expect(a.getByTestId("compatibility-score")).toContainText("of 100");
      await expect(a.getByTestId("compatibility-categories")).toContainText("counts for");
      await expect(a.getByTestId("compatibility-about")).toContainText("It says nothing about the people.");
      await expect(a.getByTestId("compatibility-pair").first()).toContainText("Ben Insights");
      await expect(a.getByTestId("compatibility-analysis")).toBeVisible();
      await axe(a, "[data-testid=blend-shell]");

      // Ben turns compatibility off and drops out of the score; he is told it's his own switch
      const privacy = (await (await b.request.get(`/api/v1/blends/${id}/privacy`)).json()) as { sharing: Record<string, boolean>; anonymous: boolean; consent: { consent_version: number } };
      const off = await b.request.put(`/api/v1/blends/${id}/privacy`, {
        data: { sharing: { ...privacy.sharing, compatibility: false }, anonymous: privacy.anonymous, consent_version: privacy.consent.consent_version },
        headers: headersB,
      });
      expect(off.ok(), await off.text()).toBeTruthy();
      // with one person left nobody is compared: the score and the number of people with one go
      await expect
        .poll(async () => {
          const { score, compared } = (await (await a.request.get(`/api/v1/blends/${id}/compatibility`)).json()) as { score: number | null; compared: number };
          return { score, compared };
        })
        .toEqual({ score: null, compared: 0 });
      await a.reload();
      await expect(a.getByTestId("compatibility-no-score")).toBeVisible();
      await expect(a.getByTestId("compatibility-pair")).toHaveCount(0);
      await b.goto(`/blends/${id}/compatibility`);
      await expect(b.getByTestId("compatibility-you-off")).toContainText("You turned musical compatibility off in this Blend");

      // --- history: how it changed, statistics, the playlist on a day and a reconstruction --------------------------------
      // both play tracks from the playlist; a play counts once it was listened to long enough, so these end now
      await a.waitForTimeout(Math.max(0, playlistAt + 45_000 - Date.now()));
      await playFromBlend(a, inBlend.slice(0, 3), id, playlistAt);
      await playFromBlend(b, inBlend.slice(0, 3), id, playlistAt);

      await a.goto(`/blends/${id}/history`);
      await expect(a.getByTestId("evolution-note")).toContainText("Since");
      await expect(a.getByRole("navigation", { name: "History" }).getByRole("link", { name: "Statistics" })).toBeVisible();
      await axe(a, "[data-testid=blend-shell]");

      await a.goto(`/blends/${id}/history/statistics`);
      await expect(a.getByTestId("statistics-counted")).toBeVisible();
      const listened = a.getByTestId("statistics-totals").locator("div").filter({ hasText: "People who listened" }).getByRole("definition");
      await expect(listened).toHaveText("2");
      await expect(a.getByText("No plays in this period")).toHaveCount(0);
      await axe(a, "[data-testid=blend-shell]");

      await a.goto(`/blends/${id}/history/time-machine`);
      // today in the Blend's time zone, as the page and the server count its days
      const { timezone } = (await (await a.request.get(`/api/v1/blends/${id}`)).json()) as { timezone: string };
      const today = new Intl.DateTimeFormat("en-CA", { timeZone: timezone, year: "numeric", month: "2-digit", day: "2-digit" }).format(new Date());
      const day = a.getByTestId("time-machine-day");
      await day.getByLabel("Day").fill(today);
      await day.getByRole("button", { name: "Show" }).click();
      await expect(a.getByTestId("time-machine-day-note")).toBeVisible();
      const reconstruct = a.getByTestId("time-machine-reconstruct");
      await expect(reconstruct).toContainText(RECONSTRUCTED);
      await reconstruct.getByRole("radio", { name: "When the Blend was made" }).check();
      await a.getByTestId("time-machine-reconstruct-start").click();
      const note = a.getByTestId("time-machine-reconstructed-note");
      await expect(note).toContainText(RECONSTRUCTED, { timeout: 180_000 });
      await expect(a.getByTestId("time-machine-reconstructed").getByText("Reconstructed", { exact: true }).first()).toBeVisible();
      await axe(a, "[data-testid=blend-shell]");

      // --- a challenge, played to the end ----------------------------------------------------------------------------
      await a.goto(`/blends/${id}/challenges`);
      await expect(a.getByText("Answers aren’t timed")).toBeVisible();
      await axe(a, "[data-testid=blend-shell]");
      let started = false;
      for (const kind of ["Which one do you share?", "Guess the song", "Who plays it most?"]) {
        const option = a.getByRole("radio", { name: kind });
        if ((await option.count()) === 0 || (await option.isDisabled())) continue;
        await option.check();
        // each kind is judged by its own answer: a refusal is written under that kind (the alert stays from the last one)
        const start = a.getByTestId("challenge-start");
        await expect(start).toHaveText("Start");
        await expect(start).toBeEnabled();
        await start.click();
        const refusal = a.getByTestId("challenge-kind").filter({ hasText: kind }).getByText("Not possible now:");
        const outcome = await Promise.race([
          a.waitForURL(/\/challenges\/[0-9a-f-]{36}$/, { timeout: 90_000 }).then(() => "made" as const, () => "timeout" as const),
          refusal.waitFor({ timeout: 90_000 }).then(() => "refused" as const, () => "timeout" as const),
        ]);
        expect(outcome, `starting “${kind}” neither made a challenge nor said why not`).not.toBe("timeout");
        if (outcome === "made") {
          started = true;
          break;
        }
      }
      if (!started) {
        test.info().annotations.push({ type: "skipped step", description: "None of the quizzes can be made from this library (they need shared likes, clips or plays)." });
      } else {
        await a.getByTestId("challenge-take-part").click();
        for (let n = 0; n < 12; n++) {
          const done = a.getByTestId("challenge-done");
          if (await done.isVisible()) break;
          const question = a.getByTestId("challenge-question");
          await expect(question).toBeVisible();
          if (n === 0) await axe(a, "[data-testid=blend-shell]");
          // the first by keyboard, the rest with the pointer
          const first = question.getByRole("radio").first();
          if (n === 0) {
            await first.focus();
            await a.keyboard.press("Space");
          } else await first.check();
          await a.getByTestId("challenge-answer").click();
          await expect(a.getByTestId("challenge-result")).toBeFocused();
          await a.getByTestId("challenge-next").click();
          // the answered question stays until the next one (or the result) has loaded
          await expect(a.getByTestId("challenge-answer").or(done)).toBeVisible();
        }
        await expect(a.getByTestId("challenge-done")).toContainText("right");
        await expect(a.getByTestId("challenge-results")).toContainText("Finished");
        await a.getByTestId("challenge-close").click();
        await expect(a.getByRole("heading", { level: 2 }).filter({ hasText: "Closed" }).first()).toBeVisible();
      }

      // --- Blend Rewind of the running month -------------------------------------------------------------------------
      await a.goto(`/blends/${id}/history/rewind`);
      await a.getByTestId("blend-rewind-link").first().click();
      await expect(a.getByTestId("blend-recap-counted")).toContainText("participants", { timeout: 120_000 });
      await axe(a, "[data-testid=blend-shell]");

      // --- My taste and its download -------------------------------------------------------------------------------
      await a.goto("/blends/taste");
      // her Blend reads her profile with private sessions (every switch is on); the full one this page shows is built when
      // she asks for it
      const build = a.getByRole("button", { name: "Build it" });
      await expect(a.getByTestId("taste-basis").or(build)).toBeVisible({ timeout: 60_000 });
      if (await build.isVisible()) await build.click();
      await expect(a.getByTestId("taste-basis")).toBeVisible({ timeout: 120_000 });
      const box = a.getByTestId("taste-download");
      await expect(box).toContainText("Never in it");
      await box.getByRole("checkbox", { name: "Artists" }).check();
      const download = a.waitForEvent("download");
      await a.getByTestId("taste-download-button").click();
      const file = await download;
      expect(file.suggestedFilename()).toMatch(/^sonara-taste-\d{4}-\d{2}-\d{2}\.json$/);
      await axe(a, "main");
    } finally {
      if (blendId) await a.request.delete(`/api/v1/blends/${blendId}`, { headers: await headersFor(a) }).catch(() => undefined);
      await contextA.close();
      await contextB.close();
      await page.request.put("/api/v1/settings/blend", { data: before, headers: admin });
      for (const person of people) await deleteUserAccount(page.request, person.id, admin);
    }
  });
});
