import { expect, test, type Page, type Route } from "@playwright/test";
import { login } from "./helpers";

/**
 * Phase 23: "Identify a song" with the microphone. The test stack has no AudD or ACRCloud keys, so the listening
 * endpoints are answered here, and Chromium records from its fake microphone (a tone) without a permission prompt.
 */
test.use({
  launchOptions: { args: ["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream"] },
  permissions: ["microphone"],
});

const json = (route: Route, body: unknown, status = 200) => route.fulfill({ status, contentType: "application/json", body: JSON.stringify(body) });

const AVAILABLE = { available: true, reason: null, services: ["AudD"] };

function match(over: Record<string, unknown> = {}) {
  return {
    key: "audd:1",
    provider: "audd",
    providers: ["audd"],
    score: 0.9,
    method: "fingerprint",
    recording_id: null,
    track_id: null,
    title: "E2E Heard Song",
    artist: "E2E Heard Artist",
    album: "E2E Heard Album",
    duration_s: 201,
    link: "https://lis.tn/e2e-heard",
    isrc: null,
    release_year: 2021,
    library_track: null,
    ...over,
  };
}

/** Answers GET/POST /recognition/listen; returns what was uploaded. */
async function mockListening(page: Page, result: (() => unknown) | null) {
  const uploads: { contentType: string; body: string }[] = [];
  await page.route("**/api/v1/recognition/listen", async (route) => {
    if (route.request().method() === "GET") return json(route, AVAILABLE);
    uploads.push({ contentType: route.request().headers()["content-type"] ?? "", body: route.request().postDataBuffer()?.toString("latin1") ?? "" });
    return result ? json(route, result()) : json(route, { status: "no_match", matches: [], providers: ["audd"], error: null });
  });
  return uploads;
}

/** The state of every microphone track the page opened ("live" or "ended"). */
function micTracks(page: Page): Promise<string[]> {
  return page.evaluate(() => ((window as unknown as { __micTracks?: MediaStreamTrack[] }).__micTracks ?? []).map((t) => t.readyState));
}

async function openIdentify(page: Page) {
  await page.getByRole("button", { name: "Identify a song" }).click();
  const dialog = page.getByRole("dialog", { name: "Identify a song" });
  await expect(dialog).toBeVisible();
  return dialog;
}

test.describe("identify a song with the microphone", () => {
  test.beforeEach(async ({ page }) => {
    // Keeps a reference to every microphone track, so the tests can check that recording really stops.
    await page.addInitScript(() => {
      const devices = navigator.mediaDevices;
      if (!devices?.getUserMedia) return;
      const original = devices.getUserMedia.bind(devices);
      const seen: MediaStreamTrack[] = [];
      (window as unknown as { __micTracks: MediaStreamTrack[] }).__micTracks = seen;
      devices.getUserMedia = async (constraints) => {
        const stream = await original(constraints);
        seen.push(...stream.getTracks());
        return stream;
      };
    });
    await login(page);
  });
  test.afterEach(async ({ page }) => {
    await page.unrouteAll({ behavior: "ignoreErrors" });
  });

  test("records about ten seconds after the click, then offers the library's copy to play or open", async ({ page }) => {
    const tracks = (await (await page.request.get("/api/v1/tracks?limit=1&sort=title")).json()) as { items: { id: string; title: string }[] };
    test.skip(tracks.items.length === 0, "Needs a track in the library.");
    const track = (await (await page.request.get(`/api/v1/tracks/${tracks.items[0].id}`)).json()) as { id: string; title: string };
    const uploads = await mockListening(page, () => ({ status: "matched", matches: [match({ title: track.title, library_track: track, link: null })], providers: ["audd"], error: null }));

    const dialog = await openIdentify(page);
    await expect(dialog.getByTestId("listen-explanation")).toHaveText(/about 10 seconds .* to AudD .* isn’t kept/);
    // The microphone is asked for only when the button is pressed.
    expect(await micTracks(page)).toEqual([]);
    await dialog.getByTestId("listen-start").click();
    const recording = dialog.getByTestId("listen-recording");
    await expect(recording).toContainText("Listening…");
    expect(await micTracks(page)).toEqual(["live"]);
    await expect(recording.getByRole("meter", { name: "Microphone level" })).toBeVisible();
    await expect(dialog.getByTestId("listen-countdown")).toContainText("s left");
    expect(uploads).toHaveLength(0);

    // After the recording, the upload is one multipart "audio" file.
    const result = dialog.getByTestId("listen-result");
    await expect(result).toBeVisible({ timeout: 25_000 });
    expect(await micTracks(page)).toEqual(["ended"]);
    expect(uploads).toHaveLength(1);
    expect(uploads[0].contentType).toMatch(/^multipart\/form-data/);
    expect(uploads[0].body).toMatch(/name="audio"; filename="recording\.(webm|m4a|ogg)"/);
    const row = result.getByTestId("listen-match");
    await expect(row).toContainText(track.title);
    await expect(row).toContainText("Found by AudD · In your library");
    await expect(row.getByRole("button", { name: `Play ${track.title}` })).toBeVisible();
    await expect(row.getByRole("link", { name: "Go to track" })).toHaveAttribute("href", `/tracks/${track.id}`);
    await expect(row.getByRole("button", { name: /Add .* to your wishlist/ })).toHaveCount(0);
  });

  test("a song that isn't in the library can go on the wishlist or be opened on AudD", async ({ page }) => {
    await mockListening(page, () => ({ status: "matched", matches: [match()], providers: ["audd"], error: null }));
    let wished: unknown = null;
    await page.route("**/api/v1/me/wishlist", (route) => {
      if (route.request().method() !== "POST") return route.fallback();
      wished = route.request().postDataJSON();
      const now = new Date().toISOString();
      return json(route, { id: "00000000-0000-4000-8000-0000000000ee", title: "E2E Heard Song", artists: ["E2E Heard Artist"], album: "E2E Heard Album", duration_ms: null, status: "interested", origin: "manual", source_url: null, message: null, note: null, download_job_id: null, recording: null, track: null, related_track_id: null, created_at: now, resolved_at: null }, 201);
    });

    const dialog = await openIdentify(page);
    await dialog.getByTestId("listen-start").click();
    const row = dialog.getByTestId("listen-match");
    await expect(row).toBeVisible({ timeout: 25_000 });
    await expect(row).toContainText("E2E Heard Artist · E2E Heard Album · 2021");
    const audd = row.getByRole("link", { name: "Open on AudD" });
    await expect(audd).toHaveAttribute("href", "https://lis.tn/e2e-heard");
    await expect(audd).toHaveAttribute("target", "_blank");
    await expect(audd).toHaveAttribute("rel", /noopener/);
    await row.getByRole("button", { name: "Add E2E Heard Song to your wishlist" }).click();
    await expect.poll(() => wished).toEqual({ title: "E2E Heard Song", artists: ["E2E Heard Artist"], album: "E2E Heard Album" });
    await expect(row.getByRole("link", { name: "On your wishlist" })).toHaveAttribute("href", "/wishlist");
  });

  test("Cancel stops without sending anything; no match says so honestly", async ({ page }) => {
    const uploads = await mockListening(page, null);
    const dialog = await openIdentify(page);
    await dialog.getByTestId("listen-start").click();
    await expect(dialog.getByTestId("listen-recording")).toBeVisible();
    await dialog.getByRole("button", { name: "Cancel" }).click();
    await expect(dialog.getByTestId("listen-start")).toBeVisible();
    await expect.poll(() => micTracks(page)).toEqual(["ended"]);
    await page.waitForTimeout(500);
    expect(uploads).toHaveLength(0);

    await dialog.getByTestId("listen-start").click();
    const none = dialog.getByTestId("listen-no-match");
    await expect(none).toBeVisible({ timeout: 25_000 });
    await expect(none).toContainText("Couldn’t identify it");
    expect(uploads).toHaveLength(1);
    expect(await micTracks(page)).toEqual(["ended", "ended"]);
    await none.getByRole("button", { name: "Try again" }).click();
    await expect(dialog.getByTestId("listen-start")).toBeVisible();
  });

  test("a recognition module's match is named after the module and links to the song's page", async ({ page }) => {
    await page.route("**/api/v1/recognition/listen", (route) => {
      if (route.request().method() === "GET") return json(route, { available: true, reason: null, services: ["Shazam", "AudD"] });
      return json(route, {
        status: "matched",
        matches: [match({ key: "module:shazam:1", provider: "module:shazam", providers: ["module:shazam"], link: "https://www.shazam.com/track/123/e2e-heard-song" })],
        providers: ["module:shazam"],
        error: null,
      });
    });
    const dialog = await openIdentify(page);
    await expect(dialog.getByTestId("listen-explanation")).toContainText("Shazam and AudD");
    await dialog.getByTestId("listen-start").click();
    const row = dialog.getByTestId("listen-match");
    await expect(row).toBeVisible({ timeout: 25_000 });
    await expect(row).toContainText("Found by Shazam");
    await expect(row.getByRole("link", { name: "Open on Shazam" })).toHaveAttribute("href", "https://www.shazam.com/track/123/e2e-heard-song");
  });

  test("the server's limits and refusals are explained", async ({ page }) => {
    let answer: { status: number; body: unknown; headers?: Record<string, string> } = {
      status: 429,
      body: { error: { code: "rate_limited", message: "Too many requests." } },
      headers: { "Retry-After": "900" },
    };
    await page.route("**/api/v1/recognition/listen", (route) => {
      if (route.request().method() === "GET") return json(route, AVAILABLE);
      return route.fulfill({ status: answer.status, contentType: "application/json", headers: answer.headers, body: JSON.stringify(answer.body) });
    });
    const dialog = await openIdentify(page);
    await dialog.getByTestId("listen-start").click();
    await expect(dialog.getByTestId("listen-problem")).toHaveText("You’ve reached the limit of 30 songs an hour. Try again in 15 minutes.", { timeout: 25_000 });

    answer = { status: 422, body: { error: { code: "validation_error", message: "Invalid input.", details: { fields: { audio: ["the recording is empty"] } } } } };
    await dialog.getByRole("button", { name: "Try again" }).click();
    await dialog.getByTestId("listen-start").click();
    await expect(dialog.getByTestId("listen-problem")).toHaveText("The recording couldn’t be used: the recording is empty. Try again.", { timeout: 25_000 });
  });

  test("closing the dialog while listening stops the microphone and sends nothing", async ({ page }) => {
    const uploads = await mockListening(page, null);
    const dialog = await openIdentify(page);
    await dialog.getByTestId("listen-start").click();
    await expect(dialog.getByTestId("listen-recording")).toBeVisible();
    await page.keyboard.press("Escape");
    await expect(dialog).toBeHidden();
    await expect.poll(() => micTracks(page)).toEqual(["ended"]);
    await page.waitForTimeout(500);
    expect(uploads).toHaveLength(0);
  });

  test("on a phone, the microphone sits next to search in the top bar", async ({ page }) => {
    await page.setViewportSize({ width: 390, height: 844 });
    await page.route("**/api/v1/recognition/listen", (route) => json(route, { available: false, reason: "Recognizing what the microphone hears is turned off.", services: [] }));
    const dialog = await openIdentify(page);
    await expect(dialog.getByTestId("listen-unavailable")).toHaveText("Recognizing what the microphone hears is turned off.");
    await expect(dialog.getByTestId("listen-start")).toHaveCount(0);
  });
});
