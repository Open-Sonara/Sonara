import AxeBuilder from "@axe-core/playwright";
import { expect, test, type APIRequestContext, type Page } from "@playwright/test";
import { deleteUserAccount, login, unique, waitForLibrary } from "./helpers";

/**
 * Phase 42 (Sonara Blend), W3: what a Blend's music says. Two fresh people like the same tracks and play some of them;
 * one makes a Blend and invites the other. Musical compatibility then has a score with categories; when the second person
 * turns their switch off they drop out of it. The Blend's history, statistics, the playlist on a day and a reconstruction
 * (which always says it was never the playlist), a challenge played to the end by keyboard and pointer, the running
 * month's Blend Rewind and the taste page with its download. Axe on each page. Everything the spec makes is deleted at
 * the end; it depends on no other spec.
 */

const TAGS = ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"];
const RECONSTRUCTED = "Reconstructed from listening history, not a past playlist";

interface Track {
  id: string;
  duration_ms: number | null;
}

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

/** Likes for the profile (10 likes are enough to be compared) and some plays in the last hours. */
async function seedTaste(page: Page, tracks: readonly Track[], context?: { type: "blend"; id: string }) {
  const headers = await headersFor(page);
  for (const track of tracks) {
    const liked = await page.request.put(`/api/v1/me/favorites/track/${track.id}`, { headers });
    expect(liked.status(), await liked.text()).toBe(204);
  }
  await recordPlays(page, tracks, context);
}

/** One finished play of each track, spaced so that none overlap. */
async function recordPlays(page: Page, tracks: readonly Track[], context?: { type: "blend"; id: string }) {
  const headers = await headersFor(page);
  const now = Date.now();
  for (const [i, track] of tracks.entries()) {
    const length = Math.min(track.duration_ms ?? 180_000, 240_000);
    const started = new Date(now - (i + 1) * 6 * 60_000 - length).toISOString();
    const played = await page.request.post("/api/v1/playback/events", {
      data: { client_event_id: unique("e2e-blend-play").slice(0, 64), track_id: track.id, started_at: started, played_ms: length, final: true, context },
      headers,
    });
    expect(played.ok(), await played.text()).toBeTruthy();
  }
}

test.describe("Sonara Blend: compatibility, history, challenges and taste", () => {
  test("two people compared, the history, a reconstruction, a challenge, a recap and the taste page", async ({ page, browser, baseURL }) => {
    test.setTimeout(900_000); // profiles, a comparison, a playlist, a reconstruction and two account deletions
    await login(page);
    const admin = await headersFor(page);
    const library = await waitForLibrary(page.request, 16);
    test.skip(library < 16, "Needs at least 16 tracks in the library.");
    const tracks = ((await (await page.request.get("/api/v1/tracks?sort=title&limit=40")).json()) as { items: Track[] }).items;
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
    const contextA = await browser.newContext({ baseURL, viewport: { width: 1280, height: 900 } });
    const contextB = await browser.newContext({ baseURL, viewport: { width: 1280, height: 900 } });
    let blendId: string | null = null;
    const a = await contextA.newPage();
    const b = await contextB.newPage();
    try {
      await login(a, people[0].username, password);
      await login(b, people[1].username, password);
      const shared = tracks.slice(0, 12);
      await seedTaste(a, [...shared, ...tracks.slice(12, 14)]);
      await seedTaste(b, [...shared, ...tracks.slice(14, 16)]);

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

      // a playlist, and plays started from it (for the statistics)
      const refreshed = await a.request.post(`/api/v1/blends/${id}/refresh`, { headers: headersA });
      expect(refreshed.status(), await refreshed.text()).toBe(202);
      await expect.poll(async () => ((await (await a.request.get(`/api/v1/blends/${id}`)).json()) as { has_playlist: boolean }).has_playlist, { timeout: 180_000, intervals: [1000, 2000, 5000] }).toBe(true);
      const inBlend = ((await (await a.request.get(`/api/v1/blends/${id}/tracks`)).json()) as { items: { track: Track | null }[] }).items.flatMap((i) => (i.track ? [i.track] : []));
      await recordPlays(a, inBlend.slice(0, 3), { type: "blend", id });
      await recordPlays(b, inBlend.slice(3, 6), { type: "blend", id });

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
      await expect.poll(async () => ((await (await a.request.get(`/api/v1/blends/${id}/compatibility`)).json()) as { compared: number }).compared).toBe(1);
      await a.reload();
      await expect(a.getByTestId("compatibility-no-score")).toBeVisible();
      await expect(a.getByTestId("compatibility-pair")).toHaveCount(0);
      await b.goto(`/blends/${id}/compatibility`);
      await expect(b.getByTestId("compatibility-you-off")).toContainText("You turned musical compatibility off in this Blend");

      // --- history: how it changed, statistics, the playlist on a day and a reconstruction --------------------------------
      await a.goto(`/blends/${id}/history`);
      await expect(a.getByTestId("evolution-note")).toContainText("Since");
      await expect(a.getByRole("navigation", { name: "History" }).getByRole("link", { name: "Statistics" })).toBeVisible();
      await axe(a, "[data-testid=blend-shell]");

      await a.goto(`/blends/${id}/history/statistics`);
      await expect(a.getByTestId("statistics-counted")).toBeVisible();
      await expect(a.getByTestId("statistics-totals")).toBeVisible();
      await axe(a, "[data-testid=blend-shell]");

      await a.goto(`/blends/${id}/history/time-machine`);
      const today = await a.evaluate(() => {
        const d = new Date();
        return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
      });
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
        await a.getByTestId("challenge-start").click();
        const outcome = await Promise.race([
          a.waitForURL(/\/challenges\/[0-9a-f-]{36}$/, { timeout: 60_000 }).then(() => "made" as const, () => "timeout" as const),
          a.getByTestId("challenges-start").getByRole("alert").waitFor({ timeout: 60_000 }).then(() => "refused" as const, () => "timeout" as const),
        ]);
        if (outcome === "made") {
          started = true;
          break;
        }
      }
      test.skip(!started, "None of the quizzes can be made from this library (they need shared likes, clips or plays).");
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
        await expect(a.getByTestId("challenge-question").or(done)).toBeVisible();
      }
      await expect(a.getByTestId("challenge-done")).toContainText("right");
      await expect(a.getByTestId("challenge-results")).toContainText("Finished");
      await a.getByTestId("challenge-close").click();
      await expect(a.getByRole("heading", { level: 2 }).filter({ hasText: "Closed" }).first()).toBeVisible();

      // --- Blend Rewind of the running month -------------------------------------------------------------------------
      await a.goto(`/blends/${id}/history/rewind`);
      await a.getByTestId("blend-rewind-link").first().click();
      await expect(a.getByTestId("blend-recap-counted")).toContainText("participants", { timeout: 120_000 });
      await axe(a, "[data-testid=blend-shell]");

      // --- My taste and its download -------------------------------------------------------------------------------
      await a.goto("/blends/taste");
      await expect(a.getByTestId("taste-basis")).toBeVisible({ timeout: 60_000 });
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
      for (const person of people) await deleteUserAccount(page.request, person.id, admin);
    }
  });
});
