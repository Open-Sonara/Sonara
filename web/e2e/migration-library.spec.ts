import { expect, test, type APIRequestContext, type Page } from "@playwright/test";
import { ADMIN, login, unique } from "./helpers";

/**
 * Phase 38 (Sonara Migration), library data and file formats: a playlist-file source with an M3U playlist (order and an
 * intentional duplicate), a spreadsheet export whose columns Sonara doesn't recognize (corrected through the column
 * preview) and a Navidrome smart playlist with one rule Sonara can't express. The preview counts the entries and lists
 * the smart playlist as waiting for a decision; the run creates the playlists with every entry in its place (tracks the
 * library doesn't have are kept as empty slots). Everything is created through the API with names of its own, so
 * nothing another spec left behind matters, and put away in `afterAll` even when the test fails: a job left waiting is
 * cancelled, its open review skipped, the playlists and uploads deleted, the plan archived and the source
 * disconnected. The job itself stays in the migration history (there's no way to delete one). Nothing here contacts
 * another service.
 */

async function csrf(page: Page): Promise<string> {
  return (await page.context().cookies()).find((c) => c.name === "sonara_csrf")?.value ?? "";
}

/** What this spec made, for `afterAll`. */
const made = { uploads: [] as string[], sources: [] as string[], plans: [] as string[], jobs: [] as string[], playlistNames: [] as string[] };

const ACTIVE = ["queued", "running", "pausing", "paused", "waiting", "ready", "cancelling", "rolling_back"];

async function putAway(api: APIRequestContext, headers: Record<string, string>) {
  for (const id of made.jobs) {
    let job = (await (await api.get(`/api/v1/migration/jobs/${id}`)).json()) as { state?: string };
    if (job.state && ACTIVE.includes(job.state) && job.state !== "cancelling" && job.state !== "rolling_back") await api.post(`/api/v1/migration/jobs/${id}/cancel`, { headers });
    for (let attempt = 0; attempt < 30 && job.state && ACTIVE.includes(job.state); attempt++) {
      await new Promise((resolve) => setTimeout(resolve, 1000));
      job = (await (await api.get(`/api/v1/migration/jobs/${id}`)).json()) as { state?: string };
    }
    const reviews = await api.get(`/api/v1/migration/jobs/${id}/reviews?limit=200`);
    const ids = reviews.ok() ? ((await reviews.json()) as { items: { id: string; state: string }[] }).items.filter((r) => r.state === "open" || r.state === "deferred").map((r) => r.id) : [];
    if (ids.length > 0) await api.post("/api/v1/migration/reviews/resolve", { data: { ids, action: "skip" }, headers });
  }
  if (made.playlistNames.length > 0) {
    const listing = (await (await api.get("/api/v1/playlists")).json()) as { playlists: { id: string; name: string; is_owner: boolean }[] };
    for (const p of listing.playlists.filter((p) => p.is_owner && made.playlistNames.includes(p.name))) await api.delete(`/api/v1/playlists/${p.id}`, { headers });
  }
  for (const id of made.uploads) await api.delete(`/api/v1/migration/uploads/${id}`, { headers });
  for (const id of made.plans) await api.delete(`/api/v1/migration/plans/${id}`, { headers });
  for (const id of made.sources) await api.delete(`/api/v1/migration/sources/${id}`, { headers });
}

test.afterAll(async ({ playwright }, testInfo) => {
  const baseURL = testInfo.project.use.baseURL;
  if (!baseURL || Object.values(made).every((ids) => ids.length === 0)) return;
  const api = await playwright.request.newContext({ baseURL });
  try {
    const login = await api.post("/api/v1/auth/login", { data: { username: ADMIN.username, password: ADMIN.password } });
    expect(login.ok(), "signing in to clean up").toBeTruthy();
    const { csrf_token: token } = (await login.json()) as { csrf_token: string };
    await putAway(api, { "X-CSRF-Token": token });
  } finally {
    await api.dispose();
  }
});

interface Upload {
  id: string;
  state: string;
}

interface Job {
  id: string;
  state: string;
}

interface PlaylistSummary {
  id: string;
  name: string;
  entry_count: number;
}

async function upload(page: Page, name: string, body: string, headers: Record<string, string>): Promise<Upload> {
  const response = await page.request.post("/api/v1/migration/uploads", { multipart: { file: { name, mimeType: "application/octet-stream", buffer: Buffer.from(body) } }, headers });
  expect(response.status(), await response.text()).toBe(201);
  const created = (await response.json()) as Upload;
  made.uploads.push(created.id);
  return created;
}

async function waitForJob(request: APIRequestContext, id: string, states: string[], timeoutMs = 120_000): Promise<Job> {
  const deadline = Date.now() + timeoutMs;
  let job: Job | null = null;
  while (Date.now() < deadline) {
    job = (await (await request.get(`/api/v1/migration/jobs/${id}`)).json()) as Job;
    if (states.includes(job.state)) return job;
    if (job.state === "failed" || job.state === "cancelled") break;
    await new Promise((resolve) => setTimeout(resolve, 1000));
  }
  throw new Error(`The migration ended up ${job?.state ?? "unknown"}, not ${states.join(" or ")}.`);
}

test.describe("Sonara Migration: playlists and smart playlists from files", () => {
  test.beforeEach(async ({ page }) => {
    await login(page);
  });

  test("corrects spreadsheet columns, previews smart playlist rules and imports playlists in order", async ({ page }) => {
    const providers = (await (await page.request.get("/api/v1/migration/providers")).json()) as { items: { id: string; available: boolean }[] };
    test.skip(!providers.items.find((p) => p.id === "files")?.available, "Playlist files can't be imported on this server.");
    const headers = { "X-CSRF-Token": await csrf(page) };
    const name = unique("E2E road trip");
    const sheet = unique("E2E sheet");
    const smart = unique("E2E live");
    const m3u = ["#EXTM3U", `#PLAYLIST:${name}`, "#EXTINF:200,E2E Artist - First Song", "/music/e2e/first.flac", "#EXTINF:180,E2E Artist - Second Song", "/music/e2e/second.flac", "#EXTINF:200,E2E Artist - First Song", "/music/e2e/first.flac"].join("\n");
    const csv = ["Kappale,Esittäjä,Soittolista", `Third Song,E2E Artist,${sheet}`, `Fourth Song,E2E Artist,${sheet}`].join("\n");
    made.playlistNames.push(name, sheet, smart);
    const nsp = JSON.stringify({ name: smart, all: [{ is: { loved: true } }, { contains: { comment: "live" } }], sort: "-playCount", limit: 25 });

    const files = [await upload(page, "trip.m3u8", m3u, headers), await upload(page, "sheet.csv", csv, headers), await upload(page, "live.nsp", nsp, headers)];
    const created = await page.request.post("/api/v1/migration/sources", { data: { adapter: "files", name: unique("E2E files"), upload_ids: files.map((f) => f.id) }, headers });
    expect(created.status(), await created.text()).toBe(201);
    const source = (await created.json()) as { id: string; settings: Record<string, unknown> };
    made.sources.push(source.id);

    // The column preview: Finnish headers aren't recognized, so the title column has to be chosen.
    let columns = (await (await page.request.get(`/api/v1/migration/sources/${source.id}/columns`)).json()) as { files: { upload_id: string; missing_title: boolean; headers: string[] }[] };
    expect(columns.files).toHaveLength(1);
    expect(columns.files[0].missing_title).toBe(true);
    expect(columns.files[0].headers).toEqual(["Kappale", "Esittäjä", "Soittolista"]);
    const settings = { ...source.settings, csv_columns: { [files[1].id]: { title: "Kappale", artist: "Esittäjä", playlist: "Soittolista" } } };
    const patched = await page.request.patch(`/api/v1/migration/sources/${source.id}`, { data: { settings }, headers });
    expect(patched.ok(), await patched.text()).toBeTruthy();
    columns = (await (await page.request.get(`/api/v1/migration/sources/${source.id}/columns`)).json()) as typeof columns;
    expect(columns.files[0].missing_title).toBe(false);

    const plan = await page.request.post("/api/v1/migration/plans", { data: { source_id: source.id, categories: { playlists: { enabled: true }, smart_playlists: { enabled: true } } }, headers });
    expect(plan.status(), await plan.text()).toBe(201);
    const planId = ((await plan.json()) as { id: string }).id;
    made.plans.push(planId);
    const jobResponse = await page.request.post("/api/v1/migration/jobs", { data: { plan_id: planId, kind: "import" }, headers });
    expect(jobResponse.ok(), await jobResponse.text()).toBeTruthy();
    const jobId = ((await jobResponse.json()) as Job).id;
    made.jobs.push(jobId);
    await waitForJob(page.request, jobId, ["ready"]);

    // The preview: entries counted with the duplicate, the smart playlist waiting for a decision (nothing written yet).
    const preview = (await (await page.request.get(`/api/v1/migration/jobs/${jobId}/preview`)).json()) as {
      fingerprint: string;
      preview: { categories: Record<string, { records: number | null; details: Record<string, unknown> }> };
    };
    expect(preview.preview.categories.playlists.details.entries).toBe(5);
    const rows = preview.preview.categories.smart_playlists.details.compatibility as { name: string; outcome: string; translated: number; untranslated: string[] }[];
    const live = rows.find((r) => r.name === smart);
    expect(live?.outcome).toBe("review");
    expect(live?.translated).toBe(1);
    expect(live?.untranslated.length).toBe(1);

    const approved = await page.request.post(`/api/v1/migration/jobs/${jobId}/approve`, { data: { preview_fingerprint: preview.fingerprint }, headers });
    expect(approved.status(), await approved.text()).toBe(202);
    await waitForJob(page.request, jobId, ["completed", "completed_with_errors"]);

    const listing = (await (await page.request.get("/api/v1/playlists")).json()) as { playlists: PlaylistSummary[] };
    const trip = listing.playlists.find((p) => p.name === name);
    const fromSheet = listing.playlists.find((p) => p.name === sheet);
    expect(trip?.entry_count).toBe(3); // the duplicate kept
    expect(fromSheet?.entry_count).toBe(2);
    expect(listing.playlists.find((p) => p.name === smart)).toBeUndefined(); // waits for the decision

    const entries = (await (await page.request.get(`/api/v1/playlists/${trip?.id}/entries`)).json()) as { items: { unavailable_title?: string | null; track?: { title: string } | null }[] };
    expect(entries.items.map((e) => e.track?.title ?? e.unavailable_title)).toEqual(["First Song", "Second Song", "First Song"]);
  });
});
