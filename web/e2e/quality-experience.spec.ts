import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page } from "@playwright/test";
import { login } from "./helpers";

/**
 * Phase 36 (Sonara Quality), the experience: the Overview with its filters, a comparison (on a desktop and a 360 px
 * phone, with the keyboard) and a history export. The stack has no analysed audio, upgrades or backups to show, so
 * the Quality answers are mocked with page.route; the pages, filters, keyboard handling and the download are real.
 * Nothing is written, and the spec doesn't depend on any other.
 */

const TAGS = ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"];
const TRACK = "0193a2b4-0000-7000-8000-0000000000aa";

async function noSeriousViolations(page: Page, include: string) {
  await page.waitForTimeout(300);
  const result = await new AxeBuilder({ page }).withTags(TAGS).include(include).analyze();
  const blocking = result.violations.filter((v) => v.impact === "serious" || v.impact === "critical");
  expect(blocking.map((v) => `${v.id}: ${v.help}`)).toEqual([]);
}

const KEYS = ["analyzed", "awaiting_analysis", "preferred_compliance", "acceptable_compliance", "temporary_fallbacks", "suspected_transcodes", "integrity_failures", "available_upgrades", "active_upgrades", "backup_bytes", "estimated_savings_bytes"];

function overview(codec: string | null) {
  const metrics: Record<string, unknown> = Object.fromEntries(KEYS.map((k) => [k, { available: false, value: null, reason: "not_built", feature: "profiles" }]));
  metrics.analyzed = { available: true, value: codec ? 4 : 12, total: codec ? 5 : 20 };
  metrics.awaiting_analysis = { available: true, value: codec ? 1 : 8, total: codec ? 5 : 20, failed: 0 };
  metrics.estimated_savings_bytes = { available: false, value: null, reason: "not_built", feature: "optimization", estimated: true };
  return {
    metrics,
    filters: codec ? { codec } : {},
    parts: { analysis: true, integrity: false, spectrogram: false, profiles: false, evaluator: false, upgrades: false, lifecycle: false, backups: false, preference: false, optimization: false, streaming: true },
    recordings: codec ? 5 : 20,
    compliance: null,
    formats: [
      { codec: "flac", lossless: true, count: 5 },
      { codec: "mp3", lossless: false, count: 15 },
    ],
    options: { library_roots: [{ id: "r1", name: "Music" }], collections: [], locations: [], tier_kinds: [] },
  };
}

const fact = (value: unknown, provenance = "claimed") => ({ value, provenance, source: null, confidence: null });

function asset(id: string, codec: string, lossless: boolean, gain: number, lufs: number) {
  return {
    audio_file_id: id,
    track_id: TRACK,
    status: "present",
    primary: id === "a1",
    preferred: false,
    playable: true,
    identity: { title: "Mock Song", artists: ["Mock Artist"], album: "Mock Album", isrc: null, version_types: [], same_recording: true },
    mastering: id === "a1" ? { state: "reference", pinned: null } : { state: "different", basis: "quality_analysis", loudness_lu: 4, range_lu: 0.4, peak_db: 0.5, pinned: null },
    codec: { codec: fact(codec), codec_profile: fact(null), container: fact(codec), encoder: fact(null), lossless: fact(lossless), lossless_basis: null, verified_lossless: false },
    bitrate: { bitrate_kbps: fact(lossless ? 950 : 320), bitrate_mode: fact(null) },
    sample_rate: { sample_rate_hz: fact(44100) },
    bit_depth: { bit_depth: fact(lossless ? 16 : null), effective_bit_depth: fact(null) },
    channel_layout: { channels: fact(2), channel_layout: fact("stereo") },
    duration: { duration_ms: fact(201_000), leading_silence_ms: null },
    size: { size_bytes: fact(lossless ? 24_000_000 : 8_000_000, "measured") },
    provenance: { source: null, acquired_at: null, added_at: "2026-11-01T10:00:00Z", authenticity: fact(lossless ? "no_indicators" : "likely_lossy_origin", "measured"), analysis_current: true },
    integrity: { available: false, status: "unknown", level: null, checked_at: null },
    loudness: { integrated_lufs: fact(lufs, "measured"), loudness_range_lu: fact(6.1, "measured"), true_peak_dbtp: fact(-0.8, "measured"), source: "quality_analysis", level_lufs: lufs, gain_db: gain, sources: ["quality_analysis"] },
    spectrogram: { available: false, cutoff_hz: fact(lossless ? 21_800 : 16_000, "estimated"), summary: null },
    tier: { available: false, reason: "not_built" },
    storage: { copies: [{ kind: "library", state: "present", protected: false, provider_kind: "local", health: "healthy", playback_allowed: true, location_id: null, location: "Music" }] },
  };
}

const COMPARISON = {
  assets: [asset("a1", "flac", true, -4, -10), asset("a2", "mp3", false, 0, -14)],
  reference_audio_file_id: "a1",
  same_recording: true,
  track_ids: [TRACK],
  level_match_lufs: -14,
  level_match_source: "quality_analysis",
  playback: { available: true, reason: null },
  preference: { available: false, allowed: true },
  parts: {},
};

test.describe("Sonara Quality experience", () => {
  test.beforeEach(async ({ page }) => {
    await login(page);
    await page.route(/\/api\/v1\/quality\/jobs(\?.*)?$/, (route) => route.fulfill({ json: { items: [], next_cursor: null } }));
  });

  test("the Overview shows what's available, says what isn't, and filters by format", async ({ page }) => {
    const asked: string[] = [];
    await page.route(/\/api\/v1\/quality\/overview(\?.*)?$/, async (route) => {
      const url = new URL(route.request().url());
      asked.push(url.search);
      await route.fulfill({ json: overview(url.searchParams.get("codec")) });
    });
    await page.goto("/quality");
    await expect(page.getByTestId("metric-analyzed")).toHaveText("12");
    await expect(page.getByText("60 % of 20 recordings")).toBeVisible();
    await expect(page.getByTestId("metric-preferred_compliance")).toHaveText("Not available");
    await expect(page.getByText("Storage optimization isn’t available on this server yet.")).toBeVisible();
    await page.getByTestId("quality-formats").getByRole("button", { name: /FLAC/ }).click();
    await expect(page).toHaveURL(/\/quality\?codec=flac$/);
    await expect(page.getByTestId("metric-analyzed")).toHaveText("4");
    expect(asked).toContain("?codec=flac");
    await expect(page.getByText(/5 recordings match these filters/)).toBeVisible();
    await noSeriousViolations(page, '[data-testid="quality-shell"]');
    await page.getByRole("button", { name: "Clear filters" }).click();
    await expect(page).toHaveURL(/\/quality$/);
  });

  test("a comparison lists every dimension, switches with the keyboard and fits a phone", async ({ page }) => {
    await page.route(/\/api\/v1\/quality\/compare(\?.*)?$/, (route) => route.fulfill({ json: COMPARISON }));
    await page.goto(`/quality/compare?track=${TRACK}`);
    await expect(page.getByRole("heading", { name: "Compare assets" })).toBeVisible();
    await expect(page.getByText("Measurements don’t decide which version sounds better", { exact: false })).toBeVisible();
    const table = page.getByTestId("compare-table");
    await expect(table.getByRole("row")).toHaveCount(16);
    await expect(table.getByText("Possibly a different mastering")).toBeVisible();
    await expect(page.getByTestId("compare-level-note")).toContainText("integrated loudness (-14.0 LUFS");
    const radios = page.getByRole("radiogroup", { name: "Asset to hear" }).getByRole("radio");
    await radios.first().focus();
    await page.keyboard.press("ArrowRight");
    await expect(radios.nth(1)).toHaveAttribute("aria-checked", "true");
    await page.keyboard.press("1");
    await expect(radios.first()).toHaveAttribute("aria-checked", "true");
    await noSeriousViolations(page, '[data-testid="quality-compare"]');

    await page.setViewportSize({ width: 360, height: 740 });
    await expect(page.getByTestId("compare-table")).toHaveCount(0);
    await expect(page.getByTestId("compare-cards").getByRole("heading", { level: 3 })).toHaveCount(15);
    const overflow = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
    expect(overflow).toBeLessThanOrEqual(1);
    await noSeriousViolations(page, '[data-testid="quality-compare"]');
  });

  test("the history exports what the filters show as a download", async ({ page }) => {
    const entry = {
      id: "h1",
      created_at: "2026-12-01T10:00:00+00:00",
      action: "asset_replaced",
      outcome: "ok",
      verified: true,
      count: 1,
      track_id: TRACK,
      track_title: "Mock Song",
      artist_name: "Mock Artist",
      audio_file_id: "a1",
      actor: { kind: "you", id: null, name: null },
      origin: null,
      before: { codec: "mp3", bitrate_kbps: 320 },
      after: { codec: "flac", lossless: true, bit_depth: 16, sample_rate_hz: 44100 },
      details: {},
    };
    await page.route(/\/api\/v1\/quality\/history(\?.*)?$/, (route) => route.fulfill({ json: { items: [entry], next_cursor: null } }));
    let exported = "";
    await page.route(/\/api\/v1\/quality\/history\/export(\?.*)?$/, async (route) => {
      exported = new URL(route.request().url()).search;
      await route.fulfill({
        status: 200,
        headers: { "Content-Type": "text/csv; charset=utf-8", "Content-Disposition": 'attachment; filename="sonara-quality-history-20261201.csv"', "Cache-Control": "no-store" },
        body: "created_at,action\r\n2026-12-01T10:00:00+00:00,asset_replaced\r\n",
      });
    });
    await page.goto("/quality/history?group=upgrades");
    await expect(page.getByTestId("quality-history-entry")).toContainText("MP3 320 kbps → FLAC 16-bit / 44.1 kHz");
    await expect(page.getByTestId("quality-active-upgrades")).toContainText("No upgrade or rollback is running or waiting.");
    const download = page.waitForEvent("download");
    await page.getByRole("link", { name: "Export CSV" }).click();
    const file = await download;
    // A download navigation isn't always routed through page.route, so the real server may answer: check the request
    // the link made (and the file name either answer gives) rather than the mock's body.
    expect(file.suggestedFilename()).toMatch(/^sonara-quality-history-\d{8}\.csv$/);
    const asked = exported || new URL(file.url()).search;
    expect(asked).toContain("format=csv");
    expect(asked).toContain("action=asset_replaced");
    await noSeriousViolations(page, '[data-testid="quality-shell"]');
  });
});
