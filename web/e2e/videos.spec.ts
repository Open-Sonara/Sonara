import { expect, test, type Page, type Route } from "@playwright/test";
import { findAlbum, login } from "./helpers";

/**
 * Phase 16: music videos. Video links are answered here, and YouTube is never loaded: the privacy-enhanced
 * embed host is stubbed with an empty page.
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

    // Linking: only YouTube addresses are accepted.
    const add = page.getByTestId("add-video");
    await add.getByLabel("YouTube link").fill("https://example.com/video");
    await expect(add).toContainText("Paste a youtube.com or youtu.be link.");
    await add.getByLabel("YouTube link").fill("https://www.youtube.com/watch?v=abcdefghij3");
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

  test("the player offers the video for the playing track, pauses the audio while it plays, and goes back", async ({ page }) => {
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
    await expect(page.getByTestId("video-stage")).toBeVisible();
    await expect(bar.getByTestId("player-play-pause")).toHaveAttribute("aria-label", "Play");
    await expect(toggle).toHaveAttribute("aria-pressed", "true");
    await toggle.click();
    await expect(page.getByTestId("video-stage")).toHaveCount(0);
    await expect(bar.getByTestId("player-play-pause")).toHaveAttribute("aria-label", "Pause");
    await bar.getByTestId("player-play-pause").click();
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
