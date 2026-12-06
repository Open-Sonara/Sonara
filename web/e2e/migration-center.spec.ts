import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page, type Route } from "@playwright/test";
import { login } from "./helpers";

/**
 * Phase 38 (Sonara Migration, the Migration center): the wizard from an upload to the results, the review queue, an
 * administrator's account mapping and preview warnings, pausing and resuming, the sources Sonara can't read, and axe on
 * every page at desktop width and 360 px. The stack has no source to migrate from, so every `/api/v1/migration/*`
 * answer (and the `migration` settings group) is a small in-test server behind page.route; pages, words, focus and
 * links are real. Nothing is written to the server.
 */

const TAGS = ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"];
const AT = "2026-12-01T10:00:00Z";
const PLAN = "0193a2b4-0000-7000-8000-0000000000a1";
const SOURCE = "0193a2b4-0000-7000-8000-0000000000b1";
const JOB = "0193a2b4-0000-7000-8000-0000000000c1";
const UPLOAD = "0193a2b4-0000-7000-8000-0000000000f1";
const STEPS = ["source", "connection", "discovery", "categories", "users", "libraries", "matching", "preview", "warnings", "confirm", "progress", "results", "review", "sync"] as const;
type Step = (typeof STEPS)[number];
const LABELS: Record<Step, string> = {
  source: "Source", connection: "Connection", discovery: "What the source offers", categories: "What to import", users: "Accounts", libraries: "Libraries and storage",
  matching: "Matching and conflicts", preview: "Preview", warnings: "Warnings and unsupported data", confirm: "Confirm", progress: "Progress", results: "Results",
  review: "Outstanding matches", sync: "Synchronization",
}; // prettier-ignore

async function noSeriousViolations(page: Page, include = "main") {
  await page.waitForTimeout(300);
  const result = await new AxeBuilder({ page }).withTags(TAGS).include(include).analyze();
  const blocking = result.violations.filter((v) => v.impact === "serious" || v.impact === "critical");
  expect(blocking.map((v) => `${v.id}: ${v.help}`)).toEqual([]);
}

interface World {
  scope: "personal" | "server";
  adapter: string;
  done: Step | null;
  planState: "draft" | "ready" | "archived";
  hasSource: boolean;
  /** `finishAfter`: an approved, running migration completes once it has been read this many more times. */
  job: null | { state: string; step: string | null; approved: boolean; finishAfter: number | null; waiting_for: string | null };
  reviews: { id: string; state: string; payload: Record<string, unknown>; actions: string[] }[];
  sent: { method: string; path: string; body: unknown }[];
}

function world(over: Partial<World> = {}): World {
  return { scope: "personal", adapter: "files", done: null, planState: "draft", hasSource: false, job: null, reviews: [], sent: [], ...over };
}

function skips(w: World): Partial<Record<Step, string>> {
  return {
    ...(w.scope === "server" ? {} : { users: "Only for administrators migrating a server's accounts." }),
    libraries: "Nothing in this migration concerns files or the shared catalog.",
    matching: "The simple mode uses the recommended matching and conflict choices.",
    sync: "This source can't be synchronized incrementally.",
  };
}

function wizardState(w: World) {
  const skip = skips(w);
  const doneAt = w.done ? STEPS.indexOf(w.done) : -1;
  const steps = STEPS.map((key, i) => ({ key, label: LABELS[key], applies: !skip[key], reason: skip[key] ?? null, done: i <= doneAt && !skip[key] }));
  const next = steps.find((s, i) => i > doneAt && s.applies)?.key ?? null;
  return { plan_id: PLAN, mode: "simple", steps, current: w.done, next, complete: next === null, job_id: w.job ? JOB : null };
}

function source(w: World) {
  return {
    id: SOURCE, adapter: w.adapter, name: w.adapter === "files" ? "My playlists" : "Family server", owner_id: "me", scope: w.scope, base_url: w.scope === "server" ? "https://music.example.org" : null,
    account_ref: null, installation_id: null, detected_version: null, provider_account_id: null, storage_location_id: null, library_root_id: null, upload_ids: w.adapter === "files" ? [UPLOAD] : [],
    settings: {}, capabilities: null, capabilities_checked_at: null, state: "active", last_error: null, last_tested_at: AT, created_at: AT, updated_at: AT, disconnected_at: null,
    credential: w.scope === "server" ? { kind: "api_key", key_hint: "9f2c", remove_after: "completion", expires_at: null, has_ca: false, has_extra: false, created_at: AT, updated_at: AT, last_used_at: null } : null,
  }; // prettier-ignore
}

function plan(w: World) {
  return {
    id: PLAN, owner_id: "me", source_id: w.hasSource ? SOURCE : null, name: w.adapter === "files" ? "road-trip.m3u8" : "Family server", mode: "simple", wizard_step: w.done,
    categories: w.scope === "server" ? { users: { enabled: true, options: {} }, playlists: { enabled: true, options: {} } } : { playlists: { enabled: true, options: {} } },
    media_mode: null, matching: {}, metadata_policy: {}, playlist_conflict: "separate", automation_policy: { mode: "suppress" }, sync: {}, state: w.planState, template_ref: null,
    cutover_at: null, created_at: AT, updated_at: AT, user_mappings: w.scope === "server" ? [{ source_user_id: "u2", source_user_name: "bob", action: "create", user_id: "acc-bob", invite_id: "inv", confirmed_at: AT }] : [],
  }; // prettier-ignore
}

function report(w: World) {
  return {
    adapter: w.adapter, version: null, checked_at: AT, areas: {}, notes: [], report_version: 1,
    categories: w.scope === "server"
      ? { users: { level: "full", reason: null, incremental: false }, playlists: { level: "full", reason: null, incremental: false }, history: { level: "unsupported", reason: "This server keeps no listening history.", incremental: false } }
      : { playlists: { level: "full", reason: null, incremental: false }, favorites: { level: "unsupported", reason: "Playlist files don’t contain likes.", incremental: false } },
  }; // prettier-ignore
}

function jobView(w: World) {
  const j = w.job!;
  return {
    id: JOB, kind: "import", state: j.state, step: j.step, waiting_for: j.waiting_for, plan_id: PLAN, source_id: SOURCE, owner_id: "me", counters: { imported: j.state === "completed" ? 11 : 4 },
    preview_at: AT, preview_expires_at: "2026-12-02T10:00:00Z", approved_at: j.approved ? AT : null, approved_by_id: j.approved ? "me" : null, started_at: AT,
    finished_at: j.state === "completed" ? AT : null, created_at: AT, error: null, automation_policy: {}, open_reviews: w.reviews.filter((r) => r.state === "open").length,
    rollback_of_id: null, followup_reviewed_at: null, stages: [],
  }; // prettier-ignore
}

function metrics(w: World) {
  const j = w.job!;
  const running = j.state === "running" || j.state === "paused";
  return {
    job_id: JOB, kind: "import", state: j.state, step: j.step, waiting_for: j.waiting_for, plan: { id: PLAN, name: plan(w).name, mode: "simple" },
    source: { id: SOURCE, name: source(w).name, adapter: w.adapter, adapter_name: w.adapter === "files" ? "Playlist files" : "Navidrome", scope: w.scope }, media_mode: null,
    current: running ? { category: "playlists", label: "Playlists", stage: "apply" } : null,
    progress: { fraction: running ? 0.4 : 1, processed: running ? 4 : 12, expected: 12, categories_done: running ? 0 : 1, categories_total: 1 },
    processed: running ? 4 : 12, imported: running ? 4 : 11, matched: running ? 3 : 10, merged: 0, skipped: 0, duplicates_prevented: 1, failed: 0, review: w.reviews.length, bytes: 0,
    speed: null, remaining: { records: running ? 8 : 0, bytes: null, categories: running ? 1 : 0 }, eta_seconds: null, eta_at: null, eta_reason: running ? "measuring" : "not_running", quotas: [],
    categories: [{ category: "playlists", label: "Playlists", state: running ? "running" : "completed", discovered: 12, imported: running ? 4 : 11, matched: running ? 3 : 10, merged: 0, skipped: 0, failed: 0, review: w.reviews.length, duplicates_prevented: 1, bytes: 0, expected: 12, unavailable: null, error: null, stages: [] }],
    created_at: AT, started_at: AT, finished_at: running ? null : AT, preview_expires_at: null, error: null,
  }; // prettier-ignore
}

function previewDoc(w: World) {
  return {
    job_id: JOB, fingerprint: "fp-e2e", expires_at: "2026-12-02T10:00:00Z",
    preview: {
      version: 1, generated_at: AT, expires_at: "2026-12-02T10:00:00Z", source: { id: SOURCE, adapter: w.adapter, name: source(w).name, installation_id: null, version: null }, capabilities: report(w),
      categories: { playlists: { category: "playlists", records: 12, matched: 10, unmatched: 2, duplicates: 1, conflicts: 0, unsupported: 0, review: 2, bytes: null, destructive: [], warnings: [], unavailable: null, details: {}, level: "full" } },
      unsupported: w.scope === "server" ? [{ category: "history", label: "Listening history", level: "unsupported", reason: "This server keeps no listening history." }] : [],
      destructive: [], warnings: [{ category: "playlists", text: "2 tracks weren’t found in your library; they wait in the review queue." }], totals: { records: 12 }, users: [], sections: [], config_fingerprint: "cfg",
    },
  }; // prettier-ignore
}

function review(w: World, r: World["reviews"][number]) {
  return { id: r.id, kind: "unmatched_recording", category: "playlists", state: r.state, source_key: `track:${r.id}`, source_id: SOURCE, job_id: JOB, owner_id: "me", mapping_id: null, payload: r.payload, actions: r.actions, resolution: r.state === "resolved" ? "create_wishlist" : null, created_at: AT, resolved_at: null };
}

const PROVIDERS = [
  { id: "files", name: "Playlist files", scopes: ["personal"], available: true, reason: null, alternative: null, allowed: true, auth_methods: [], supported_versions: null, categories: {}, export_formats: ["m3u8", "xspf"], media: "none", rate_limit: null, limitations: [], requirements: [], module_id: null, config_schema: null },
  { id: "navidrome", name: "Navidrome", scopes: ["server"], available: true, reason: null, alternative: null, allowed: true, auth_methods: ["api_key"], supported_versions: null, categories: {}, export_formats: [], media: "none", rate_limit: null, limitations: [], requirements: [], module_id: null, config_schema: null },
  { id: "apple_music", name: "Apple Music", scopes: ["personal"], available: false, reason: "Apple Music has no export Sonara can read.", alternative: "Export your library as XML from the Music app on a Mac.", allowed: true, auth_methods: [], supported_versions: null, categories: {}, export_formats: [], media: "none", rate_limit: null, limitations: [], requirements: [], module_id: null, config_schema: null },
  { id: "tidal", name: "TIDAL", scopes: ["personal"], available: false, reason: "Reading TIDAL isn’t built on this server yet.", alternative: null, allowed: true, auth_methods: [], supported_versions: null, categories: {}, export_formats: [], media: "none", rate_limit: null, limitations: [], requirements: [], module_id: null, config_schema: null },
]; // prettier-ignore

/** Answers the Migration center's requests from `w` (unknown ones get the server's "not built" answer). */
async function serve(page: Page, w: World) {
  const answer = async (route: Route) => {
    const request = route.request();
    const url = new URL(request.url());
    const path = url.pathname.replace(/^\/api\/v1/, "");
    const method = request.method();
    let body: unknown = null;
    if (request.headers()["content-type"]?.includes("json")) body = request.postDataJSON();
    if (method !== "GET") w.sent.push({ method, path, body });
    const json = (value: unknown, status = 200) => route.fulfill({ status, json: value });
    const key = `${method} ${path}`;
    if (key === "GET /migration/overview") {
      return json({ everyone: false, counts: { active: w.job && w.job.state === "running" ? 1 : 0, awaiting_approval: 0, paused: 0, waiting: 0, completed: w.job?.state === "completed" ? 1 : 0, completed_with_errors: 0, failed: 0, cancelled: 0, rolled_back: 0 }, active: w.job && w.job.state === "running" ? [metrics(w)] : [], awaiting_approval: [], recent: [], reviews: { open: w.reviews.filter((r) => r.state === "open").length, deferred: 0, kinds: w.reviews.length ? { unmatched_recording: w.reviews.length } : {} }, sources: { active: w.hasSource ? 1 : 0, error: 0, disconnected: 0 }, plans: { draft: w.planState === "draft" && w.hasSource ? 1 : 0, ready: w.planState === "ready" ? 1 : 0 } });
    }
    if (key === "GET /migration/providers") return json({ items: PROVIDERS });
    if (key === "GET /migration/categories") return json({ items: ["users", "playlists", "favorites", "history"].map((k) => ({ key: k, label: k === "users" ? "Accounts" : k[0].toUpperCase() + k.slice(1), description: "", personal: k !== "users", manage_only: k === "users", built: true })) });
    if (key === "POST /migration/uploads") return json({ id: UPLOAD, filename: "road-trip.m3u8", size_bytes: 512, sha256: null, detected_kind: "m3u8", state: "ready", created_at: AT, expires_at: null });
    if (key === "GET /migration/sources") return json({ items: w.hasSource ? [source(w)] : [] });
    if (key === "POST /migration/sources") {
      w.hasSource = true;
      return json(source(w), 201);
    }
    if (key === `GET /migration/sources/${SOURCE}`) return json(source(w));
    if (key === `POST /migration/sources/${SOURCE}/test`) return json({ ok: true, detail: null, version: null, installation_id: null, account_ref: null });
    if (key === `GET /migration/sources/${SOURCE}/capabilities`) return json(report(w));
    if (key === "GET /migration/plans") return json({ items: w.hasSource ? [plan(w)] : [] });
    if (key === "POST /migration/plans") return json(plan(w), 201);
    if (key === `GET /migration/plans/${PLAN}`) return json(plan(w));
    if (key === `GET /migration/plans/${PLAN}/wizard`) return json(wizardState(w));
    if (key === `POST /migration/plans/${PLAN}/wizard`) {
      w.done = (body as { step: Step }).step;
      if (w.done === "preview") w.planState = "ready";
      return json(plan(w));
    }
    if (key === `GET /migration/plans/${PLAN}/user-mappings`) {
      return json({ items: plan(w).user_mappings, conflicts: [{ kind: "excluded_with_data", severity: "warning", text: "carol is excluded: nothing more of theirs is imported.", source_user_ids: ["u3"], user_id: null }] });
    }
    if (key === `GET /migration/plans/${PLAN}/accounts`) {
      return json({ items: [{ source_user_id: "u2", action: "create", user_id: "acc-bob", username: "bob", display_name: "Bob", active: false, claimed: false, invite: { id: "inv", status: "pending", expires_at: "2026-12-15T10:00:00Z" } }], conflicts: [] });
    }
    if (key === "POST /migration/jobs") {
      w.job = { state: "ready", step: "preview", approved: false, finishAfter: 2, waiting_for: "approval" };
      return json(jobView(w), 201);
    }
    if (key === "GET /migration/jobs") return json({ items: w.job ? [jobView(w)] : [], next_cursor: null });
    if (key === `GET /migration/jobs/${JOB}` && w.job) {
      if (w.job.approved && w.job.state === "running" && w.job.finishAfter !== null && --w.job.finishAfter < 0) w.job = { ...w.job, state: "completed", step: "finalize" };
      return json(jobView(w));
    }
    if (key === `GET /migration/jobs/${JOB}/metrics` && w.job) return json(metrics(w));
    if (key === `GET /migration/jobs/${JOB}/preview` && w.job) return json(previewDoc(w));
    if (key === `POST /migration/jobs/${JOB}/approve` && w.job) {
      w.job = { ...w.job, approved: true, state: "running", step: "apply", waiting_for: null };
      return json(jobView(w));
    }
    if (key === `POST /migration/jobs/${JOB}/pause` && w.job) {
      w.job.state = "paused";
      return json(jobView(w));
    }
    if (key === `POST /migration/jobs/${JOB}/resume` && w.job) {
      w.job.state = "running";
      return json(jobView(w));
    }
    if (key === "GET /migration/reviews/counts") return json({ open: w.reviews.filter((r) => r.state === "open").length, deferred: 0, kinds: { unmatched_recording: w.reviews.length } });
    if (key === "GET /migration/reviews") return json({ items: w.reviews.filter((r) => r.state === "open" || url.searchParams.get("state") === "all").map((r) => review(w, r)), next_cursor: null });
    const resolve = path.match(/^\/migration\/reviews\/([^/]+)\/resolve$/);
    if (method === "POST" && resolve) {
      const item = w.reviews.find((r) => r.id === resolve[1]);
      if (item) item.state = "resolved";
      return json(item ? review(w, item) : {});
    }
    if (key === "GET /settings/migration") return json({ allow_private_networks: false, allow_loopback: false, max_upload_mb: 2048, upload_retention_hours: 72, max_concurrent_jobs: 2, default_automation_policy: "suppress", history_dedupe_seconds: 30, batch_size: 200, keep_credentials_default: false, temp_retention_hours: 24 });
    return json({ error: { code: "not_supported", message: `${method} ${path} isn’t built yet.`, details: { feature: path } } }, 501);
  };
  await page.route(/\/api\/v1\/migration(\/|\?|$)/, answer);
  await page.route(/\/api\/v1\/settings\/migration$/, answer);
}

async function continueStep(page: Page, next: string, button: string | RegExp = "Continue") {
  await page.getByTestId("wizard-step").getByRole("button", { name: button }).click();
  const heading = page.getByRole("heading", { name: next, exact: true });
  await expect(heading).toBeVisible();
  await expect(heading).toBeFocused();
}

test.describe("Migration center", () => {
  test.beforeEach(async ({ page }) => {
    await login(page);
  });

  test("a personal playlist-file migration from the upload to its results", async ({ page }) => {
    const w = world();
    await serve(page, w);
    await page.goto("/migration/new");
    await expect(page.getByTestId("wizard-start")).toBeVisible();
    await noSeriousViolations(page);
    await page.getByTestId("provider-choice").filter({ hasText: "Playlist files" }).click();
    await page.getByTestId("upload-input").setInputFiles({ name: "road-trip.m3u8", mimeType: "audio/x-mpegurl", buffer: Buffer.from("#EXTM3U\n#EXTINF:200,Aurora - Runaway\nRunaway.flac\n") });
    await expect(page.getByRole("list", { name: "Uploaded files" })).toContainText("road-trip.m3u8");
    await page.getByRole("button", { name: "Continue" }).click();
    await expect(page).toHaveURL(new RegExp(`/migration/new\\?plan=${PLAN}`));

    await expect(page.getByRole("heading", { name: "What the source offers", exact: true })).toBeVisible();
    await expect(page.getByText("Playlist files don’t contain likes.")).toBeVisible();
    await noSeriousViolations(page);
    await continueStep(page, "What to import");
    await expect(page.getByTestId("category-choice").filter({ hasText: "Favorites" }).getByRole("checkbox")).toBeDisabled();
    await continueStep(page, "Preview");
    await continueStep(page, "Warnings and unsupported data", /Make the preview/);
    await expect(page.getByTestId("preview-warnings")).toContainText("2 tracks weren’t found in your library");
    await noSeriousViolations(page);
    await page.getByRole("checkbox", { name: /I’ve read the warnings/ }).check();
    await continueStep(page, "Confirm");
    await page.getByTestId("approval-panel").getByRole("button", { name: /Approve and start/ }).click();
    await expect(page.getByRole("heading", { name: "Progress", exact: true })).toBeVisible();
    await expect(page.getByTestId("job-progress")).toBeVisible();
    await expect(page.getByRole("button", { name: "See the results" })).toBeEnabled({ timeout: 15_000 });
    await continueStep(page, "Results", "See the results");
    await expect(page.getByTestId("category-row")).toContainText("Playlists");
    await continueStep(page, "Outstanding matches");
    await continueStep(page, "Done", "Continue");
    await expect(page.getByTestId("wizard-complete")).toBeVisible();
    expect(w.sent.filter((s) => s.path === `/migration/plans/${PLAN}/wizard`).map((s) => (s.body as { step: string }).step)).toEqual(["connection", "discovery", "categories", "preview", "warnings", "confirm", "progress", "results", "review"]);
    expect(w.sent.find((s) => s.path === `/migration/jobs/${JOB}/approve`)?.body).toMatchObject({ preview_fingerprint: "fp-e2e" });
  });

  test("the wizard works by keyboard at 360 px", async ({ page }) => {
    await page.setViewportSize({ width: 360, height: 780 });
    const w = world({ hasSource: true, done: "connection" });
    await serve(page, w);
    await page.goto(`/migration/new?plan=${PLAN}`);
    await expect(page.getByRole("heading", { name: "What the source offers", exact: true })).toBeVisible();
    const width = await page.evaluate(() => document.documentElement.scrollWidth);
    expect(width).toBeLessThanOrEqual(360);
    await page.getByTestId("wizard-step").getByRole("button", { name: "Continue" }).focus();
    await page.keyboard.press("Enter");
    await expect(page.getByRole("heading", { name: "What to import", exact: true })).toBeFocused();
    await page.getByText(/Step \d+ of \d+: What to import · all steps/).click();
    await expect(page.getByRole("navigation", { name: "Migration steps" })).toBeVisible();
    await noSeriousViolations(page);
  });

  test("a review item is decided and leaves the queue", async ({ page }) => {
    const w = world({ hasSource: true, job: { state: "completed", step: "finalize", approved: true, finishAfter: null, waiting_for: null }, reviews: [{ id: "r1", state: "open", payload: { title: "Runaway", artists: ["Aurora"] }, actions: ["choose", "search", "skip", "create_wishlist", "defer"] }] });
    await serve(page, w);
    await page.goto("/migration/reviews");
    const row = page.getByTestId("review-row");
    await expect(row).toContainText("Runaway");
    await noSeriousViolations(page);
    await row.getByRole("button", { name: "Add to wishlist" }).click();
    await expect(page.getByText("Nothing to review")).toBeVisible();
    expect(w.sent.find((s) => s.path === "/migration/reviews/r1/resolve")?.body).toEqual({ action: "create_wishlist", data: {} });
  });

  test("an administrator maps a server's accounts and reads the preview's warnings", async ({ page }) => {
    const w = world({ scope: "server", adapter: "navidrome", hasSource: true, done: "categories" });
    await serve(page, w);
    await page.goto(`/migration/new?plan=${PLAN}`);
    await expect(page.getByRole("heading", { name: "Accounts", exact: true })).toBeVisible();
    await expect(page.getByTestId("user-mappings")).toContainText("carol is excluded: nothing more of theirs is imported.");
    await expect(page.getByText("Reading the source’s accounts isn’t available on this server yet")).toBeVisible();
    await expect(page.getByTestId("user-mapping-row")).toContainText("Account bob waits to be claimed");
    await noSeriousViolations(page);
    await continueStep(page, "Preview");
    await continueStep(page, "Warnings and unsupported data", /Make the preview/);
    await expect(page.getByTestId("preview-unsupported")).toContainText("This server keeps no listening history.");
    await expect(page.getByTestId("preview-warnings")).toBeVisible();
  });

  test("a running migration is paused and resumed", async ({ page }) => {
    const w = world({ hasSource: true, planState: "ready", job: { state: "running", step: "apply", approved: true, finishAfter: null, waiting_for: null } });
    await serve(page, w);
    await page.goto(`/migration/jobs/${JOB}`);
    await expect(page.getByTestId("job-eta")).toHaveText("Measuring the speed before estimating the time left");
    await page.getByRole("button", { name: "Pause" }).click();
    await expect(page.getByRole("button", { name: "Resume" })).toBeVisible();
    await page.getByRole("button", { name: "Resume" }).click();
    await expect(page.getByRole("button", { name: "Pause" })).toBeVisible();
    expect(w.sent.map((s) => s.path)).toEqual([`/migration/jobs/${JOB}/pause`, `/migration/jobs/${JOB}/resume`]);
  });

  test("sources Sonara can't read are listed with the reason, and every page passes axe at both widths", async ({ page }) => {
    const w = world({ hasSource: true, planState: "ready", job: { state: "completed", step: "finalize", approved: true, finishAfter: null, waiting_for: null } });
    await serve(page, w);
    await page.goto("/migration/new");
    const unavailable = page.getByTestId("unavailable-providers");
    await expect(unavailable).toContainText("Apple Music has no export Sonara can read.");
    await expect(unavailable).toContainText("Reading TIDAL isn’t built on this server yet.");
    await expect(page.getByTestId("provider-choice").filter({ hasText: "TIDAL" })).toHaveCount(0);
    for (const width of [1280, 360]) {
      await page.setViewportSize({ width, height: 800 });
      for (const [path, testId] of [
        ["/migration", "migration-overview"],
        ["/migration/jobs", "migration-jobs"],
        [`/migration/jobs/${JOB}`, "migration-job"],
        ["/migration/plans", "migration-plans"],
        [`/migration/plans/${PLAN}`, "migration-plan"],
        ["/migration/sources", "migration-sources"],
        [`/migration/sources/${SOURCE}`, "migration-source"],
        ["/migration/reviews", "migration-reviews"],
        ["/migration/history", "migration-history"],
        ["/migration/settings", "migration-settings"],
      ] as const) {
        await page.goto(path);
        await expect(page.getByTestId(testId)).toBeVisible();
        if (width === 360) expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(360);
        await noSeriousViolations(page);
      }
    }
  });
});
