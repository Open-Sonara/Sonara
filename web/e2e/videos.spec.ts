import { readFileSync } from "node:fs";
import path from "node:path";
import { expect, test, type Page, type Route } from "@playwright/test";
import { findAlbum, login } from "./helpers";

/**
 * Phase 16: music videos. Video links are answered here, and YouTube is never loaded: the privacy-enhanced
 * embed host is stubbed with an empty page. Phase 32: a small generated WebM (e2e/fixtures/handoff.webm, 30 s of a
 * test pattern with silent Opus sound) stands in for a local video, so the song's handoff to it really plays.
 */

const json = (route: Route, body: unknown, status = 200) => route.fulfill({ status, contentType: "application/json", body: JSON.stringify(body) });

function link(id: string, status: "confirmed" | "suggested", over: object = {}) {
  return {
    video: {
      id,
      title: `E2E video ${id}`,
      artist: "E2E Artist",
      kind: "official",
      source: "youtube",
      official: true,
      channel: "E2E Artist",
      duration_ms: 200_000,
      thumbnail_artwork_id: null,
      thumbnail_url: null,
      local_copy: false,
      playback: { type: "youtube", embed_url: `https://www.youtube.com/embed/abcdefghij${id}`, watch_url: `https://www.youtube.com/watch?v=abcdefghij${id}` },
    },
    status,
    confidence: status === "confirmed" ? 0.95 : 0.7,
    same_recording: true,
    sync_offset_ms: 0,
    is_default: status === "confirmed",
    decided_at: null,
    ...over,
  };
}

/** Answers range requests for a file like the server's video stream does. */
function serveRange(route: Route, body: Buffer, contentType: string) {
  const match = route.request().headers()["range"]?.match(/bytes=(\d+)-(\d*)/);
  if (!match) return route.fulfill({ status: 200, contentType, headers: { "Accept-Ranges": "bytes" }, body });
  const start = Number(match[1]);
  const end = match[2] ? Math.min(Number(match[2]), body.length - 1) : body.length - 1;
  return route.fulfill({
    status: 206,
    contentType,
    headers: { "Accept-Ranges": "bytes", "Content-Range": `bytes ${start}-${end}/${body.length}` },
    body: body.subarray(start, end + 1),
  });
}

async function stubYouTube(page: Page) {
  const loaded: string[] = [];
  await page.route(/^https:\/\/(www\.)?(youtube\.com|youtube-nocookie\.com|youtu\.be)\//, (route) => {
    loaded.push(route.request().url());
    return route.fulfill({ status: 200, contentType: "text/html", body: "<!doctype html><title>stub</title>" });
  });
  return loaded;
}

test.describe("music videos", () => {
  test.beforeEach(async ({ page }) => {
    await login(page);
  });
  // Route handlers still in flight when a test ends (now-playing polls) must not fail the next test.
  test.afterEach(async ({ page }) => {
    await page.unrouteAll({ behavior: "ignoreErrors" });
  });

  test("a track's videos: suggestions to decide on, linking a YouTube video, and playing it in the privacy-enhanced player", async ({ page }) => {
    const album = await findAlbum(page.request, 1);
    test.skip(!album, "Needs an album.");
    const frames = await stubYouTube(page);
    let items = [link("1", "confirmed"), link("2", "suggested", { same_recording: false })];
    let patched: unknown = null;
    let added: unknown = null;
    await page.route(/\/api\/v1\/tracks\/[^/]+\/videos(\?.*)?$/, (route) => {
      if (route.request().method() === "POST") {
        added = route.request().postDataJSON();
        items = [...items, link("3", "confirmed", { video: { ...link("3", "confirmed").video, kind: "lyric" } })];
        return json(route, { items }, 201);
      }
      return json(route, { items, kinds: ["official", "lyric"] });
    });
    await page.route(/\/api\/v1\/tracks\/[^/]+\/videos\/2$/, (route) => {
      patched = route.request().postDataJSON();
      items = [items[0], { ...items[1], status: "confirmed" }];
      return json(route, { items });
    });
    await page.goto(`/albums/${album!.id}`);
    const row = page.getByTestId("track-row").first();
    const title = ((await row.getAttribute("aria-label")) ?? "").split(" by ")[0];
    await row.getByRole("button", { name: `More actions for ${title}` }).click();
    await page.getByRole("menuitem", { name: "Videos…" }).click();
    const panel = page.getByTestId("track-videos");
    await expect(panel.getByTestId("video-link")).toHaveCount(2);
    await expect(panel.getByTestId("video-link").nth(0)).toContainText("Official");
    await expect(panel.getByTestId("video-link").nth(1)).toContainText("Suggested · 70%");
    await expect(panel.getByTestId("video-link").nth(1)).toContainText("a different version");
    await panel.getByRole("button", { name: "Confirm “E2E video 2”" }).click();
    await expect.poll(() => patched).toEqual({ status: "confirmed" });

    // Linking: YouTube, Vimeo and Dailymotion addresses are accepted.
    const add = page.getByTestId("add-video");
    await add.getByLabel("Video link").fill("https://example.com/video");
    await expect(add).toContainText("Paste a YouTube, Vimeo (vimeo.com/…) or Dailymotion");
    await add.getByLabel("Video link").fill("https://vimeo.com/76979871");
    await expect(add).toContainText("Vimeo video");
    await add.getByLabel("Video link").fill("https://www.youtube.com/watch?v=abcdefghij3");
    await add.getByRole("button", { name: "Link" }).click();
    await expect(page.getByText("Video linked.")).toBeVisible();
    expect(added).toEqual({ url: "https://www.youtube.com/watch?v=abcdefghij3", kind: "official" });

    // Playing it opens the stage with YouTube's privacy-enhanced embed (stubbed here).
    await panel.getByRole("button", { name: "Play the video “E2E video 1”" }).click();
    await page.keyboard.press("Escape");
    const stage = page.getByTestId("video-stage");
    await expect(stage).toBeVisible();
    const src = await stage.getByTestId("video-youtube").getAttribute("src");
    expect(new URL(src!).hostname).toBe("www.youtube-nocookie.com");
    expect(src).toContain("/embed/abcdefghij1");
    expect(frames.every((u) => new URL(u).hostname === "www.youtube-nocookie.com")).toBe(true);
    await stage.getByRole("button", { name: "Theater mode (T)" }).click();
    await expect(stage.getByRole("button", { name: "Leave theater mode (T)" })).toHaveAttribute("aria-pressed", "true");
    await stage.getByTestId("video-close").click();
    await expect(stage).toHaveCount(0);
  });

  test("the player offers the video for the playing track; the song plays on while the video loads, and goes on when it's closed", async ({ page }) => {
    const album = await findAlbum(page.request, 2);
    test.skip(!album, "Needs an album with two tracks.");
    await stubYouTube(page);
    await page.route(/\/api\/v1\/tracks\/[^/]+\/videos(\?.*)?$/, (route) => json(route, { items: [link("9", "confirmed", { sync_offset_ms: 1500 })], kinds: ["official"] }));
    await page.route("**/api/v1/me/now-playing", async (route) => {
      const response = await route.fetch();
      const body = (await response.json()) as { music_video: { available: boolean } };
      return json(route, { ...body, music_video: { available: true } });
    });
    await page.goto(`/albums/${album!.id}`);
    await page.getByTestId("collection-play").click();
    const bar = page.getByTestId("player-bar");
    await expect(bar.getByTestId("player-play-pause")).toHaveAttribute("aria-label", "Pause");
    const toggle = bar.getByTestId("video-toggle");
    await expect(toggle).toHaveAttribute("aria-label", "Watch the music video");
    await toggle.click();
    const stage = page.getByTestId("video-stage");
    await expect(stage).toBeVisible();
    // Phase 32: YouTube starts muted while the song keeps playing (the stub never plays, so it never takes over).
    expect(new URL((await stage.getByTestId("video-youtube").getAttribute("src"))!).searchParams.get("mute")).toBe("1");
    await expect(stage).toHaveAttribute("data-handoff", "loading");
    await expect(stage.getByTestId("video-handoff-status")).toHaveText("Syncing with the song…");
    await expect(bar.getByTestId("player-play-pause")).toHaveAttribute("aria-label", "Pause");
    await expect(toggle).toHaveAttribute("aria-pressed", "true");
    await toggle.click();
    await expect(stage).toHaveCount(0);
    await expect(bar.getByTestId("player-play-pause")).toHaveAttribute("aria-label", "Pause");
    await bar.getByTestId("player-play-pause").click();
  });

  test("a local video takes over from the playing song without a pause, follows the player's controls, and hands back", async ({ page }) => {
    const album = await findAlbum(page.request, 2);
    test.skip(!album, "Needs an album with two tracks.");
    const vid = "00000000-0000-4000-8000-0000000000e2";
    const body = readFileSync(path.join(test.info().project.testDir, "fixtures", "handoff.webm"));
    const local = link("e2", "confirmed", {
      video: {
        ...link("e2", "confirmed").video,
        id: vid,
        source: "local",
        local_copy: true,
        duration_ms: 30_000,
        playback: { type: "file", stream_url: `/api/v1/videos/${vid}/stream`, direct: true, qualities: [], width: 64, height: 36 },
        captions: [],
      },
    });
    await page.route(/\/api\/v1\/tracks\/[^/]+\/videos(\?.*)?$/, (route) => json(route, { items: [local], kinds: ["official"] }));
    await page.route("**/api/v1/me/now-playing", async (route) => {
      const response = await route.fetch();
      const now = (await response.json()) as { music_video: { available: boolean } };
      return json(route, { ...now, music_video: { available: true } });
    });
    await page.route(`**/api/v1/videos/${vid}/stream**`, (route) => serveRange(route, body, "video/webm"));
    // What happens, in order: the video starting to play, the song's <audio> pausing (with the video's time then).
    await page.addInitScript(() => {
      const log: { what: string; at: number; videoTime: number | null }[] = [];
      (window as unknown as { __handoff: typeof log }).__handoff = log;
      const videoTime = () => document.querySelector<HTMLVideoElement>("[data-testid=video-file]")?.currentTime ?? null;
      document.addEventListener("playing", (e) => e.target instanceof HTMLVideoElement && log.push({ what: "video-playing", at: performance.now(), videoTime: videoTime() }), true);
      document.addEventListener("pause", (e) => e.target instanceof HTMLAudioElement && log.push({ what: "song-paused", at: performance.now(), videoTime: videoTime() }), true);
    });

    await page.goto(`/albums/${album!.id}`);
    await page.getByTestId("collection-play").click();
    const bar = page.getByTestId("player-bar");
    const playPause = bar.getByTestId("player-play-pause");
    await expect(playPause).toHaveAttribute("aria-label", "Pause");
    await expect.poll(() => page.evaluate(() => Array.from(document.querySelectorAll("audio")).some((a) => !a.paused && a.currentTime > 0.5))).toBe(true);
    // The play button must never say "Play" from here until the song is back.
    await page.evaluate(() => {
      const labels: string[] = [];
      (window as unknown as { __labels: string[] }).__labels = labels;
      const bar = document.querySelector("[data-testid=player-bar]")!;
      const read = () => labels.push(bar.querySelector("[data-testid=player-play-pause]")?.getAttribute("aria-label") ?? "none");
      new MutationObserver(read).observe(bar, { subtree: true, childList: true, attributes: true, attributeFilter: ["aria-label"] });
    });
    const labels = () => page.evaluate(() => (window as unknown as { __labels: string[] }).__labels);

    await bar.getByTestId("video-toggle").click();
    const stage = page.getByTestId("video-stage");
    const video = stage.getByTestId("video-file");
    await expect(video).toBeAttached();
    await expect(stage).toHaveAttribute("data-handoff", "video", { timeout: 20_000 });
    // The song's decks are paused now, the video plays with its sound on, and the song paused only after the video played.
    expect(await page.evaluate(() => Array.from(document.querySelectorAll("audio")).every((a) => a.paused))).toBe(true);
    expect(await video.evaluate((v: HTMLVideoElement) => ({ paused: v.paused, muted: v.muted }))).toEqual({ paused: false, muted: false });
    const log = await page.evaluate(() => (window as unknown as { __handoff: { what: string; at: number; videoTime: number | null }[] }).__handoff);
    const played = log.find((e) => e.what === "video-playing");
    const paused = log.find((e) => e.what === "song-paused");
    expect(played).toBeTruthy();
    expect(paused).toBeTruthy();
    expect(paused!.at).toBeGreaterThan(played!.at);
    expect(paused!.videoTime!).toBeGreaterThan(played!.videoTime! + 0.05);
    expect(await labels()).not.toContain("Play");
    await expect(playPause).toHaveAttribute("aria-label", "Pause");

    // The player's time follows the video (the same recording, no offset).
    const seek = bar.getByRole("slider", { name: "Seek" });
    await expect
      .poll(async () => Math.abs(Number(await seek.getAttribute("aria-valuenow")) - (await video.evaluate((v: HTMLVideoElement) => v.currentTime))))
      .toBeLessThan(1.5);

    // Pause and play in the player control the video.
    await playPause.click();
    await expect.poll(() => video.evaluate((v: HTMLVideoElement) => v.paused)).toBe(true);
    expect(await page.evaluate(() => Array.from(document.querySelectorAll("audio")).every((a) => a.paused))).toBe(true);
    await playPause.click();
    await expect.poll(() => video.evaluate((v: HTMLVideoElement) => v.paused)).toBe(false);
    await page.evaluate(() => ((window as unknown as { __labels: string[] }).__labels.length = 0));

    // Back to audio: the song comes back at the video's moment and the video goes, without a pause.
    const at = await video.evaluate((v: HTMLVideoElement) => v.currentTime);
    await stage.getByTestId("video-close").click();
    await expect(stage).toHaveCount(0, { timeout: 10_000 });
    const playing = await page.evaluate(() => Array.from(document.querySelectorAll("audio")).filter((a) => !a.paused).map((a) => a.currentTime));
    expect(playing).toHaveLength(1);
    expect(playing[0]).toBeGreaterThan(at - 0.5);
    expect(playing[0]).toBeLessThan(at + 5);
    expect(await labels()).not.toContain("Play");
    await expect(playPause).toHaveAttribute("aria-label", "Pause");
    await playPause.click();
  });

  test("a Vimeo video plays in Vimeo's own player, starting where the audio was (#t=)", async ({ page }) => {
    const album = await findAlbum(page.request, 1);
    test.skip(!album, "Needs an album.");
    const frames: string[] = [];
    await page.route(/^https:\/\/player\.vimeo\.com\//, (route) => {
      frames.push(route.request().url());
      return route.fulfill({ status: 200, contentType: "text/html", body: "<!doctype html><title>stub</title>" });
    });
    const vimeo = link("21", "confirmed", {
      sync_offset_ms: 4000,
      video: { ...link("21", "confirmed").video, source: "vimeo", playback: { type: "vimeo", embed_url: "https://player.vimeo.com/video/76979871?dnt=1", watch_url: "https://vimeo.com/76979871" } },
    });
    await page.route(/\/api\/v1\/tracks\/[^/]+\/videos(\?.*)?$/, (route) => json(route, { items: [vimeo], kinds: ["official"] }));
    await page.route("**/api/v1/me/now-playing", async (route) => {
      const response = await route.fetch();
      const body = (await response.json()) as { music_video: { available: boolean } };
      return json(route, { ...body, music_video: { available: true } });
    });
    await page.goto(`/albums/${album!.id}`);
    await page.getByTestId("collection-play").click();
    const bar = page.getByTestId("player-bar");
    await expect(bar.getByTestId("player-play-pause")).toHaveAttribute("aria-label", "Pause");
    await bar.getByTestId("video-toggle").click();
    const stage = page.getByTestId("video-stage");
    const frame = stage.getByTestId("video-embed");
    await expect(frame).toHaveAttribute("data-source", "vimeo");
    const src = new URL((await frame.getAttribute("src"))!);
    expect(src.origin).toBe("https://player.vimeo.com");
    expect(src.pathname).toBe("/video/76979871");
    expect(src.searchParams.get("dnt")).toBe("1");
    expect(src.searchParams.get("autoplay")).toBe("1");
    // Same recording with a 4 s offset: the video starts at least 4 s in.
    expect(src.hash).toMatch(/^#t=\d+s$/);
    expect(Number(src.hash.match(/\d+/)![0])).toBeGreaterThanOrEqual(4);
    // Audio and video never play together.
    await expect(bar.getByTestId("player-play-pause")).toHaveAttribute("aria-label", "Play");
    expect(frames.every((u) => new URL(u).hostname === "player.vimeo.com")).toBe(true);
    await stage.getByTestId("video-close").click();
    await expect(stage).toHaveCount(0);
    await bar.getByTestId("player-play-pause").click();
  });

  test("a file video gets its caption tracks and a captions menu; a track's panel lists and adds captions", async ({ page }) => {
    const album = await findAlbum(page.request, 1);
    test.skip(!album, "Needs an album.");
    const vid = "00000000-0000-4000-8000-0000000000c1";
    let captions = [
      { id: "cap-en", language: "en", label: "English", source: "sidecar", url: `/api/v1/videos/${vid}/captions/cap-en.vtt` },
      { id: "cap-pt", language: "pt-BR", label: "Portuguese", source: "upload", url: `/api/v1/videos/${vid}/captions/cap-pt.vtt` },
    ];
    const file = () =>
      link("c1", "confirmed", {
        same_recording: false,
        video: {
          ...link("c1", "confirmed").video,
          id: vid,
          source: "upload",
          playback: { type: "file", stream_url: `/api/v1/videos/${vid}/stream`, direct: true, qualities: [], width: 1280, height: 720 },
          captions,
        },
      });
    await page.route(/\/api\/v1\/tracks\/[^/]+\/videos(\?.*)?$/, (route) => json(route, { items: [file()], kinds: ["official"] }));
    // The probe gets an answer; the <video> element's own request is left pending, so nothing tries to decode a fake file.
    await page.route(`**/api/v1/videos/${vid}/stream**`, (route) => {
      if (route.request().headers()["range"] === "bytes=0-0") return route.fulfill({ status: 206, contentType: "video/mp4", headers: { "Content-Range": "bytes 0-0/1000" }, body: "0" });
      return new Promise(() => undefined);
    });
    await page.route(/\/api\/v1\/videos\/[^/]+\/captions\/[^/]+\.vtt$/, (route) => route.fulfill({ status: 200, contentType: "text/vtt", body: "WEBVTT\n\n00:00.000 --> 00:05.000\nHello\n" }));
    let uploaded: string | null = null;
    await page.route(`**/api/v1/videos/${vid}/captions`, (route) => {
      if (route.request().method() !== "POST") return route.fallback();
      uploaded = route.request().postDataBuffer()?.toString("utf8") ?? "";
      const caption = { id: "cap-de", language: "de", label: "German", source: "upload", url: `/api/v1/videos/${vid}/captions/cap-de.vtt` };
      captions = [...captions, caption];
      return json(route, caption, 201);
    });

    await page.goto(`/albums/${album!.id}`);
    const row = page.getByTestId("track-row").first();
    const title = ((await row.getAttribute("aria-label")) ?? "").split(" by ")[0];
    await row.getByRole("button", { name: `More actions for ${title}` }).click();
    await page.getByRole("menuitem", { name: "Videos…" }).click();
    const panel = page.getByTestId("track-videos");
    const item = panel.getByTestId("video-link");
    await expect(item).toContainText("Uploaded");

    // The captions section: where each comes from; only uploads can be removed.
    const section = item.getByTestId("video-captions-panel");
    await section.locator("summary").click();
    const rows = section.getByTestId("video-caption");
    await expect(rows).toHaveCount(2);
    await expect(rows.nth(0)).toContainText("From a file next to the video");
    await expect(rows.nth(0)).toContainText("Its file decides");
    await expect(rows.nth(0).getByRole("button", { name: /Remove/ })).toHaveCount(0);
    await expect(rows.nth(1)).toContainText("Uploaded");
    await expect(rows.nth(1).getByRole("button", { name: "Remove the Portuguese captions" })).toBeVisible();
    await section.getByLabel("Language").fill("english");
    await section.getByTestId("caption-file").setInputFiles({ name: "song.de.vtt", mimeType: "text/vtt", buffer: Buffer.from("WEBVTT\n\n00:00.000 --> 00:01.000\nHallo\n") });
    await section.getByRole("button", { name: "Add captions" }).click();
    await expect(section).toContainText("Use a language code such as en or pt-BR.");
    await section.getByLabel("Language").fill("de");
    await section.getByRole("button", { name: "Add captions" }).click();
    await expect(page.getByText("Added the “German” captions.")).toBeVisible();
    expect(uploaded).toContain('name="file"; filename="song.de.vtt"');
    expect(uploaded).toContain('name="language"');

    // Playing it: a <track> per caption, and the captions menu.
    await panel.getByRole("button", { name: "Play the video “E2E video c1”" }).click();
    await page.keyboard.press("Escape");
    const stage = page.getByTestId("video-stage");
    const video = stage.getByTestId("video-file");
    await expect(video).toBeAttached();
    const tracks = video.locator("track");
    await expect(tracks).toHaveCount(3);
    await expect(tracks.nth(0)).toHaveAttribute("kind", "subtitles");
    await expect(tracks.nth(0)).toHaveAttribute("src", `/api/v1/videos/${vid}/captions/cap-en.vtt`);
    await expect(tracks.nth(0)).toHaveAttribute("srclang", "en");
    await expect(tracks.nth(0)).toHaveAttribute("label", "English");
    const menu = stage.getByRole("combobox", { name: "Captions" });
    await expect(menu).toHaveText(/Off/);
    await menu.click();
    await page.getByRole("option", { name: "Portuguese (pt-BR)" }).click();
    await expect(menu).toHaveText(/Portuguese/);
    await expect.poll(() => video.evaluate((v: HTMLVideoElement) => Array.from(v.textTracks).map((t) => `${t.language}:${t.mode}`))).toEqual(["en:disabled", "pt-BR:showing", "de:disabled"]);
    // The choice is remembered for this user on this device.
    const stored = await page.evaluate(() => Object.entries(localStorage).find(([k]) => k.startsWith("sonara.captions."))?.[1]);
    expect(stored).toBe("lang:pt-BR");
    await stage.getByTestId("video-close").click();
    await page.evaluate(() => Object.keys(localStorage).filter((k) => k.startsWith("sonara.captions.")).forEach((k) => localStorage.removeItem(k)));
  });

  test("Settings → Videos offers hardware acceleration with what this FFmpeg has", async ({ page }) => {
    const hardware = (await (await page.request.get("/api/v1/videos/hardware")).json()) as { ffmpeg: boolean; encoders: Record<string, boolean>; selected: string; last_problem: { message: string } | null };
    await page.goto("/settings/videos");
    const field = page.getByTestId("video-hardware");
    const select = field.getByRole("combobox", { name: "Hardware acceleration" });
    await expect(select).toBeVisible();
    await expect(field).toContainText("The GPU must be passed to the container");
    await select.click();
    await expect(page.getByRole("option", { name: /^None \(software, libx264\)$/ })).toBeVisible();
    for (const [value, label] of [
      ["nvenc", "NVIDIA NVENC"],
      ["qsv", "Intel Quick Sync"],
      ["vaapi", "VA-API"],
      ["videotoolbox", "Apple VideoToolbox"],
    ] as const) {
      const suffix = !hardware.ffmpeg ? " (no FFmpeg)" : hardware.encoders[value] ? "" : " (not in this FFmpeg)";
      await expect(page.getByRole("option", { name: `${label}${suffix}`, exact: true })).toBeVisible();
    }
    await page.keyboard.press("Escape");
    if (!hardware.ffmpeg) await expect(field.getByTestId("video-hardware-notice").first()).toContainText("FFmpeg isn’t installed");
    if (hardware.last_problem) await expect(field).toContainText(hardware.last_problem.message);
  });

  test("Settings → Videos shows your preferences and the server's storage honestly", async ({ page }) => {
    const summary = (await (await page.request.get("/api/v1/videos")).json()) as { ffmpeg_available: boolean; files: number };
    await page.goto("/settings/videos");
    await expect(page.getByTestId("video-preferences").getByRole("switch", { name: "Prefer video" })).toBeVisible();
    const storage = page.getByTestId("video-storage");
    await expect(storage).toContainText(summary.ffmpeg_available ? "FFmpeg: available" : "FFmpeg: not installed");
    await expect(storage).toContainText(`${summary.files.toLocaleString("en-US")} files`);
    await expect(storage.getByRole("meter", { name: "Video storage used" })).toBeVisible();
    await expect(page.getByTestId("video-server-settings")).toBeVisible();
  });
});
