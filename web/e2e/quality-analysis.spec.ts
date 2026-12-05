import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page, type Route } from "@playwright/test";
import { login, waitForLibrary } from "./helpers";

/**
 * Phase 36 (Sonara Quality), QA: Audio Health, Suspected Transcodes, Corrupted Recordings, the Analysis Queue and the
 * track page's technical part. Audio Health, the queue and the technical part use the stack's real data (an analysis
 * runs for real when the stack has FFmpeg). The stack has no transcoded or damaged files, so those two lists are
 * mocked with page.route, and so is the spectrogram's rendering job (it needs the worker and FFmpeg). Nothing depends
 * on other specs; the only thing written is an analysis of one file.
 */

const TAGS = ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"];
// A 1×1 PNG, standing in for a rendered spectrogram.
const PNG = Buffer.from("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNkYAAAAAYAAjCB0C8AAAAASUVORK5CYII=", "base64");

async function noSeriousViolations(page: Page, include: string) {
  await page.waitForTimeout(300);
  const result = await new AxeBuilder({ page }).withTags(TAGS).include(include).analyze();
  const blocking = result.violations.filter((v) => v.impact === "serious" || v.impact === "critical");
  expect(blocking.map((v) => `${v.id}: ${v.help}`)).toEqual([]);
}

interface Technical {
  track_id: string;
  ffmpeg: boolean;
  files: { audio_file_id: string; primary: boolean; status: string }[];
}

async function firstTrack(page: Page): Promise<{ id: string; title: string } | null> {
  await waitForLibrary(page.request, 1);
  const tracks = (await (await page.request.get("/api/v1/tracks?limit=1")).json()) as { items: { id: string; title: string }[] };
  return tracks.items[0] ?? null;
}

function job(id: string, overrides: Record<string, unknown> = {}) {
  return {
    id,
    kind: "spectrogram",
    state: "queued",
    step: null,
    waiting_for: null,
    track_id: null,
    audio_file_id: null,
    candidate_id: null,
    created_by_id: null,
    progress: null,
    params: {},
    result: {},
    error: null,
    attempts: 0,
    next_attempt_at: null,
    expires_at: null,
    created_at: "2026-12-04T10:00:00Z",
    started_at: null,
    finished_at: null,
    updated_at: "2026-12-04T10:00:00Z",
    ...overrides,
  };
}

const FILE = {
  audio_file_id: "0193a2b4-0000-7000-8000-00000000qa01",
  track_id: "0193a2b4-0000-7000-8000-00000000qa02",
  title: "Mocked recording",
  artist: "Mocked artist",
  codec: "flac",
  container: "flac",
  sample_rate_hz: 44100,
  bit_depth: 16,
  bitrate_kbps: 880,
  primary: true,
  file_status: "present",
};

test.describe("Sonara Quality: analysis", () => {
  test.beforeEach(async ({ page }) => {
    await login(page);
  });

  test("the Quality center lists QA's pages, and Audio health keeps unreadable files apart from damaged ones", async ({ page }) => {
    await page.goto("/quality");
    const nav = page.getByRole("navigation", { name: "Quality" });
    for (const name of ["Audio health", "Suspected transcodes", "Corrupted recordings", "Analysis queue"]) await expect(nav.getByRole("link", { name })).toBeVisible();
    await nav.getByRole("link", { name: "Audio health" }).click();
    await expect(page).toHaveURL(/\/quality\/health$/);
    await expect(page.getByRole("heading", { level: 2, name: "Audio health" })).toBeVisible();
    const integrity = page.getByTestId("health-integrity");
    await expect(integrity.getByText("Damaged")).toBeVisible();
    await expect(integrity.getByText("Couldn’t be read")).toBeVisible();
    await expect(page.getByTestId("health-scans")).toContainText("Scheduled analysis");
    await noSeriousViolations(page, '[data-testid="audio-health"]');

    const health = await page.request.get("/api/v1/quality/health");
    expect(health.status()).toBe(200);
    const body = (await health.json()) as { integrity: Record<string, number>; analysis: Record<string, number> };
    expect(Object.keys(body.integrity).sort()).toEqual(["failed", "ok", "unavailable", "unknown", "warnings"]);
  });

  test("the Analysis queue shows the waiting files and jobs", async ({ page }) => {
    await page.goto("/quality/analysis");
    await expect(page.getByRole("heading", { level: 2, name: "Analysis queue" })).toBeVisible();
    await expect(page.getByTestId("queue-counts")).toContainText("Awaiting analysis");
    await expect(page.getByTestId("queue-jobs")).toBeVisible();
    await noSeriousViolations(page, '[data-testid="analysis-queue"]');
  });

  test("a track's technical part shows its facts with provenance, and analyses the file", async ({ page }) => {
    const track = await firstTrack(page);
    test.skip(track === null, "Needs a track on the stack.");
    const technical = (await (await page.request.get(`/api/v1/tracks/${track!.id}/quality/technical`)).json()) as Technical;
    await page.goto(`/tracks/${track!.id}`);
    const section = page.getByTestId("track-quality");
    await expect(section.getByRole("heading", { level: 3, name: "Technical quality" })).toBeVisible();
    const facts = section.getByTestId("technical-facts").first();
    await expect(facts).toContainText("Sample rate");
    await expect(facts).toContainText(/\((measured|claimed|estimated)\)/);
    await expect(section.getByTestId("technical-integrity").first()).toBeVisible();
    await noSeriousViolations(page, '[data-testid="track-quality"]');

    test.skip(!technical.ffmpeg, "The stack has no FFmpeg, so nothing can be analysed.");
    const file = technical.files[0];
    await section.getByRole("button", { name: /^Analyze( again)?$/ }).first().click();
    await expect(page.getByText("Analysis started")).toBeVisible();
    await expect
      .poll(async () => ((await (await page.request.get(`/api/v1/audio-files/${file.audio_file_id}/analysis`)).json()) as { status: string; current: boolean }).status, { timeout: 120_000 })
      .toMatch(/^(ok|failed|deferred)$/);
    await page.reload();
    await expect(section.getByTestId("technical-file").first()).not.toContainText("Not analyzed yet");
  });

  test("the spectrogram is drawn by a job, shown with its summary in words, and zooms", async ({ page }) => {
    const track = await firstTrack(page);
    test.skip(track === null, "Needs a track on the stack.");
    const technical = (await (await page.request.get(`/api/v1/tracks/${track!.id}/quality/technical`)).json()) as Technical;
    test.skip(!technical.ffmpeg || technical.files.length === 0, "The stack has no FFmpeg (the button isn't offered without it).");
    const requested: string[] = [];
    await page.route("**/api/v1/audio-files/*/spectrogram*", (route: Route) => {
      const url = new URL(route.request().url());
      requested.push(url.search);
      if (requested.length === 1) return route.fulfill({ status: 202, json: { job: job("e2e-spectrogram") } });
      return route.fulfill({ status: 200, contentType: "image/png", body: PNG });
    });
    await page.route("**/api/v1/quality/jobs/e2e-spectrogram", (route: Route) => route.fulfill({ json: job("e2e-spectrogram", { state: "completed", result: { key: "k", ready: true } }) }));
    await page.goto(`/tracks/${track!.id}`);
    const section = page.getByTestId("track-quality");
    await section.getByRole("button", { name: "Show spectrogram" }).first().click();
    const image = section.getByTestId("spectrogram-image");
    await expect(image).toBeVisible();
    await expect(image).toHaveAttribute("alt", /^Spectrogram of .*Time runs left to right/);
    await section.getByRole("button", { name: "Zoom in" }).click();
    await expect(section.getByTestId("spectrogram-range")).not.toContainText("Whole file");
    await expect.poll(() => requested.some((q) => q.includes("start_ms="))).toBe(true);
    await noSeriousViolations(page, '[data-testid="spectrogram"]');
  });

  test("Suspected transcodes spells out the uncertainty, and managers can record a verdict", async ({ page }) => {
    let saved: unknown = null;
    await page.route("**/api/v1/quality/suspected-transcodes*", (route: Route) =>
      route.fulfill({
        json: {
          items: [
            {
              ...FILE,
              authenticity: {
                verdict: "likely_lossy_origin",
                analysis_verdict: "likely_lossy_origin",
                confidence: 0.82,
                signals: [{ code: "lossy_cutoff", value: 16000, weight: 0.8, message: "The content stops sharply at 16.0 kHz (a drop of 40 dB within 1 kHz)." }],
                override: null,
              },
              analyzed_at: "2026-12-04T10:00:00Z",
              effective_bit_depth: 16,
              cutoff_hz: 16000,
              current: true,
            },
          ],
          next_cursor: null,
        },
      }),
    );
    await page.route(`**/api/v1/audio-files/${FILE.audio_file_id}/authenticity`, (route: Route) => {
      saved = route.request().postDataJSON();
      return route.fulfill({ json: {} });
    });
    await page.goto("/quality/suspected-transcodes");
    const row = page.getByTestId("suspected-row");
    await expect(row).toContainText("Strong transcoding indicators · 82%");
    await expect(row).toContainText("This is an estimate");
    await expect(row).toContainText("Lossy-style cutoff");
    await noSeriousViolations(page, '[data-testid="suspected-transcodes"]');
    await row.getByRole("button", { name: /^Set verdict/ }).click();
    const dialog = page.getByTestId("verdict-dialog");
    await expect(dialog).toContainText("recorded in history as evidence");
    await dialog.getByRole("button", { name: "Save verdict" }).click();
    await expect.poll(() => saved).toEqual({ verdict: "likely_lossy_origin", note: null });
  });

  test("Corrupted recordings lists damaged files with what's wrong, and verifies again", async ({ page }) => {
    let verified: unknown = null;
    await page.route("**/api/v1/quality/integrity-failures*", (route: Route) =>
      route.fulfill({
        json: {
          items: [
            {
              ...FILE,
              integrity_status: "failed",
              integrity_level: "full_decode",
              checked_at: "2026-12-04T10:00:00Z",
              check: {
                id: "c1",
                level: "full_decode",
                result: "failed",
                failure: "truncated",
                trigger: "manual",
                detail: "The audio ends at 1:12, but the header says 3:30.",
                decoder_messages: 1,
                measured_duration_ms: 72_000,
                header_duration_ms: 210_000,
                content_version: null,
                storage_check_id: null,
                job_id: null,
                checked_at: "2026-12-04T10:00:00Z",
              },
            },
          ],
          next_cursor: null,
        },
      }),
    );
    await page.route(`**/api/v1/tracks/${FILE.track_id}/quality/verify`, (route: Route) => {
      verified = route.request().postDataJSON();
      return route.fulfill({ status: 202, json: { job: job("e2e-verify", { kind: "verify" }) } });
    });
    await page.goto("/quality/corrupted");
    const row = page.getByTestId("corrupted-row");
    await expect(row).toContainText("Truncated");
    await expect(row).toContainText("Decoded 1:12, the header says 3:30");
    await expect(page.getByTestId("corrupted-recordings")).toContainText("Sonara never repairs or deletes these files");
    await noSeriousViolations(page, '[data-testid="corrupted-recordings"]');
    await row.getByRole("button", { name: /^Verify again/ }).click();
    await expect.poll(() => verified).toEqual({ level: "full_decode", audio_file_ids: [FILE.audio_file_id] });
  });
});
