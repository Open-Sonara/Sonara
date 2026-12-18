import { expect, test, type Page, type Route } from "@playwright/test";
import { CARD_TYPES } from "../src/lib/rewind/card-types";
import { login } from "./helpers";

/**
 * Phase 13: Sonara Rewind. The story uses the stack's real listening history; finalized reports, quizzes and
 * challenges are answered by the test where the stack can't produce them (a small test library), so no quiz
 * or challenge is left behind.
 */

async function get<T>(page: Page, p: string): Promise<T> {
  const response = await page.request.get(`/api/v1${p}`);
  expect(response.ok(), `GET ${p}`).toBeTruthy();
  return (await response.json()) as T;
}

const json = (route: Route, body: unknown, status = 200) => route.fulfill({ status, contentType: "application/json", body: JSON.stringify(body) });

test.describe("rewind", () => {
  test.beforeEach(async ({ page }) => {
    await login(page);
  });

  test("old Wrapped links land on Rewind", async ({ page }) => {
    await page.goto("/wrapped");
    await expect(page).toHaveURL(/\/rewind$/);
    await page.goto("/wrapped/2026");
    await expect(page).toHaveURL(/\/rewind\/2026$/);
    await page.goto("/wrapped/2026/3");
    await expect(page).toHaveURL(/\/rewind\/2026-03$/);
    await page.goto("/wrapped/2026/11");
    await expect(page).toHaveURL(/\/rewind\/2026-11$/);
  });

  test("the home page lists real periods, and the story shows only the cards the server sent", async ({ page }) => {
    const periods = await get<{ years: { year: number; months: { month: number }[] }[] }>(page, "/rewind/periods");
    await page.goto("/");
    await page.getByTestId("user-menu-trigger").click();
    await page.getByRole("menuitem", { name: "Rewind" }).click();
    await expect(page).toHaveURL(/\/rewind$/);
    await expect(page.getByTestId("rewind-periods")).toBeVisible();
    await expect(page.getByTestId("rewind-archive")).toBeVisible();
    await expect(page.getByTestId("rewind-achievements")).toContainText("First quiz finished");
    test.skip(periods.years.length === 0, "Needs some listening history on the stack.");

    const year = periods.years[0].year;
    const report = await get<{ available: boolean; cards: { type: string }[]; personality: unknown; finalized: boolean; stored: boolean }>(page, `/rewind/${year}`);
    await page.getByTestId("rewind-periods").getByRole("link", { name: String(year), exact: true }).click();
    await expect(page).toHaveURL(new RegExp(`/rewind/${year}$`));
    await expect(page.getByRole("heading", { level: 1, name: String(year) })).toBeVisible();
    if (!report.available) {
      await expect(page.getByText("Not enough listening yet")).toBeVisible();
      return;
    }
    // the story's slides: the card types it draws (not the milestones, collections or quality cards shown below it)
    const drawn = new Set<string>(CARD_TYPES);
    const expected = report.cards.filter((c) => drawn.has(c.type) && (!("track" in c) || (c as { track: unknown }).track)).length + (report.personality ? 1 : 0);
    await expect(page.getByTestId("rewind-dot")).toHaveCount(expected);
    const slide = page.getByTestId("rewind-slide");
    await expect(slide.getByRole("heading", { level: 2 })).toHaveText("Listening time");
    await page.getByTestId("rewind-next").click();
    await expect(slide.getByRole("heading", { level: 2 })).toHaveText("Variety");
    await slide.focus();
    await page.keyboard.press("ArrowLeft");
    await expect(slide.getByRole("heading", { level: 2 })).toHaveText("Listening time");
    await page.keyboard.press("End");
    await expect(page.getByTestId("rewind-next")).toBeDisabled();
    // Nothing advances on its own until Play, and Pause stops it.
    await page.keyboard.press("Home");
    await page.getByTestId("rewind-play").click();
    await expect(page.getByTestId("rewind-play")).toHaveAttribute("aria-pressed", "true");
    await page.getByTestId("rewind-play").click();
    await expect(page.getByTestId("rewind-play")).toHaveAttribute("aria-pressed", "false");
    await page.getByTestId("rewind-show-all").click();
    await expect(page.getByTestId("rewind-card")).toHaveCount(expected);
    await expect(page.getByTestId("rewind-saved")).toHaveCount(report.finalized && report.stored ? 1 : 0);

    // Share cards are drawn here and downloaded as PNG.
    await page.getByLabel(/^Wide/).check();
    await expect(page.getByTestId("rewind-share-canvas")).toHaveAttribute("width", "1200");
    const label = await page.getByTestId("rewind-share-canvas").getAttribute("aria-label");
    expect(label).not.toMatch(/https?:|localhost|e2e-admin/);
    const download = page.waitForEvent("download");
    await page.getByTestId("rewind-share-download").click();
    expect((await download).suggestedFilename()).toBe(`sonara-rewind-${year}-wide.png`);
    await expect(page.getByTestId("rewind-playlists")).toBeVisible();
  });

  test("a saved Rewind can be regenerated, the personality card explains itself, and a quiet period says so", async ({ page }) => {
    const track = (await get<{ items: { id: string; title: string; album: { id: string } | null }[] }>(page, "/tracks?limit=1&sort=title")).items[0];
    const snap = { id: track.id, title: track.title, artists: ["E2E Artist"], album: "E2E Album", album_id: track.album?.id ?? null, artwork_id: null, year: 2020 };
    const saved = {
      version: 1,
      kind: "year",
      period: { key: "2025", start: null, end: null, first_day: "2025-01-01", last_day: "2025-12-31", days: 365, tz: "UTC" },
      totals: { listening_ms: 600_000, plays: 40, completed: 30, skips: 2, tracks: 8, artists: 3, albums: 2, active_days: 6 },
      available: true,
      cards: [
        { type: "listening_time", minutes: 10, hours: 0.2, previous_minutes: 5 },
        { type: "top_track", track: snap, plays: 12, runners_up: [] },
      ],
      personality: { code: "night_owl", name: "The Night Owl", summary: "More than a third of your plays happen late at night.", reasons: ["40% of your plays were between 10 pm and 4 am (35% or more makes a Night Owl)."], runner_up: null, note: "Just for fun: based only on your listening patterns, not a personality test." },
      personality_hidden: false,
      finalized: true,
      stored: true,
      generated_at: "2026-01-01T06:00:00Z",
    };
    let regenerated = false;
    await page.route(/\/api\/v1\/rewind\/2025(\?.*)?$/, (route) => json(route, saved));
    await page.route(/\/api\/v1\/rewind\/2025\/playlists(\?.*)?$/, (route) => json(route, { items: [], frozen: true }));
    await page.route(/\/api\/v1\/rewind\/2025\/regenerate(\?.*)?$/, (route) => {
      regenerated = true;
      return json(route, { ...saved, generated_at: new Date().toISOString() });
    });
    await page.goto("/rewind/2025");
    await expect(page.getByTestId("rewind-saved")).toContainText("Saved on");
    await expect(page.getByTestId("rewind-dot")).toHaveCount(3);
    await page.getByTestId("rewind-slide").focus();
    await page.keyboard.press("End");
    const slide = page.getByTestId("rewind-slide");
    await expect(slide.getByRole("heading", { level: 2 })).toHaveText("Listening personality");
    await expect(slide).toContainText("The Night Owl");
    await expect(slide).toContainText("40% of your plays were between 10 pm and 4 am (35% or more makes a Night Owl).");
    await expect(slide).not.toContainText("Most of your listening");
    await expect(page.getByTestId("rewind-playlists-frozen")).toBeVisible();
    await expect(slide).toContainText("Just for fun");
    await page.getByTestId("rewind-regenerate").click();
    await expect(page.getByRole("alertdialog")).toContainText("may change");
    await page.getByRole("button", { name: "Regenerate" }).last().click();
    await expect(page.getByText("Rebuilt from your current history and library.")).toBeVisible();
    expect(regenerated).toBe(true);

    await page.route(/\/api\/v1\/rewind\/2024(\?.*)?$/, (route) => json(route, { ...saved, period: { ...saved.period, key: "2024" }, available: false, cards: [], personality: null, totals: { ...saved.totals, plays: 2 } }));
    await page.goto("/rewind/2024");
    await expect(page.getByText("Not enough listening yet")).toBeVisible();
    await expect(page.getByText(/this one has 2 plays/)).toBeVisible();
    await page.goto("/rewind/not-a-period");
    await expect(page.getByText("That isn’t a period Rewind can show")).toBeVisible();
  });

  test("a Rewind of one artist is chosen on the period's page, and one counted before 1.15 can be counted again", async ({ page }) => {
    const artist = (await get<{ items: { id: string; name: string }[] }>(page, "/artists?limit=1")).items[0];
    const track = (await get<{ items: { id: string; title: string }[] }>(page, "/tracks?limit=1&sort=title")).items[0];
    const snap = { id: track.id, title: track.title, artists: [artist.name], album: null, album_id: null, artwork_id: null, year: 2020 };
    const whole = {
      version: 2,
      kind: "year",
      period: { key: "2025", start: null, end: null, first_day: "2025-01-01", last_day: "2025-12-31", days: 365, tz: "Europe/Berlin" },
      totals: { listening_ms: 7_200_000, plays: 40, completed: 30, skips: 2, tracks: 8, artists: 3, albums: 2, active_days: 6 },
      available: true,
      cards: [{ type: "listening_time", minutes: 120, hours: 2, previous_minutes: 60 }],
      personality: null,
      personality_hidden: false,
      finalized: true,
      stored: true,
      generated_at: "2026-01-01T06:00:00Z",
      scope: null,
      compared_with: { first_day: "2024-01-01", last_day: "2024-12-31", same_part: false },
      counted_before: "1.15",
    };
    const about = {
      ...whole,
      version: 3,
      totals: { ...whole.totals, listening_ms: 3_600_000, plays: 18, artists: 1 },
      cards: [
        { type: "listening_time", minutes: 60, hours: 1, previous_minutes: null },
        { type: "share_of_listening", name: artist.name, plays: 18, of_plays: 40, share: 0.45, place: 1, among: 3 },
        { type: "first_listen", track: snap, date: "2023-06-01", in_period: false },
      ],
      scope: { kind: "artist", id: artist.id, name: artist.name, artwork_id: null },
      compared_with: null,
      counted_before: null,
    };
    let regenerated = 0;
    await page.route(/\/api\/v1\/rewind\/2025(\?.*)?$/, (route) => json(route, new URL(route.request().url()).searchParams.get("scope") === `artist:${artist.id}` ? about : whole));
    await page.route(/\/api\/v1\/rewind\/2025\/playlists(\?.*)?$/, (route) => json(route, { items: [], frozen: true }));
    await page.route(/\/api\/v1\/rewind\/2025\/regenerate(\?.*)?$/, (route) => {
      regenerated += 1;
      return json(route, { ...whole, version: 3, counted_before: null });
    });
    await page.goto("/rewind/2025");
    const notice = page.getByTestId("rewind-counted-before");
    await expect(notice).toContainText("Counted before Sonara 1.15.");
    await notice.getByRole("button", { name: "Count it again" }).click();
    await page.getByRole("alertdialog").getByRole("button", { name: "Regenerate" }).click();
    await expect(notice).toHaveCount(0);
    expect(regenerated).toBe(1);
    await expect(page.getByTestId("rewind-compared-with")).toContainText("2024");

    const chooser = page.getByTestId("rewind-scope");
    await chooser.getByTestId("rewind-scope-kind").click();
    await page.getByRole("option", { name: "One artist" }).click();
    await chooser.getByRole("button", { name: /^Artist/ }).click();
    await page.getByLabel("Search: Artist").fill(artist.name);
    await page.getByRole("option", { name: artist.name }).first().click();
    await expect(page).toHaveURL(new RegExp(`/rewind/2025\\?about=artist(:|%3A)${artist.id}$`));
    await expect(page.getByRole("heading", { level: 1, name: `${artist.name}, 2025` })).toBeVisible();
    await expect(page.getByTestId("rewind-dot")).toHaveCount(3);
    await page.getByTestId("rewind-next").click();
    await expect(page.getByTestId("rewind-slide")).toContainText("45%");
    // playlists and the quiz are about all listening
    await expect(page.getByTestId("rewind-playlists")).toHaveCount(0);
    await expect(page.getByRole("link", { name: "Quiz" })).toHaveCount(0);
    const download = page.waitForEvent("download");
    await page.getByTestId("rewind-share-download").click();
    expect((await download).suggestedFilename()).toMatch(/^sonara-rewind-2025-.+\.png$/);
    await chooser.getByTestId("rewind-scope-kind").click();
    await page.getByRole("option", { name: "All your listening" }).click();
    await expect(page).toHaveURL(/\/rewind\/2025$/);
  });

  test("a quiz: the real server says when there isn't enough music, and a full round plays clips, scores and finishes", async ({ page }) => {
    // The stack's small library: the real answer.
    await page.goto("/rewind/quiz");
    const real = page.waitForResponse((r) => r.url().endsWith("/api/v1/rewind/quizzes") && r.request().method() === "POST");
    await page.getByRole("button", { name: "Start" }).click();
    const response = await real;
    if (response.status() === 422) await expect(page.getByTestId("quiz-not-enough")).toBeVisible();
    else {
      expect(response.status()).toBe(201);
      await expect(page).toHaveURL(/\/rewind\/quiz\/[0-9a-f-]+$/);
    }

    // A round answered by the test.
    const track = (await get<{ items: { id: string }[] }>(page, "/tracks?limit=1&sort=title")).items[0];
    const quiz = {
      id: "e2e-quiz",
      period: null,
      difficulty: "easy",
      challenge_id: null,
      time_bonus: true,
      practice: false,
      question_count: 2,
      next_question: 0,
      answers: [],
      score: 0,
      correct: 0,
      streak: 0,
      finished_at: null,
    };
    // Questions name no track: the clip comes from a quiz-scoped URL (answered here with a real track's audio).
    const questions = [
      { index: 0, type: "guess_song", prompt: "Which song is this?", media: { clip: { url: "/api/v1/rewind/quizzes/e2e-quiz/questions/0/clip", duration_s: 3 } }, choices: [{ label: "Song A" }, { label: "Song B" }, { label: "Song C" }, { label: "Song D" }] },
      { index: 1, type: "release_year", prompt: "When was “Song A” released?", media: {}, choices: [{ label: "1999" }, { label: "2005" }, { label: "2012" }, { label: "2021" }] },
    ];
    const served: number[] = [];
    await page.route(/\/api\/v1\/rewind\/quizzes$/, (route) => (route.request().method() === "POST" ? json(route, quiz, 201) : route.continue()));
    await page.route(/\/api\/v1\/rewind\/quizzes\/e2e-quiz$/, (route) => json(route, quiz));
    await page.route(/\/api\/v1\/rewind\/quizzes\/e2e-quiz\/questions\/(\d+)$/, (route) => {
      const n = Number(new URL(route.request().url()).pathname.split("/").pop());
      served.push(n);
      return json(route, questions[n]);
    });
    await page.route(/\/api\/v1\/rewind\/quizzes\/e2e-quiz\/questions\/0\/clip(\?.*)?$/, async (route) => route.fulfill({ response: await page.request.get(`/api/v1/tracks/${track.id}/stream`) }));
    await page.route(/\/api\/v1\/rewind\/quizzes\/e2e-quiz\/answers$/, (route) => {
      const body = route.request().postDataJSON() as { question: number; choice: number; elapsed_ms?: number };
      expect(body.elapsed_ms).toBeUndefined(); // the server keeps the time
      return body.question === 0
        ? json(route, { correct: true, correct_choice: body.choice, explanation: "It was Song A.", points: 150, score: 150, streak: 1 })
        : json(route, { correct: false, correct_choice: 3, explanation: "It came out in 2021.", points: 0, score: 150, streak: 0 });
    });
    await page.route(/\/api\/v1\/rewind\/quizzes\/e2e-quiz\/finish$/, (route) =>
      json(route, { score: 150, correct: 1, questions: 2, accuracy: 0.5, best_streak: 1, high_score: 150, new_high_score: true, achievements: [{ code: "first_quiz", name: "First quiz finished" }] }),
    );
    await page.goto("/rewind/quiz");
    await page.getByLabel(/^Easy/).check();
    await page.getByRole("button", { name: "Start" }).click();
    await expect(page).toHaveURL(/\/rewind\/quiz\/e2e-quiz$/);
    await expect(page.getByRole("heading", { level: 2, name: "Which song is this?" })).toBeVisible();
    expect(served).toEqual([0]); // the next question is only asked for once it is shown
    await page.getByTestId("quiz-clip-play").click();
    await expect
      .poll(() => page.evaluate(() => [...document.querySelectorAll<HTMLAudioElement>('[data-testid="quiz-clip"] audio')].some((a) => !a.paused || a.currentTime > 0)), { timeout: 15_000 })
      .toBe(true);
    await page.getByTestId("quiz-choice").first().click();
    await expect(page.getByTestId("quiz-feedback")).toContainText("Right!");
    await expect(page.getByTestId("quiz-feedback")).toContainText("+150 points");
    await page.getByTestId("quiz-next").click();
    await expect(page.getByRole("heading", { level: 2, name: "When was “Song A” released?" })).toBeVisible();
    expect(served).toEqual([0, 1]);
    await page.getByTestId("quiz-choice").nth(1).click();
    await expect(page.getByTestId("quiz-feedback")).toContainText("Not quite.");
    await expect(page.getByTestId("quiz-choice").nth(3)).toContainText("Right answer");
    await page.getByTestId("quiz-next").click();
    await expect(page.getByTestId("quiz-finish")).toContainText("All 2 questions answered");
    await page.getByTestId("quiz-see-results").click();
    const results = page.getByTestId("quiz-results");
    await expect(results).toContainText("A new high score!");
    await expect(results).toContainText("50%");
    await expect(results).toContainText("First quiz finished");
  });

  test("challenges: honest when the library is too small, shareable codes, a locked leaderboard and an opt-in score", async ({ page }) => {
    await page.goto("/rewind/challenge");
    const real = page.waitForResponse((r) => r.url().endsWith("/api/v1/rewind/challenges") && r.request().method() === "POST");
    await page.getByTestId("challenge-create").getByRole("button", { name: "Create" }).click();
    if ((await real).status() === 422) await expect(page.getByText(/too small for a challenge/)).toBeVisible();

    const challenge = { code: "E2Ecode1", name: "Office mix", difficulty: "normal", questions: 1, expires_at: new Date(Date.now() + 86_400_000).toISOString(), attempt: null };
    const quiz = {
      id: "e2e-challenge-quiz",
      period: null,
      difficulty: "normal",
      challenge_id: "c1",
      time_bonus: true,
      practice: false,
      question_count: 1,
      next_question: 0,
      answers: [],
      score: 0,
      correct: 0,
      streak: 0,
      finished_at: null,
    };
    const question = { index: 0, type: "guess_artist", prompt: "Who performs “Song A”?", media: {}, choices: [{ label: "A" }, { label: "B" }, { label: "C" }, { label: "D" }] };
    let finishBody: unknown = null;
    await page.route(/\/api\/v1\/rewind\/challenges$/, (route) => json(route, challenge, 201));
    await page.route(/\/api\/v1\/rewind\/challenges\/E2Ecode1$/, (route) => json(route, challenge));
    await page.route(/\/api\/v1\/rewind\/challenges\/E2Ecode1\/leaderboard$/, (route) => json(route, { error: { code: "not_found", message: "Take the challenge to see its leaderboard." } }, 404));
    await page.route(/\/api\/v1\/rewind\/challenges\/E2Ecode1\/quiz$/, (route) => json(route, quiz, 201));
    await page.route(/\/api\/v1\/rewind\/quizzes\/e2e-challenge-quiz$/, (route) => json(route, quiz));
    await page.route(/\/api\/v1\/rewind\/quizzes\/e2e-challenge-quiz\/questions\/0$/, (route) => json(route, question));
    await page.route(/\/api\/v1\/rewind\/quizzes\/e2e-challenge-quiz\/answers$/, (route) => json(route, { correct: true, correct_choice: 0, explanation: null, points: 165, score: 165, streak: 1 }));
    await page.route(/\/api\/v1\/rewind\/quizzes\/e2e-challenge-quiz\/finish$/, (route) => {
      finishBody = route.request().postDataJSON();
      return json(route, { score: 165, correct: 1, questions: 1, accuracy: 1, best_streak: 1, high_score: 165, new_high_score: false, achievements: [{ code: "challenger", name: "Took part in a challenge" }] });
    });
    await page.reload();
    // Challenge hints describe random library songs, not your own listening.
    await expect(page.getByTestId("challenge-create")).toContainText("Random songs from the library");
    await page.getByTestId("challenge-create").getByLabel("Name").fill("Office mix");
    await page.getByTestId("challenge-create").getByRole("button", { name: "Create" }).click();
    await expect(page.getByTestId("challenge-code")).toHaveText("E2Ecode1");
    await expect(page.getByTestId("challenge-created")).toContainText("/rewind/challenge/E2Ecode1");
    await page.getByRole("link", { name: "Open the challenge" }).click();
    await expect(page.getByRole("heading", { level: 1, name: "Office mix" })).toBeVisible();
    await expect(page.getByTestId("leaderboard-locked")).toBeVisible();
    await page.getByTestId("challenge-take").click();
    await expect(page).toHaveURL(/\/rewind\/quiz\/e2e-challenge-quiz\?challenge=E2Ecode1$/);
    await page.getByTestId("quiz-choice").first().click();
    await page.getByTestId("quiz-next").click();
    const optIn = page.getByRole("checkbox", { name: /Show my score on this challenge’s leaderboard/ });
    await expect(optIn).not.toBeChecked();
    await optIn.check();
    await page.getByTestId("quiz-see-results").click();
    await expect(page.getByTestId("quiz-results")).toContainText("Took part in a challenge");
    expect(finishBody).toEqual({ leaderboard: true });

    // After a first attempt, taking it again is practice: it never reaches the leaderboard.
    await page.route(/\/api\/v1\/rewind\/challenges\/E2Ecode1$/, (route) =>
      json(route, { ...challenge, attempt: { quiz_id: quiz.id, finished: true, score: 165, correct: 1, on_leaderboard: true, practice_attempts: 0 } }),
    );
    await page.goto("/rewind/challenge/E2Ecode1");
    await expect(page.getByTestId("challenge-take")).toHaveText(/Practice again/);
    await expect(page.getByTestId("challenge-attempt")).toContainText("practice rounds never change the leaderboard");

    // Joining by code goes to the same page.
    await page.goto("/rewind/challenge");
    await page.getByTestId("challenge-join").getByLabel("Code").fill("E2Ecode1");
    await page.getByTestId("challenge-join").getByRole("button", { name: "Open" }).click();
    await expect(page).toHaveURL(/\/rewind\/challenge\/E2Ecode1$/);
  });

  test("weeks: any week can be picked, and older weeks with listening are listed", async ({ page }) => {
    await page.goto("/rewind");
    const picker = page.getByTestId("rewind-week-picker");
    await picker.getByLabel("The week of").fill("2025-05-20");
    await expect(picker).toContainText("Week 21, 2025");
    await picker.getByRole("button", { name: "Show" }).click();
    await expect(page).toHaveURL(/\/rewind\/2025-W21$/);
    const periods = await get<{ weeks?: { key: string }[] }>(page, "/rewind/periods");
    await page.goto("/rewind");
    if (periods.weeks?.length) await expect(page.getByTestId("rewind-weeks").getByRole("link").first()).toHaveAttribute("href", `/rewind/${periods.weeks[0].key}`);
  });

  test("the time zone can be set to any zone in Settings, and the personality can be hidden", async ({ page }) => {
    const csrf = (await page.context().cookies()).find((c) => c.name === "sonara_csrf")?.value ?? "";
    const prefs = await get<Record<string, unknown> & { timezone: string | null }>(page, "/me/preferences");
    try {
      await page.goto("/settings/profile");
      const section = page.locator("#time-zone");
      await section.getByTestId("timezone-input").fill("Asia/Tokyo");
      await expect(section).toContainText("there now");
      await section.getByTestId("timezone-save").click();
      await expect(section.getByTestId("timezone-current")).toHaveText("Asia/Tokyo");
      expect((await get<{ timezone: string | null }>(page, "/me/preferences")).timezone).toBe("Asia/Tokyo");
      await section.getByTestId("timezone-input").fill("Not/AZone");
      await section.getByTestId("timezone-save").click();
      await expect(section.getByRole("alert")).toContainText("Choose a zone from the list");

      await page.goto("/rewind");
      await expect(page.getByTestId("rewind-settings")).toContainText("Asia/Tokyo");
      const toggle = page.getByTestId("rewind-show-personality");
      await expect(toggle).toBeChecked();
      await toggle.click();
      await expect(toggle).not.toBeChecked();
      // The switch changes at once; the preference is saved right after.
      await expect
        .poll(async () => (await get<{ preferences: { rewind?: { show_personality?: boolean } } }>(page, "/me/preferences")).preferences.rewind?.show_personality)
        .toBe(false);
    } finally {
      expect((await page.request.put("/api/v1/me/preferences", { data: prefs, headers: { "X-CSRF-Token": csrf } })).ok()).toBeTruthy();
    }
  });

  test("Rewind offers the browser's time zone when none is set, and the rewind notification category exists", async ({ page }) => {
    const csrf = (await page.context().cookies()).find((c) => c.name === "sonara_csrf")?.value ?? "";
    const prefs = await get<Record<string, unknown> & { timezone: string | null }>(page, "/me/preferences");
    const zone = await page.evaluate(() => Intl.DateTimeFormat().resolvedOptions().timeZone);
    try {
      await page.goto("/rewind");
      await page.evaluate(() => window.localStorage.removeItem("sonara.rewind.tz-dismissed"));
      await page.reload();
      const offer = page.getByTestId("rewind-timezone");
      if (prefs.timezone || zone === "UTC") {
        await expect(offer).toHaveCount(0);
      } else {
        await expect(offer).toContainText(zone);
        await offer.getByRole("button", { name: `Use ${zone}` }).click();
        await expect(page.getByText(`Rewind now uses ${zone}.`)).toBeVisible();
        expect((await get<{ timezone: string | null }>(page, "/me/preferences")).timezone).toBe(zone);
        await expect(offer).toHaveCount(0);
      }
      await page.goto("/settings/notifications");
      await expect(page.getByTestId("notification-categories")).toContainText("Rewind");
    } finally {
      await page.evaluate(() => window.localStorage.removeItem("sonara.rewind.tz-dismissed"));
      expect((await page.request.put("/api/v1/me/preferences", { data: prefs, headers: { "X-CSRF-Token": csrf } })).ok()).toBeTruthy();
    }
  });
});
