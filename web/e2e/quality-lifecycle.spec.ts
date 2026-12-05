import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page, type Route } from "@playwright/test";
import { login, waitForLibrary } from "./helpers";

/**
 * Phase 36 (Sonara Quality), QL: the Backup Manager and restoring a previous file from a track page. The composed
 * stack has no upgrade history (that needs a provider, a worker and a backup location), so the backups, a track's
 * files and the rollback are answered with page.route; the track itself is real. Nothing is written to the server,
 * and nothing depends on what other specs leave behind. Runs at desktop and phone (360 px) widths, with axe.
 */

const TAGS = ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"];
const NOW = new Date().toISOString();
const DAY = 86_400_000;
const LOCATION = "01900000-0000-7000-8000-0000000b0001";
const OLD = "01900000-0000-7000-8000-0000000b0002";
const NEW = "01900000-0000-7000-8000-0000000b0003";
const PROTECTED = "01900000-0000-7000-8000-0000000b0004";
const EXPIRED = "01900000-0000-7000-8000-0000000b0005";
const ROLLBACK_JOB = "01900000-0000-7000-8000-0000000b0006";
const VERIFY_JOB = "01900000-0000-7000-8000-0000000b0007";
const OTHER_TRACK = "01900000-0000-7000-8000-0000000b0008";

async function noSeriousViolations(page: Page, include: string) {
  await page.waitForTimeout(300);
  const result = await new AxeBuilder({ page }).withTags(TAGS).include(include).analyze();
  const blocking = result.violations.filter((v) => v.impact === "serious" || v.impact === "critical");
  expect(blocking.map((v) => `${v.id}: ${v.help}`)).toEqual([]);
}

const json = (route: Route, body: unknown, status = 200) => route.fulfill({ status, json: body });

function backup(id: string, trackId: string, title: string, over: Record<string, unknown> = {}) {
  return {
    id, audio_file_id: OLD, track_id: trackId, track_title: title, replacement_audio_file_id: NEW, location_id: LOCATION, location_name: "Backup disk",
    state: "verified", protection: "protected", protected: true, retain_until: new Date(Date.now() + 80 * DAY).toISOString(), reason: "upgrade",
    policy: { retention: "90d", days: 90 }, size_bytes: 8_400_000, source_sha256: "ab", backup_sha256: "ab", verified_at: NOW, verify_ok: true, same_device: false,
    original_tier: null, original_quality: { codec: "mp3", bitrate_kbps: 320, lossless: false }, created_at: NOW, updated_at: NOW, restored_at: null, deleted_at: null,
    created_by_id: null, job_id: null, reachable: true, ...over,
  };
}

function job(id: string, kind: string, over: Record<string, unknown> = {}) {
  return {
    id, kind, state: "queued", step: null, waiting_for: null, track_id: null, audio_file_id: null, candidate_id: null, created_by_id: null, progress: null,
    params: {}, result: {}, error: null, attempts: 0, next_attempt_at: null, expires_at: null, created_at: NOW, started_at: null, finished_at: null, updated_at: NOW,
    ...over,
  };
}

function asset(id: string, trackId: string, over: Record<string, unknown> = {}) {
  return {
    id, track_id: trackId, status: "present", status_detail: null, preferred: false, primary: false, superseded_by_id: null, codec: "flac", container: "flac",
    bitrate_kbps: 910, sample_rate_hz: 44100, bit_depth: 16, channels: 2, duration_ms: 214_000, size_bytes: 24_300_000, lossless: true, integrity_status: "ok",
    integrity_level: "full_decode", integrity_checked_at: NOW, authenticity: null, source: null, summary: {}, library_root: { id: LOCATION, name: "Music", read_only: false },
    acquired_at: NOW, created_at: NOW, copies: [], backups: [], ...over,
  };
}

for (const width of [1280, 360]) {
  test.describe(`Quality backups and restores (${width}px)`, () => {
    test.use({ viewport: { width, height: width === 360 ? 780 : 900 } });

    test.beforeEach(async ({ page }) => {
      await login(page);
    });

    test("the Backup Manager lists backups, checks one, and leaves a protected one to administrators", async ({ page }) => {
      const verified: string[] = [];
      const deleted: string[] = [];
      await page.route(/\/api\/v1\/quality\/backups(\/[^?]*)?(\?.*)?$/, async (route) => {
        const url = new URL(route.request().url());
        const method = route.request().method();
        if (url.pathname.endsWith("/quality/backups/summary")) {
          return json(route, { states: { verified: 1, expired: 1 }, used_bytes: 16_800_000, quota_bytes: null, configured: true, maintenance_enabled: true, automatic_cleanup: false, cleanup_confirm_over: 20 });
        }
        if (url.pathname.endsWith("/verify") && method === "POST") {
          verified.push(url.pathname.split("/").at(-2) ?? "");
          return json(route, { job: job(VERIFY_JOB, "backup_verify") }, 202);
        }
        if (method === "DELETE") {
          expect(url.searchParams.get("confirm")).toBe("true");
          deleted.push(url.pathname.split("/").at(-1) ?? "");
          return route.fulfill({ status: 204 });
        }
        if (url.pathname.endsWith("/quality/backups") && method === "GET") {
          const items = [
            backup(PROTECTED, OTHER_TRACK, "Night Drive"),
            backup(EXPIRED, OTHER_TRACK, "Morning Light", { state: "expired", protected: false, protection: "standard", retain_until: new Date(Date.now() - 3 * DAY).toISOString() }),
          ].filter((b) => !deleted.includes(b.id));
          return json(route, { items, next_cursor: null });
        }
        return route.fallback();
      });

      await page.goto("/quality");
      const nav = page.getByRole("navigation", { name: "Quality" });
      await expect(nav).toBeVisible();
      await nav.getByRole("link", { name: "Backup manager" }).click();
      await expect(page).toHaveURL(/\/quality\/backups$/);
      const manager = page.getByTestId("backup-manager");
      await expect(manager.getByRole("heading", { level: 2, name: "Backup manager" })).toBeVisible();
      await expect(page.getByTestId("backup-summary")).toContainText("1 verified · 1 expired");

      const rows = manager.getByTestId("backup-row");
      await expect(rows).toHaveCount(2);
      const kept = rows.filter({ hasText: "Night Drive" });
      await expect(kept).toContainText("Protected until");
      // Within its retention only an administrator may delete a protected backup (the server checks system.manage);
      // these tests sign in as the administrator, so the button stays available and no reason is shown.
      await expect(kept.getByRole("button", { name: "Delete" })).toBeEnabled();
      await expect(kept).not.toContainText("only an administrator can delete it now");
      await noSeriousViolations(page, '[data-testid="quality-shell"]');

      await kept.getByRole("button", { name: "Check now" }).click();
      await expect.poll(() => verified).toEqual([PROTECTED]);

      const expired = rows.filter({ hasText: "Morning Light" });
      await expect(expired).toContainText("Expired");
      await expired.getByRole("button", { name: "Delete" }).click();
      const dialog = page.getByRole("alertdialog");
      await expect(dialog).toContainText("can’t be restored afterwards");
      await dialog.getByRole("button", { name: "Delete backup" }).click();
      await expect.poll(() => deleted).toEqual([EXPIRED]);
      await expect(rows).toHaveCount(1);
    });

    test("a track page restores a previous file from its backup after showing what changes", async ({ page }) => {
      await waitForLibrary(page.request, 1);
      const tracks = (await (await page.request.get("/api/v1/tracks?limit=1")).json()) as { items: { id: string; title: string }[] };
      test.skip(tracks.items.length === 0, "Needs a track on the stack.");
      const track = tracks.items[0];
      let rolledBack: Record<string, unknown> | null = null;
      const previous = asset(OLD, track.id, {
        status: "retired", status_detail: "Replaced by a better file.", superseded_by_id: NEW, codec: "mp3", container: "mp3", bitrate_kbps: 320, bit_depth: null,
        lossless: false, size_bytes: 8_400_000, backups: [backup(PROTECTED, track.id, track.title)],
      });
      await page.route(new RegExp(`/api/v1/tracks/${track.id}/audio-files(\\?.*)?$`), (route) =>
        json(route, {
          track_id: track.id, preferred_audio_file_id: null, primary_audio_file_id: NEW,
          items: [asset(NEW, track.id, { primary: true }), previous],
          active_jobs: rolledBack ? [job(ROLLBACK_JOB, "rollback", { state: "running", step: "restoring", track_id: track.id, audio_file_id: OLD })] : [],
        }),
      );
      await page.route(new RegExp(`/api/v1/tracks/${track.id}/quality/rollback-preview(\\?.*)?$`), (route) => {
        const url = new URL(route.request().url());
        expect(url.searchParams.get("backup_id")).toBe(PROTECTED);
        return json(route, {
          track_id: track.id, restore_audio_file_id: OLD, current_audio_file_id: NEW, backup_id: PROTECTED, backup_state: "verified", reachable: true,
          needs_restore: true, already_preferred: false, busy_job_id: null, before: { codec: "flac", lossless: true, bit_depth: 16, sample_rate_hz: 44100 },
          after: { codec: "mp3", bitrate_kbps: 320, lossless: false },
        });
      });
      await page.route(new RegExp(`/api/v1/tracks/${track.id}/quality/rollback$`), (route) => {
        rolledBack = route.request().postDataJSON() as Record<string, unknown>;
        return json(route, { job: job(ROLLBACK_JOB, "rollback", { track_id: track.id, audio_file_id: OLD }) }, 202);
      });

      await page.goto(`/tracks/${track.id}`);
      const section = page.getByTestId("track-quality");
      await expect(section.getByRole("heading", { level: 3, name: "Assets and backups" })).toBeVisible();
      const files = section.getByTestId("quality-asset");
      await expect(files).toHaveCount(2);
      await expect(files.first()).toContainText("Playing now");
      const old = files.filter({ hasText: "Previous file" });
      await expect(old).toContainText("Replaced by a better file.");
      await expect(old).toContainText("Verified");
      await noSeriousViolations(page, '[data-testid="track-quality"]');

      await old.getByRole("button", { name: "Restore this file" }).click();
      const dialog = page.getByTestId("rollback-dialog");
      await expect(dialog.getByTestId("rollback-preview")).toContainText("MP3 · 320 kbps");
      await noSeriousViolations(page, '[data-testid="rollback-dialog"]');
      await dialog.getByTestId("rollback-confirm").click();
      await expect.poll(() => rolledBack).toEqual({ backup_id: PROTECTED, audio_file_id: OLD, retire_current: false });
      await expect(section.getByTestId("lifecycle-job")).toBeVisible();
      await expect(section.getByRole("button", { name: "Restore this file" })).toHaveCount(0);
    });
  });
}
