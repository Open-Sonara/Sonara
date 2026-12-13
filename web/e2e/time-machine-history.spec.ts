import AxeBuilder from "@axe-core/playwright";
import { expect, test, type APIRequestContext, type Page } from "@playwright/test";
import { deleteUserAccount, findAlbum, login, unique } from "./helpers";

/**
 * Phase 41 (Sonara Time Machine), W2: a throwaway listener imports a small Spotify extended streaming history from
 * some years ago (two recordings of one album from the test library), then finds the most played one among their
 * forgotten favorites, follows the artist page's "Your history" link to the artist's journey, opens a playlist's
 * earlier versions from the playlist page, and builds and saves a Historical Rewind of that year. Every page is checked
 * with axe. The listener, and with them everything the spec made (history, playlist, saved report, migration), is
 * deleted at the end. Nothing here contacts anything outside the stack.
 */

const TAGS = ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"];

interface Track {
  id: string;
  title: string;
  duration_ms: number;
  artists: { id: string; name: string }[];
  album: { id: string; title: string } | null;
}

interface Job {
  id: string;
  state: string;
}

async function csrf(page: Page): Promise<string> {
  return (await page.context().cookies()).find((c) => c.name === "sonara_csrf")?.value ?? "";
}

async function axe(page: Page) {
  await page.waitForTimeout(300);
  const result = await new AxeBuilder({ page }).withTags(TAGS).include('[data-testid="timemachine-shell"]').analyze();
  expect(result.violations.filter((v) => v.impact === "serious" || v.impact === "critical").map((v) => `${v.id}: ${v.help}`)).toEqual([]);
}

async function waitForJob(request: APIRequestContext, id: string, states: string[], timeoutMs = 180_000): Promise<Job> {
  const deadline = Date.now() + timeoutMs;
  let job: Job | null = null;
  while (Date.now() < deadline) {
    job = (await (await request.get(`/api/v1/migration/jobs/${id}`)).json()) as Job;
    if (states.includes(job.state)) return job;
    if (job.state === "failed" || job.state === "cancelled") break;
    await new Promise((resolve) => setTimeout(resolve, 1000));
  }
  throw new Error(`The history import ended up ${job?.state ?? "unknown"}, not ${states.join(" or ")}.`);
}

/** Spotify's extended streaming history: `ts` is when each play ended. */
function streamingHistory(plays: { track: Track; ended: Date }[]): string {
  return JSON.stringify(
    plays.map(({ track, ended }) => ({
      ts: ended.toISOString().replace(/\.\d{3}Z$/, "Z"),
      platform: "E2E",
      ms_played: track.duration_ms > 0 ? track.duration_ms : 180_000,
      master_metadata_track_name: track.title,
      master_metadata_album_artist_name: track.artists[0]?.name ?? null,
      master_metadata_album_album_name: track.album?.title ?? null,
      spotify_track_uri: null,
      episode_name: null,
      episode_show_name: null,
      spotify_episode_uri: null,
      reason_start: "trackdone",
      reason_end: "trackdone",
      shuffle: false,
      skipped: null,
      offline: false,
      incognito_mode: false,
    })),
  );
}

test.describe("Sonara Time Machine: listening history", () => {
  test("forgotten favorites, an artist's journey, a playlist's earlier versions and a saved Historical Rewind", async ({ page, browser, baseURL }) => {
    test.setTimeout(480_000);
    await login(page);
    const adminHeaders = { "X-CSRF-Token": await csrf(page) };
    const providers = (await (await page.request.get("/api/v1/migration/providers")).json()) as { items: { id: string; available: boolean }[] };
    test.skip(!providers.items.find((p) => p.id === "spotify_export")?.available, "Spotify exports can't be imported on this server.");
    const album = await findAlbum(page.request, 2);
    test.skip(!album, "Needs an album with two tracks. Set E2E_LIBRARY_PATH when running the setup project.");
    const tracks = ((await (await page.request.get(`/api/v1/tracks?album_id=${album!.id}&sort=title&limit=100`)).json()) as { items: Track[] }).items.filter((t) => t.artists.length > 0);
    test.skip(tracks.length < 2, "Needs two tracks with an artist on one album.");
    const [favorite, other] = tracks;
    const artist = favorite.artists[0];
    const roles = ((await (await page.request.get("/api/v1/roles")).json()) as { items: { code: string; permissions: string[] }[] }).items;
    const needs = ["library.stream", "playlists.create", "migration.use", "vault.use"];
    const role = roles.find((r) => r.code === "user" && needs.every((p) => r.permissions.includes(p)));
    test.skip(!role, "Needs the standard user role with streaming, playlists, Migration and Vault.");

    // A fresh listener, so their history is only what this test imports.
    const username = unique("tmhistory");
    const password = "e2e time machine history passphrase";
    const created = await page.request.post("/api/v1/users", { data: { username, password, display_name: "History Listener", roles: [role!.code] }, headers: adminHeaders });
    expect(created.ok(), await created.text()).toBeTruthy();
    const listener = (await created.json()) as { id: string };
    const context = await browser.newContext({ baseURL, viewport: { width: 1280, height: 900 } });
    const p = await context.newPage();

    try {
      await login(p, username, password);
      const headers = { "X-CSRF-Token": await csrf(p) };

      // Five years ago: the favorite twelve times from March to June, the other four times in April.
      const year = new Date().getUTCFullYear() - 5;
      const plays = [
        ...Array.from({ length: 12 }, (_, i) => ({ track: favorite, ended: new Date(Date.UTC(year, 2 + Math.floor(i / 3), 3 + (i % 3) * 7, 20, 0, 0)) })),
        ...Array.from({ length: 4 }, (_, i) => ({ track: other, ended: new Date(Date.UTC(year, 3, 10 + i, 21, 0, 0)) })),
      ];
      const uploaded = await p.request.post("/api/v1/migration/uploads", {
        multipart: { file: { name: `Streaming_History_Audio_${year}_0.json`, mimeType: "application/json", buffer: Buffer.from(streamingHistory(plays)) } },
        headers,
      });
      expect(uploaded.status(), await uploaded.text()).toBe(201);
      const upload = (await uploaded.json()) as { id: string };
      const source = await p.request.post("/api/v1/migration/sources", { data: { adapter: "spotify_export", name: unique("E2E Spotify history"), upload_ids: [upload.id] }, headers });
      expect(source.status(), await source.text()).toBe(201);
      const sourceId = ((await source.json()) as { id: string }).id;
      const plan = await p.request.post("/api/v1/migration/plans", { data: { source_id: sourceId, categories: { history: { enabled: true } } }, headers });
      expect(plan.status(), await plan.text()).toBe(201);
      const planId = ((await plan.json()) as { id: string }).id;
      const jobResponse = await p.request.post("/api/v1/migration/jobs", { data: { plan_id: planId, kind: "import" }, headers });
      expect(jobResponse.ok(), await jobResponse.text()).toBeTruthy();
      const jobId = ((await jobResponse.json()) as Job).id;
      await waitForJob(p.request, jobId, ["ready"]);
      const preview = (await (await p.request.get(`/api/v1/migration/jobs/${jobId}/preview`)).json()) as { fingerprint: string };
      const approved = await p.request.post(`/api/v1/migration/jobs/${jobId}/approve`, { data: { preview_fingerprint: preview.fingerprint }, headers });
      expect(approved.status(), await approved.text()).toBe(202);
      await waitForJob(p.request, jobId, ["completed", "completed_with_errors"]);

      // Sonara works the list out from the imported history (during the request for a small history, or in a job).
      await expect
        .poll(async () => ((await (await p.request.get("/api/v1/timemachine/forgotten-favorites")).json()) as { total?: number }).total ?? 0, { timeout: 120_000, intervals: [1000, 2000, 5000] })
        .toBeGreaterThan(0);

      // Forgotten favorites: the favorite, with its evidence, and never "you forgot".
      await p.goto("/time-machine/forgotten");
      const forgotten = p.getByTestId("timemachine-forgotten");
      await expect(forgotten.getByRole("heading", { level: 2, name: "Forgotten favorites" })).toBeVisible();
      await expect(forgotten.getByRole("list", { name: "Forgotten favorites", exact: true })).toContainText(favorite.title);
      await expect(forgotten.getByTestId("timemachine-forgotten-evidence").first()).toContainText(/Played \d+ times/);
      await expect(forgotten).not.toContainText(/you forgot/i);
      await axe(p);

      // The artist page links to their journey.
      await p.goto(`/artists/${artist.id}`);
      await p.getByTestId("artist-your-history").click();
      await expect(p).toHaveURL(new RegExp(`/time-machine/artists/${artist.id}$`));
      const journey = p.getByTestId("timemachine-journey");
      await expect(journey.getByRole("heading", { level: 2, name: `Your history with ${artist.name}` })).toBeVisible();
      await expect(journey.getByTestId("timemachine-journey-chart")).toBeVisible();
      await expect(journey.getByTestId("timemachine-journey-peak")).toBeVisible();
      await expect(journey.getByTestId("timemachine-journey-top")).toContainText(favorite.title);
      await axe(p);

      // A playlist with one change has one earlier version, opened from the playlist's History tab.
      const made = await p.request.post("/api/v1/playlists", { data: { name: unique("E2E then"), track_ids: [favorite.id] }, headers });
      expect(made.status(), await made.text()).toBe(201);
      const playlistId = ((await made.json()) as { id: string }).id;
      const added = await p.request.post(`/api/v1/playlists/${playlistId}/tracks`, { data: { track_ids: [other.id] }, headers });
      expect(added.ok(), await added.text()).toBeTruthy();
      await p.goto(`/playlists/${playlistId}`);
      await p.getByRole("tab", { name: "History" }).click();
      await p.getByTestId("playlist-earlier-versions").click();
      await expect(p).toHaveURL(new RegExp(`/time-machine/playlists/${playlistId}$`));
      const history = p.getByTestId("timemachine-playlist-history");
      await expect(history.getByText("Sonara keeps playlist versions from 1.12.0 on", { exact: false })).toBeVisible();
      await expect(history.getByRole("slider")).toBeVisible();
      // the newest earlier version is shown first: the favorite alone, before the other was added
      const version = history.getByTestId("timemachine-playlist-version");
      await expect(version.getByTestId("track-row")).toHaveCount(1);
      await expect(version.getByTestId("track-row").first()).toHaveAttribute("aria-label", new RegExp(`^${favorite.title.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")} by `));
      await expect(history.getByTestId("timemachine-playlist-restore-link")).toHaveAttribute("href", /\/vault\/revisions\?/);
      await axe(p);

      // Historical Rewind of that year, saved under a name, opens from the saved list.
      await p.goto("/time-machine/rewind");
      const rewind = p.getByTestId("timemachine-rewind");
      const picker = rewind.getByTestId("timemachine-period-picker");
      await picker.getByLabel("Year", { exact: true }).fill(String(year));
      await rewind.getByTestId("timemachine-rewind-generate").click();
      await expect(rewind.getByTestId("timemachine-rewind-report")).toBeVisible({ timeout: 120_000 });
      await axe(p);
      const label = unique("E2E then");
      await rewind.getByTestId("timemachine-rewind-label").fill(label);
      await rewind.getByTestId("timemachine-rewind-save").click();
      const saved = rewind.getByTestId("timemachine-rewind-saved");
      await expect(saved).toContainText(label, { timeout: 60_000 });
      await saved.getByRole("link", { name: label }).click();
      await expect(p).toHaveURL(/\/time-machine\/rewind\/[0-9a-f-]{36}$/);
      await expect(p.getByTestId("timemachine-rewind-saved-report")).toBeVisible();
      await axe(p);
    } finally {
      await context.close();
      await deleteUserAccount(page.request, listener.id, adminHeaders);
    }
  });
});
