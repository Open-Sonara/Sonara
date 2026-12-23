import { expect, test, type Page } from "@playwright/test";
import { closeSidePanel, findAlbum, login, unique } from "./helpers";

/**
 * Phase 44 (Sonara Visualizer), the visualizer in the player (U1): the bar's button and V show the picture in place of the
 * artwork, it moves into immersive mode and ambient mode and back without starting again, and the settings page asks
 * before it switches the flash limiter off or deletes usage numbers.
 *
 * Above all, playback first: with the picture on Ultra, a preset whose shader doesn't compile, a lost graphics context, a
 * two-second stall of the main thread and a picture saved from it, the music goes on. Real audio files play on the player's decks; the page samples
 * them every 50 ms: something always plays, positions only go forward, a deck only pauses at the end of its song, and the
 * gapless switch and the crossfade happen. Everything the spec changes is put back.
 */

const VIZ = "/api/v1/visualizer";
// WebGL in headless Chromium: the lost context needs a real one.
test.use({ launchOptions: { args: ["--use-angle=swiftshader", "--enable-unsafe-swiftshader", "--autoplay-policy=no-user-gesture-required"] } });

async function csrf(page: Page): Promise<string> {
  return (await page.context().cookies()).find((c) => c.name === "sonara_csrf")?.value ?? "";
}

interface AlbumTrack {
  id: string;
  title: string;
  duration_s?: number | null;
}

/** Two albums of at least two tracks whose files decode (the one-track fixture album holds a stub file). */
async function twoAlbums(page: Page): Promise<[AlbumTrack[], AlbumTrack[]] | null> {
  const { items } = (await (await page.request.get("/api/v1/albums?sort=title&limit=100")).json()) as { items: { id: string; track_count: number }[] };
  const albums = items.filter((a) => a.track_count >= 2).slice(0, 2);
  if (albums.length < 2) return null;
  const tracks = async (id: string) => ((await (await page.request.get(`/api/v1/albums/${id}`)).json()) as { tracks: AlbumTrack[] }).tracks;
  return [await tracks(albums[0].id), await tracks(albums[1].id)];
}

/** The page writes down what its audio decks do: every media event and, every 50 ms, which decks play where. */
async function watchDecks(page: Page) {
  await page.addInitScript(() => {
    type Sample = { t: number; playing: { id: string; time: number; duration: number }[] };
    type Event = { type: string; t: number; id: string; time: number; duration: number };
    const w = window as unknown as { __decks: { events: Event[]; samples: Sample[] } };
    w.__decks = { events: [], samples: [] };
    const deckOf = (target: EventTarget | null) => (target instanceof HTMLAudioElement && target.dataset.testid === "audio-deck" ? target : null);
    for (const type of ["play", "pause", "ended", "seeking", "waiting", "error"]) {
      document.addEventListener(
        type,
        (event) => {
          const deck = deckOf(event.target);
          if (deck) w.__decks.events.push({ type, t: performance.now(), id: deck.dataset.eqTrack ?? "", time: deck.currentTime, duration: deck.duration });
        },
        true,
      );
    }
    setInterval(() => {
      const decks = [...document.querySelectorAll<HTMLAudioElement>('audio[data-testid="audio-deck"]')];
      w.__decks.samples.push({ t: performance.now(), playing: decks.filter((d) => !d.paused).map((d) => ({ id: d.dataset.eqTrack ?? "", time: d.currentTime, duration: d.duration })) });
    }, 50);
  });
}

const decks = (page: Page) => page.evaluate(() => (window as unknown as { __decks: { events: { type: string; t: number; id: string; time: number; duration: number }[]; samples: { t: number; playing: { id: string; time: number; duration: number }[] }[] } }).__decks);

/** The deck that plays now: its track and position. */
const playingNow = (page: Page) =>
  page.evaluate(() => {
    const deck = [...document.querySelectorAll<HTMLAudioElement>('audio[data-testid="audio-deck"]')].filter((d) => !d.paused).sort((a, b) => a.currentTime - b.currentTime)[0];
    return deck ? { id: deck.dataset.eqTrack ?? "", time: deck.currentTime, duration: deck.duration, now: performance.now() } : null;
  });

/** Waits until a deck has this song loaded far enough to play (the engine loads the next one in a song's last 30 seconds). */
async function loaded(page: Page, id: string) {
  await expect
    .poll(() => page.evaluate((id) => [...document.querySelectorAll<HTMLAudioElement>('audio[data-testid="audio-deck"]')].some((d) => d.dataset.eqTrack === id && d.readyState >= 3), id), { timeout: 30_000 })
    .toBe(true);
}

/** Jumps forward to near the end of the song that plays with the seek bar's keys, as a person would (10 s and 1 s steps). */
async function seekToEnd(page: Page, secondsLeft: number) {
  const now = await playingNow(page);
  expect(now, "something plays").not.toBeNull();
  const ahead = Math.max(0, Math.floor(now!.duration - secondsLeft - now!.time));
  const seek = page.getByRole("slider", { name: "Seek" }).filter({ visible: true }).first();
  await seek.focus();
  for (let i = 0; i < Math.floor(ahead / 10); i++) await page.keyboard.press("PageUp");
  for (let i = 0; i < ahead % 10; i++) await page.keyboard.press("ArrowRight");
  await expect.poll(async () => (await playingNow(page))?.time ?? 0).toBeGreaterThan(now!.duration - secondsLeft - 2);
}

/** The picture's own element (a canvas, or the lighter picture's box) in a place. */
const stageIn = (page: Page, place: string) => page.getByTestId(`viz-surface-${place}`).locator('[role="img"] > *').first();

test.describe("the visualizer in the player", () => {
  test.beforeEach(async ({ page }) => {
    await page.setViewportSize({ width: 1440, height: 900 });
    await login(page);
    const token = await csrf(page);
    expect((await page.request.patch(`${VIZ}/settings`, { data: { enabled: true }, headers: { "X-CSRF-Token": token } })).ok()).toBe(true);
  });
  test.afterEach(async ({ page }) => {
    await closeSidePanel(page);
  });

  test("the button, V, the view, immersive and ambient: one picture that moves without starting again", async ({ page }) => {
    const album = await findAlbum(page.request, 2);
    test.skip(!album, "Needs an album. Set E2E_LIBRARY_PATH when running the setup project.");
    await page.goto(`/albums/${album!.id}`);
    await page.getByTestId("collection-play").click();
    const bar = page.getByTestId("player-bar");
    await expect(bar.getByRole("button", { name: "Pause" })).toBeVisible({ timeout: 20_000 });

    // The bar's button opens the view in the full-screen player.
    const button = bar.getByTestId("player-visualizer-toggle");
    await expect(button).toHaveAttribute("aria-pressed", "false");
    await button.click();
    const full = page.getByRole("dialog", { name: "Now playing" });
    await expect(full).toBeVisible();
    await expect(full.getByTestId("viz-view")).toBeVisible();
    await expect(full.getByTestId("fullscreen-visualizer-toggle")).toHaveAttribute("aria-pressed", "true");
    await expect(full.getByTestId("viz-preset-menu")).not.toContainText("Starting…", { timeout: 20_000 });
    await expect(stageIn(page, "view")).toBeAttached();
    await stageIn(page, "view").evaluate((el) => ((el as HTMLElement & { __mark?: number }).__mark = 44));
    await expect(full.getByTestId("viz-chip")).toBeVisible();

    // Immersive: the same picture, full size; Escape goes back to the view.
    await full.getByTestId("viz-open-immersive").click();
    const immersive = page.getByTestId("viz-immersive");
    await expect(immersive).toBeVisible();
    await expect(stageIn(page, "immersive")).toBeAttached();
    expect(await stageIn(page, "immersive").evaluate((el) => (el as HTMLElement & { __mark?: number }).__mark)).toBe(44);
    await expect(immersive.getByTestId("viz-immersive-close")).toHaveAccessibleName("Leave immersive");
    // N steps to the next preset; the strip lists them.
    const strip = immersive.getByTestId("viz-strip-toggle");
    await expect(strip).not.toContainText("Starting…");
    const before = await strip.innerText();
    await page.keyboard.press("n");
    await expect.poll(() => strip.innerText()).not.toBe(before);
    await strip.click();
    await expect(immersive.getByTestId("viz-strip-option").first()).toBeVisible();
    await page.keyboard.press("Escape");
    await expect(immersive.getByTestId("viz-strip-option")).toHaveCount(0);
    await page.keyboard.press("Escape");
    await expect(immersive).toBeHidden();
    await expect(full.getByTestId("viz-view")).toBeVisible();
    expect(await stageIn(page, "view").evaluate((el) => (el as HTMLElement & { __mark?: number }).__mark)).toBe(44);

    // Ambient: a clock and the song, and back.
    await full.getByTestId("viz-open-ambient").click();
    const ambient = page.getByTestId("viz-ambient");
    await expect(ambient).toBeVisible();
    await expect(ambient.getByTestId("viz-ambient-clock")).toHaveText(/\d{1,2}:\d{2}/);
    expect(await stageIn(page, "ambient").evaluate((el) => (el as HTMLElement & { __mark?: number }).__mark)).toBe(44);
    await ambient.getByTestId("viz-ambient-close").click();
    await expect(full.getByTestId("viz-view")).toBeVisible();

    // Adjust: the person's intensity and brightness, then the preset's own controls that do something now.
    await full.getByTestId("viz-adjust-toggle").click();
    const adjust = page.getByTestId("viz-adjust");
    await expect(adjust.getByRole("slider", { name: "Intensity" })).toBeVisible();
    await expect(adjust.getByRole("slider", { name: "Brightness" })).toBeVisible();
    await page.keyboard.press("Escape");
    await expect(adjust).toBeHidden();

    // V closes it: the full-screen player was opened for the view and closes with it; V opens it again.
    await page.keyboard.press("v");
    await expect(full).toBeHidden();
    await expect(button).toHaveAttribute("aria-pressed", "false");
    await page.keyboard.press("v");
    await expect(full.getByTestId("viz-view")).toBeVisible();
    // The header's button brings the artwork back and leaves the full-screen player open.
    await full.getByTestId("fullscreen-visualizer-toggle").click();
    await expect(full.getByTestId("viz-view")).toBeHidden();
    await expect(full).toBeVisible();
    await page.keyboard.press("Escape");
    await expect(full).toBeHidden();

    // Narrow: the bar keeps its Visualizer button (Full screen goes under More first).
    await page.setViewportSize({ width: 820, height: 900 });
    await expect(bar.getByTestId("player-visualizer-toggle")).toBeVisible();
    await bar.getByTestId("player-more").click();
    await expect(page.getByTestId("more-fullscreen")).toBeVisible();
    await expect(page.getByTestId("more-visualizer")).toHaveCount(0);
    await page.keyboard.press("Escape");
    await page.setViewportSize({ width: 1440, height: 900 });
    const pause = bar.getByTestId("player-play-pause");
    if ((await pause.getAttribute("aria-label")) === "Pause") await pause.click();

    // Switched off in the settings: no button, and V does nothing (beforeEach switches it on again).
    const token = await csrf(page);
    expect((await page.request.patch(`${VIZ}/settings`, { data: { enabled: false }, headers: { "X-CSRF-Token": token } })).ok()).toBe(true);
    await page.reload();
    await expect(bar.getByTestId("player-play-pause")).toBeVisible();
    await expect(bar.getByTestId("player-visualizer-toggle")).toHaveCount(0);
    await page.keyboard.press("v");
    await expect(page.getByRole("dialog", { name: "Now playing" })).toBeHidden();
    expect((await page.request.patch(`${VIZ}/settings`, { data: { enabled: true }, headers: { "X-CSRF-Token": token } })).ok()).toBe(true);
  });

  test("playback first: Ultra on WebGL 2, a broken preset, a lost graphics context and a stalled page don't touch the music", async ({ page }) => {
    test.setTimeout(360_000); // CI's machines draw without a graphics card, several times slower
    const albums = await twoAlbums(page);
    test.skip(!albums, "Needs two albums of two tracks. Set E2E_LIBRARY_PATH when running the setup project.");
    const [first, second] = albums!;
    const token = await csrf(page);
    const headers = { "X-CSRF-Token": token };
    const prefs = await (await page.request.get("/api/v1/me/preferences")).json();
    delete prefs.theme_id;
    const crossfade = { ...prefs, preferences: { ...prefs.preferences, playback: { ...(prefs.preferences?.playback ?? {}), crossfade_s: 4 } } };
    // A preset whose shader doesn't compile: the server keeps it (it can't compile shaders), the browser can't show it.
    const minimal = (await (await page.request.get(`${VIZ}/presets/${encodeURIComponent("builtin:minimal")}`)).json()) as { document: { meta?: object; scene: { layers: unknown[] }; controls?: unknown[] } };
    const broken = structuredClone(minimal.document);
    const brokenName = unique("U1 broken shader");
    broken.meta = { ...(broken.meta ?? {}), name: brokenName };
    broken.scene.layers = [{ id: "s", type: "shader", params: { code: "vec4 draw(vec2 uv) { return vec4(broken_here); }" } }];
    broken.controls = [];
    const made = await page.request.post(`${VIZ}/presets`, { data: { document: broken }, headers });
    expect(made.status()).toBe(201);
    const brokenRef = ((await made.json()) as { preset: { ref: string } }).preset.ref;
    // Two songs of one album (gapless between them), then another album's (a crossfade).
    const made2 = await page.request.post("/api/v1/playlists", { data: { name: unique("U1 playback first"), track_ids: [first[0].id, first[1].id, second[0].id] }, headers });
    const playlist = (await made2.json()) as { id: string; name: string };
    const deviceSettings: { url: string; body: unknown }[] = [];
    page.on("response", async (response) => {
      if (response.request().method() === "GET" && /\/visualizer\/settings\/devices\/[^/?]+$/.test(response.url()) && response.ok() && !deviceSettings.length) {
        // A page that went on meanwhile took the body with it: a later answer is kept instead.
        const answer = (await response.json().catch(() => null)) as { settings: unknown } | null;
        if (answer && !deviceSettings.length) deviceSettings.push({ url: response.url(), body: answer.settings });
      }
    });
    expect((await page.request.put("/api/v1/me/preferences", { data: crossfade, headers })).ok()).toBe(true);
    await watchDecks(page);
    try {
      // Ultra on this device, through the settings page.
      await page.goto("/visualizer/settings");
      await page.getByTestId("viz-profile").click();
      await page.getByRole("option", { name: "Ultra" }).click();
      await expect(page.getByTestId("viz-profile")).toHaveText("Ultra");
      // With the graphics card, also where the browser draws without one (a test machine): the context can be lost then.
      await page.getByTestId("viz-backend").getByRole("radio", { name: "WebGL 2" }).click();
      await expect(page.getByTestId("viz-backend").getByRole("radio", { name: "WebGL 2" })).toBeChecked();

      await page.goto(`/playlists/${playlist.id}`);
      await page.getByRole("button", { name: `Play ${playlist.name}` }).click();
      await expect.poll(async () => (await playingNow(page))?.time ?? 0, { timeout: 20_000 }).toBeGreaterThan(0.3);
      const start = (await playingNow(page))!;
      expect(start.id).toBe(first[0].id);

      // The picture, on Ultra.
      await page.keyboard.press("v");
      const full = page.getByRole("dialog", { name: "Now playing" });
      await expect(full.getByTestId("viz-view")).toBeVisible();
      await expect(full.getByTestId("viz-preset-menu")).not.toContainText("Starting…", { timeout: 20_000 });
      await full.getByTestId("viz-open-immersive").click();
      await expect(page.getByTestId("viz-immersive")).toBeVisible();

      // A lost graphics context: the picture starts again by itself (or lighter), the music doesn't notice. A machine that
      // draws without a graphics card (CI's) can find Ultra too much from the start: the lightweight picture (no canvas) runs
      // then, there is no context to lose, and the rest still shows that the music comes first.
      const drawing = () =>
        page.evaluate(() => {
          const first = document.querySelector('[data-testid="viz-surface-immersive"] [role="img"] > *');
          if (!first) return "nothing";
          return first instanceof HTMLCanvasElement ? (first.getContext("webgl2") ? "webgl2" : "other") : "lite";
        });
      await expect.poll(drawing, { timeout: 20_000 }).toMatch(/^(webgl2|lite)$/);
      const weak = (await drawing()) === "lite";
      if (!weak) {
        await page.evaluate(() => document.querySelector<HTMLCanvasElement>('[data-testid="viz-surface-immersive"] [role="img"] > canvas')!.getContext("webgl2")!.getExtension("WEBGL_lose_context")!.loseContext());
      } else test.info().annotations.push({ type: "note", description: "Ultra was too much for this machine: the lightweight picture ran, no context was lost." });
      await expect(stageIn(page, "immersive")).toBeAttached();
      await page.waitForTimeout(1500);

      // A two-second stall of the main thread: the sound plays on (the position moved on by about as much).
      const beforeStall = (await playingNow(page))!;
      await page.evaluate(() => {
        const until = performance.now() + 2000;
        while (performance.now() < until) {
          // busy
        }
      });
      const afterStall = (await playingNow(page))!;
      expect(afterStall.id).toBe(beforeStall.id);
      expect(afterStall.time - beforeStall.time).toBeGreaterThan(((afterStall.now - beforeStall.now) / 1000) * 0.8);

      // Gapless into the album's next song while the picture runs on Ultra. First where the engine loads the next song, and
      // only once it has: straight to the last seconds leaves no time to load it on a slow machine, and that isn't the point.
      await seekToEnd(page, 20);
      await loaded(page, first[1].id);
      await seekToEnd(page, 4);
      await expect.poll(async () => (await playingNow(page))?.id, { timeout: 30_000 }).toBe(first[1].id);

      // A picture of this moment, saved while the music plays (drawn again at the screen's size, never with sound).
      await page.keyboard.press("Escape");
      await expect(full.getByTestId("viz-view")).toBeVisible();
      await full.getByTestId("viz-capture-open").click();
      const capture = page.getByRole("dialog", { name: "Save a picture or clip" });
      await expect(capture).toBeVisible();
      // A machine that draws without a graphics card (CI's) can find Ultra too much: the lightweight picture takes over, also
      // while the dialog is open, and it says it can't be saved, which is right too. A mistake while saving fails here.
      const save = capture.getByTestId("viz-capture-save");
      const lite = capture.getByTestId("viz-capture-lite");
      const failed = capture.getByTestId("viz-capture-error");
      await expect(save.or(lite)).toBeVisible();
      let outcome = "lite";
      if (await save.isVisible()) {
        const download = page.waitForEvent("download", { timeout: 120_000 }).then((d) => d.suggestedFilename(), () => "no download");
        await save.click({ timeout: 10_000 }).catch(() => undefined); // the lightweight picture may have just taken over
        outcome = await Promise.race([
          download,
          lite.waitFor({ timeout: 120_000 }).then(() => "lite", () => "nothing"),
          failed.waitFor({ timeout: 120_000 }).then(async () => `error: ${await failed.textContent()}`, () => "nothing"),
        ]);
      }
      if (outcome === "lite") await page.keyboard.press("Escape");
      else expect(outcome).toMatch(/\.png$/);
      await expect(capture).toBeHidden();
      await expect(full.getByTestId("viz-view")).toBeVisible();

      // The broken preset, chosen in the view's list: what can't be drawn is left out and a sentence says why.
      await full.getByTestId("viz-preset-menu").click();
      const list = page.getByRole("list", { name: "Presets" });
      const option = list.getByTestId("viz-preset-option").filter({ hasText: brokenName });
      for (let i = 0; i < 60 && !(await option.isVisible()); i++) {
        await list.evaluate((el) => (el.scrollTop += 200));
        await page.waitForTimeout(100);
      }
      await option.click();
      await expect(full.getByTestId("viz-status-line")).toContainText("mistake", { timeout: 15_000 });
      await expect(stageIn(page, "view")).toBeAttached();

      // The crossfade into the other album's song, once it's loaded (as above). On a machine too weak for Ultra a crossfade
      // isn't required: the checks below still hold it to no gap.
      await page.waitForTimeout(1500);
      await seekToEnd(page, 20);
      await loaded(page, second[0].id);
      await seekToEnd(page, 7);
      await expect.poll(async () => (await playingNow(page))?.id, { timeout: 30_000 }).toBe(second[0].id);
      // Both songs played at once for a while: read from the samples afterwards, not polled for while it happens.
      if (!weak) expect((await decks(page)).samples.some((s) => s.playing.length === 2 && s.playing.some((p) => p.id === second[0].id)), "the two songs overlapped").toBe(true);
      await page.waitForTimeout(2500);

      // What the decks did, from the first sound on.
      const { events, samples } = await decks(page);
      const heard = samples.filter((s) => s.t >= start.now);
      // Something always played: no gap longer than the sampling's own jitter (the stall's two seconds have no samples).
      let silentFrom: number | null = null;
      let longestSilence = 0;
      for (const s of heard) {
        if (s.playing.length === 0) silentFrom ??= s.t;
        else if (silentFrom !== null) {
          longestSilence = Math.max(longestSilence, s.t - silentFrom);
          silentFrom = null;
        }
      }
      expect(longestSilence, "the longest time nothing played (ms)").toBeLessThan(300);
      expect(heard.at(-1)!.playing.length, "it still plays").toBeGreaterThan(0);
      // Positions only went forward, so nothing started again. A key on the seek bar goes to a whole second from what the bar
      // showed a moment before, which can be a little behind where the song is: less than half a second back is that.
      const seen = new Map<string, number>();
      for (const s of heard) {
        for (const p of s.playing) {
          const last = seen.get(p.id);
          if (last !== undefined) expect(p.time, `${p.id} went back`).toBeGreaterThanOrEqual(last - 0.5);
          seen.set(p.id, p.time);
        }
      }
      expect([...seen.keys()]).toEqual(expect.arrayContaining([first[0].id, first[1].id, second[0].id]));
      // A deck paused only at the end of its song (the gapless switch, the end of the crossfade).
      const pauses = events.filter((e) => e.type === "pause" && e.t >= start.now);
      for (const p of pauses) expect(p.duration - p.time, `${p.id} paused ${(p.duration - p.time).toFixed(1)} s before its end`).toBeLessThan(5);
      // No deck failed (an "abort" is a deck that ended being given the next song to load).
      expect(events.filter((e) => e.type === "error" && e.t >= start.now)).toEqual([]);
    } finally {
      await page.request.put("/api/v1/me/preferences", { data: prefs, headers });
      await page.request.delete(`/api/v1/playlists/${playlist.id}`, { headers });
      await page.request.delete(`${VIZ}/presets/${encodeURIComponent(brokenRef)}`, { headers });
      if (deviceSettings[0]) await page.request.put(deviceSettings[0].url, { data: deviceSettings[0].body, headers });
      await page.evaluate(() => document.querySelectorAll<HTMLAudioElement>('audio[data-testid="audio-deck"]').forEach((d) => d.pause())).catch(() => undefined);
    }
  });

  test("the settings: a test of this device, and questions before the flash limiter goes off or numbers are deleted", async ({ page }) => {
    test.setTimeout(90_000);
    const before = await (await page.request.get(`${VIZ}/settings`)).json();
    await page.goto("/visualizer/settings");
    await expect(page.getByRole("heading", { level: 2, name: "Settings" })).toBeVisible();

    // Not limited asks first; cancelling keeps the limiter.
    const flashing = page.getByTestId("viz-flashing");
    await flashing.getByRole("radio", { name: "Not limited" }).click();
    const ask = page.getByRole("alertdialog", { name: "Switch the flash limiter off on this device?" });
    await expect(ask).toBeVisible();
    await ask.getByRole("button", { name: "Cancel" }).click();
    await expect(flashing.getByRole("radio", { name: "Not limited" })).not.toBeChecked();

    // Usage numbers: switching off asks, because it deletes them.
    const usage = page.getByTestId("viz-usage-switch");
    if (await usage.isVisible()) {
      if (!(await usage.isChecked())) {
        // Counting is off for this person: nothing to delete, so no question.
      } else {
        await usage.click();
        const stop = page.getByRole("alertdialog");
        await expect(stop).toBeVisible();
        await stop.getByRole("button", { name: "Cancel" }).click();
        await expect(usage).toBeChecked();
      }
    }

    // The device test: ten seconds of a preset, numbers, and a profile it proposes.
    await page.getByTestId("viz-run-test").click();
    const result = page.getByTestId("viz-test-result");
    await expect(result).toBeVisible({ timeout: 30_000 });
    await expect(result).toContainText(/frames a second|frame/);

    const after = await (await page.request.get(`${VIZ}/settings`)).json();
    expect(after.settings?.safety ?? after.safety).toEqual(before.settings?.safety ?? before.safety);
  });

  test("a song's timeline chooses the preset, can rest for this time, and the view saves pictures", async ({ page }) => {
    const album = await findAlbum(page.request, 2);
    test.skip(!album, "Needs an album. Set E2E_LIBRARY_PATH when running the setup project.");
    const headers = { "X-CSRF-Token": await csrf(page) };
    const { tracks } = (await (await page.request.get(`/api/v1/albums/${album!.id}`)).json()) as { tracks: { id: string }[] };
    const sakura = ((await (await page.request.get(`${VIZ}/presets/${encodeURIComponent("builtin:sakura")}`)).json()) as { name: string }).name;
    const name = unique("U1 timeline");
    const document = {
      format: "sonara.visualizer.timeline",
      version: 1,
      meta: { name, description: "", author: "", license: "" },
      recording: { title: "", artist: "", duration: 0 },
      markers: [],
      tracks: [{ id: "p", target: "preset", enabled: true, keys: [{ time: 0, value: "builtin:sakura", ease: "hold" }] }],
    };
    const made = await page.request.post(`${VIZ}/timelines`, { data: { track_id: tracks[0].id, name, enabled: true, document }, headers });
    expect(made.status()).toBe(201);
    const timeline = ((await made.json()) as { timeline: { id: string } }).timeline;
    try {
      await page.goto(`/albums/${album!.id}`);
      await page.getByTestId("collection-play").click();
      const bar = page.getByTestId("player-bar");
      await expect(bar.getByRole("button", { name: "Pause" })).toBeVisible({ timeout: 20_000 });
      await bar.getByTestId("player-visualizer-toggle").click();
      const full = page.getByRole("dialog", { name: "Now playing" });
      // The song's own timeline names the preset; "About this picture" says so.
      await expect(full.getByTestId("viz-preset-menu")).toContainText(sakura, { timeout: 20_000 });
      await full.getByTestId("viz-info-toggle").click();
      const info = page.getByTestId("viz-info");
      await expect(info).toContainText(`Your timeline “${name}” chose it for this song`);
      const section = info.getByTestId("viz-timeline");
      await expect(section).toContainText(name);
      // Not this time: the usual order chooses; the timeline is offered to play again.
      await section.getByRole("button", { name: "Not this time" }).click();
      await expect(section).toContainText("No timeline plays with this song now.");
      await expect(info).not.toContainText("Your timeline");
      await section.getByRole("button", { name: `Play “${name}”` }).click();
      await expect(info).toContainText(`Your timeline “${name}” chose it for this song`);
      await page.keyboard.press("Escape");

      // Save a picture or clip: a dialog of its own over the player; Escape closes only it.
      const camera = full.getByTestId("viz-capture-open");
      await camera.click();
      const capture = page.getByRole("dialog", { name: "Save a picture or clip" });
      await expect(capture).toBeVisible();
      // Headless browsers draw without a graphics card: the lighter picture says it can't be saved.
      await expect(capture.getByTestId("viz-capture-lite").or(capture.getByTestId("viz-capture-save"))).toBeVisible();
      await page.keyboard.press("Escape");
      await expect(capture).toBeHidden();
      await expect(full.getByTestId("viz-view")).toBeVisible();
      await expect(camera).toBeFocused();

      // The song's timelines page: the player makes way for it.
      await full.getByTestId("viz-info-toggle").click();
      await page.getByTestId("viz-timeline-make").click();
      await expect(page).toHaveURL(new RegExp(`/visualizer/timelines/new\\?track=${tracks[0].id}`));
      await expect(full).toBeHidden();
      const pause = bar.getByTestId("player-play-pause");
      if ((await pause.getAttribute("aria-label")) === "Pause") await pause.click();
    } finally {
      await page.request.delete(`${VIZ}/timelines/${timeline.id}`, { headers });
    }
  });
});
