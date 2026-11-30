import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page, type Route } from "@playwright/test";
import { findAlbum, login } from "./helpers";

/**
 * Phase 31 (Sonara Storage): routing rules, migrations, the track storage panel, the Storage menu, unavailable tracks
 * and the accessibility of the new pages. The storage API is answered here (no bucket is configured on the test
 * stack); the library, albums and tracks are the real ones.
 */

const json = (route: Route, body: unknown, status = 200) => route.fulfill({ status, contentType: "application/json", body: JSON.stringify(body) });

const COLD = "11111111-1111-4111-8111-111111111111";
const NAS = "22222222-2222-4222-8222-222222222222";
const RULE = "33333333-3333-4333-8333-333333333333";
const JOB = "44444444-4444-4444-8444-444444444444";
const COPY = "55555555-5555-4555-8555-555555555555";
const GB = 1024 ** 3;

function location(id: string, name: string, tier: "hot" | "cold", kind: "s3" | "local" = "s3") {
  return {
    id,
    name,
    purpose: "general",
    provider: { id: `${id.slice(0, 35)}9`, name: kind === "s3" ? "MinIO" : "This server", kind, flavor: kind === "s3" ? "minio" : "disk" },
    bucket: kind === "s3" ? "music" : null,
    prefix: "",
    base_path: kind === "local" ? "/music" : null,
    mode: "read_write",
    enabled: true,
    quota_bytes: null,
    priority: tier === "hot" ? 10 : 50,
    tier,
    media_types: [],
    storage_class: null,
    streaming_mode: "proxied",
    url_expiry_s: 300,
    max_concurrency: 4,
    requests_per_second: null,
    cache_policy: "default",
    fetch_for_analysis: true,
    pricing: {},
    thresholds: {},
    background_restricted: false,
    restricted_reason: null,
    health: { status: "healthy", checked_at: "2026-11-30T10:00:00Z", error: null, unavailable_since: null },
    capabilities: { list: true, read: true, write: true },
    used_bytes: 20 * GB,
    object_count: 3000,
    usage_checked_at: "2026-11-30T09:00:00Z",
    library_root: null,
    events: { enabled: false, configured: false },
    last_test_at: "2026-11-30T09:00:00Z",
    last_test_ok: true,
    created_at: "2026-11-01T10:00:00Z",
  };
}

const LOCATIONS = [location(NAS, "Fast NAS", "hot"), location(COLD, "Cold archive", "cold")];
const FIELDS = [
  { id: "last_played_at", label: "Last played", type: "date", ops: ["not_in_last", "in_last"] },
  { id: "size_bytes", label: "Size", type: "bytes", ops: ["gt", "lt"] },
];
const ESTIMATE = {
  items: 1204,
  bytes: 30 * GB,
  by_source: [{ location: { id: NAS, name: "Fast NAS" }, items: 1204, bytes: 30 * GB }],
  destination: { free_bytes: 500 * GB, quota_left: null, ok: true },
  already_there: 3,
  problems: [],
  sample: [{ track: { id: "t", title: "Midnight City", artists: ["M83"] }, from: { id: NAS, name: "Fast NAS" }, to: { id: COLD, name: "Cold archive" } }],
};

function migration(state: string, over: Record<string, unknown> = {}) {
  return {
    id: JOB,
    name: null,
    state,
    selection: { kind: "all", filters: null },
    destination: { id: COLD, name: "Cold archive", tier: "cold" },
    delete_source: false,
    verify: "checksum",
    schedule_at: null,
    trigger: "manual",
    rule: null,
    items_total: state === "estimating" ? 0 : 1204,
    items_done: 0,
    items_failed: 0,
    items_skipped: 0,
    bytes_total: state === "estimating" ? 0 : 30 * GB,
    bytes_done: 0,
    estimate: state === "estimating" ? null : ESTIMATE,
    error: null,
    created_by: { id: "u", display_name: "E2E Admin" },
    started_at: null,
    finished_at: null,
    created_at: "2026-11-30T10:00:00Z",
    ...over,
  };
}

async function storageBasics(page: Page) {
  await page.route(/\/api\/v1\/storage\/locations(\?.*)?$/, (route) => json(route, { items: LOCATIONS }));
  await page.route("**/api/v1/storage/rules/fields", (route) => json(route, { items: FIELDS }));
}

async function firstTrack(page: Page): Promise<{ id: string; title: string }> {
  const body = (await (await page.request.get("/api/v1/tracks?limit=1&sort=title")).json()) as { items: { id: string; title: string }[] };
  test.skip(!body.items[0], "Needs a track.");
  return body.items[0];
}

test.describe("Sonara Storage: rules, jobs, tracks and menus (answered here)", () => {
  test.beforeEach(async ({ page }) => {
    await login(page);
  });
  test.afterEach(async ({ page }) => {
    await page.unrouteAll({ behavior: "ignoreErrors" });
  });

  test("a routing rule with a condition, previewed and saved", async ({ page }) => {
    await storageBasics(page);
    const created: Record<string, unknown>[] = [];
    const rules: unknown[] = [];
    await page.route(/\/api\/v1\/storage\/rules$/, async (route) => {
      if (route.request().method() === "POST") {
        const body = route.request().postDataJSON() as Record<string, unknown>;
        created.push(body);
        const rule = { ...body, id: RULE, location: { id: COLD, name: "Cold archive", tier: "cold" }, last_run_at: null, created_at: "2026-11-30T10:00:00Z" };
        rules.push(rule);
        return json(route, rule, 201);
      }
      return json(route, { items: rules });
    });
    const previews: unknown[] = [];
    await page.route("**/api/v1/storage/rules/preview", (route) => {
      previews.push(route.request().postDataJSON());
      return json(route, { matches: 12, bytes: 1.5 * GB, sample: [{ track: { id: "t", title: "Midnight City", artists: ["M83"] }, from: { id: NAS, name: "Fast NAS" } }] });
    });

    await page.goto("/settings/storage/rules");
    await expect(page.getByRole("heading", { name: "Routing rules" })).toBeVisible();
    await expect(page.getByText("No routing rules")).toBeVisible();
    await page.getByTestId("add-rule").click();
    const dialog = page.getByTestId("rule-editor");
    await expect(dialog.getByRole("heading", { name: "New routing rule" })).toBeVisible();
    await dialog.getByLabel("Name", { exact: true }).fill("Tier old music");
    await dialog.getByRole("radio", { name: /^Move existing content/ }).click();
    await dialog.getByRole("button", { name: "Add condition" }).click();
    await expect(dialog.getByTestId("storage-condition")).toHaveCount(1);
    await dialog.getByLabel("Destination", { exact: true }).click();
    await page.getByRole("option", { name: "Cold archive · Cold · S3" }).click();

    await dialog.getByRole("button", { name: "Preview" }).click();
    await expect(dialog.getByTestId("rule-preview")).toContainText("12 files match · 1.5 GB");
    await expect(dialog.getByTestId("rule-preview")).toContainText("Midnight City");
    expect(previews[0]).toMatchObject({ rule: { action: "migrate", conditions: { all: [{ field: "last_played_at", op: "not_in_last", value: 30 * 86_400 }] } } });

    await dialog.getByRole("button", { name: "Add rule" }).click();
    await expect(dialog).toBeHidden();
    expect(created[0]).toMatchObject({
      name: "Tier old music",
      action: "migrate",
      content_type: "audio",
      location_id: COLD,
      schedule: "daily",
      options: { delete_source: false, verify: "checksum" },
      conditions: { all: [{ field: "last_played_at", op: "not_in_last", value: 30 * 86_400 }] },
    });
    const row = page.getByTestId("rule-row");
    await expect(row).toHaveCount(1);
    await expect(row).toContainText("Tier old music");
    await expect(row).toContainText("Audio files → Cold archive · Every day");
  });

  test("the migration wizard: estimate, start, progress and pause", async ({ page }) => {
    await storageBasics(page);
    let job = migration("estimating");
    let reads = 0;
    const posted: Record<string, unknown>[] = [];
    await page.route(/\/api\/v1\/storage\/migrations$/, (route) => {
      if (route.request().method() === "POST") {
        posted.push(route.request().postDataJSON() as Record<string, unknown>);
        return json(route, job, 201);
      }
      return json(route, { items: [job], next_cursor: null });
    });
    await page.route(`**/api/v1/storage/migrations/${JOB}`, (route) => {
      reads += 1;
      if (job.state === "estimating" && reads >= 2) job = migration("ready");
      return json(route, job);
    });
    await page.route(new RegExp(`/api/v1/storage/migrations/${JOB}/items`), (route) =>
      json(route, {
        items: [
          {
            id: "i1",
            asset_type: "audio",
            track: { id: "t", title: "Midnight City", artists: ["M83"] },
            source: { id: NAS, name: "Fast NAS" },
            source_key: "M83/Hurry Up/01.flac",
            dest: { id: COLD, name: "Cold archive" },
            dest_key: "M83/Hurry Up/01.flac",
            size_bytes: 40_000_000,
            state: "done",
            attempts: 1,
            error: null,
            started_at: "2026-11-30T10:01:00Z",
            finished_at: "2026-11-30T10:01:05Z",
          },
        ],
        next_cursor: null,
      }),
    );
    await page.route(`**/api/v1/storage/migrations/${JOB}/start`, (route) => {
      job = migration("running", { items_done: 400, bytes_done: 10 * GB, started_at: "2026-11-30T10:01:00Z" });
      return json(route, job);
    });
    await page.route(`**/api/v1/storage/migrations/${JOB}/pause`, (route) => {
      const pausing = migration("pausing", { items_done: 401, bytes_done: 10 * GB, started_at: "2026-11-30T10:01:00Z" });
      job = migration("paused", { items_done: 401, bytes_done: 10 * GB, started_at: "2026-11-30T10:01:00Z" });
      return json(route, pausing);
    });

    await page.goto("/settings/storage/migrations/new");
    await expect(page.getByRole("heading", { name: "New migration" })).toBeVisible();
    await page.getByLabel("What to include", { exact: true }).click();
    await page.getByRole("option", { name: "Everything" }).click();
    await page.getByRole("button", { name: "Next" }).click();
    await page.getByRole("radio", { name: /^Cold archive/ }).click();
    await page.getByRole("button", { name: "Next" }).click();
    await expect(page.getByText("Delete the source after moving")).toBeVisible();
    await page.getByRole("button", { name: "Next" }).click();
    await expect(page.getByTestId("job-review")).toContainText("Kept as secondary copies");
    await page.getByRole("button", { name: "Create and estimate" }).click();

    await expect(page).toHaveURL(new RegExp(`/settings/storage/migrations/${JOB}$`));
    expect(posted[0]).toMatchObject({ selection: { kind: "all", filters: null }, destination_location_id: COLD, delete_source: false, verify: "checksum", schedule_at: null });
    const estimate = page.getByTestId("job-estimate");
    await expect(estimate).toContainText("1,204", { timeout: 15_000 });
    await expect(page.getByTestId("estimate-destination")).toContainText("Needs 30.0 GB; 500 GB free.");
    await expect(page.getByTestId("job-state")).toHaveText("Ready to start");

    await page.getByRole("button", { name: "Start", exact: true }).click();
    await expect(page.getByTestId("job-state")).toHaveText("Running");
    await expect(page.getByTestId("job-progress")).toContainText("33% · 400 of 1,204 files");
    await expect(page.getByTestId("job-item")).toContainText("Midnight City");

    await page.getByRole("button", { name: "Pause", exact: true }).click();
    await expect(page.getByTestId("job-state")).toHaveText(/^Paus/);
    await expect(page.getByTestId("job-state")).toHaveText("Paused", { timeout: 15_000 });
    await expect(page.getByRole("button", { name: "Resume", exact: true })).toBeVisible();
    await expect(page.getByRole("button", { name: "Roll back", exact: true })).toBeVisible();
  });

  test("the track storage panel: copies, preferring one, removing asks first, keeping it in the cache", async ({ page }) => {
    const track = await firstTrack(page);
    const primary = { id: null, location: { id: NAS, name: "Fast NAS", tier: "hot", kind: "s3" }, key: "Artist/Album/01.flac", role: "primary", state: "present", size_bytes: 40_000_000, verified_at: "2026-11-29T10:00:00Z", verify_ok: true, preferred: false, archived: false, restore: null };
    const replica = { ...primary, id: COPY, location: { id: COLD, name: "Cold archive", tier: "cold", kind: "s3" }, role: "replica", verified_at: null, verify_ok: null };
    const storage = (preferred: boolean) => ({ availability: "available", primary, copies: [{ ...replica, preferred }], cache: null });
    await page.route(`**/api/v1/tracks/${track.id}/storage`, (route) => json(route, storage(false)));
    const patched: unknown[] = [];
    await page.route(`**/api/v1/storage/copies/${COPY}`, (route) => {
      patched.push(route.request().postDataJSON());
      return json(route, storage(true));
    });
    const pinned: unknown[] = [];
    await page.route("**/api/v1/storage/cache/pin", (route) => {
      pinned.push(route.request().postDataJSON());
      return json(route, { pinned: 1, queued: 0 });
    });

    await page.goto(`/tracks/${track.id}`);
    const panel = page.getByTestId("track-storage");
    await expect(panel.getByRole("heading", { name: "Storage" })).toBeVisible();
    await expect(panel.getByTestId("track-availability")).toHaveText("Available");
    await expect(panel.getByTestId("storage-copy")).toHaveCount(2);
    await expect(panel.getByTestId("storage-copy").first()).toContainText("Primary copy");
    await expect(panel.getByTestId("storage-copy").first().getByRole("button", { name: "Remove copy…" })).toHaveCount(0);

    const second = panel.getByTestId("storage-copy").nth(1);
    await expect(second).toContainText("Read replica");
    await second.getByRole("button", { name: "Prefer for streaming" }).click();
    await expect(second).toContainText("Preferred for streaming");
    expect(patched[0]).toEqual({ preferred_for_streaming: true });

    await second.getByRole("button", { name: "Remove copy…" }).click();
    const confirm = page.getByRole("alertdialog");
    await expect(confirm.getByRole("heading", { name: "Remove the copy on Cold archive?" })).toBeVisible();
    await confirm.getByRole("button", { name: "Cancel" }).click();
    await expect(confirm).toBeHidden();

    await panel.getByRole("button", { name: "Keep in the server cache" }).click();
    await expect(page.getByText("Keeping 1 file in the server cache")).toBeVisible();
    expect(pinned[0]).toEqual({ track_ids: [track.id] });
  });

  test("the Storage submenu: Move to storage… creates a migration for the track and opens it", async ({ page }) => {
    await storageBasics(page);
    const album = await findAlbum(page.request, 1);
    test.skip(!album, "Needs an album.");
    const posted: Record<string, unknown>[] = [];
    await page.route(/\/api\/v1\/storage\/migrations$/, (route) => {
      posted.push(route.request().postDataJSON() as Record<string, unknown>);
      return json(route, migration("estimating"), 201);
    });
    await page.route(`**/api/v1/storage/migrations/${JOB}`, (route) => json(route, migration("estimating")));

    await page.goto(`/albums/${album!.id}`);
    const row = page.getByTestId("track-row").first();
    await expect(row).toBeVisible();
    const label = (await row.getAttribute("aria-label")) ?? "";
    const title = label.split(" by ")[0];
    await row.hover();
    await row.getByRole("button", { name: `More actions for ${title}` }).click();
    await page.getByRole("menuitem", { name: "Storage", exact: true }).click();
    await page.getByRole("menuitem", { name: "Move to storage…" }).click();

    const dialog = page.getByTestId("storage-job-dialog");
    await expect(dialog.getByRole("heading", { name: "Move to storage" })).toBeVisible();
    await dialog.getByLabel("Destination", { exact: true }).click();
    await page.getByRole("option", { name: "Cold archive · Cold · S3" }).click();
    await dialog.getByRole("button", { name: "Create migration" }).click();

    await expect(page).toHaveURL(new RegExp(`/settings/storage/migrations/${JOB}$`));
    expect(posted[0]).toMatchObject({ selection: { kind: "tracks" }, destination_location_id: COLD, delete_source: false, verify: "checksum" });
    expect((posted[0].selection as { ids: string[] }).ids).toHaveLength(1);
    await expect(page.getByText("Counting the files and checking the destination…")).toBeVisible();
  });

  test("an unavailable track stays in the list, dimmed and marked, and playing it says why", async ({ page }) => {
    const album = await findAlbum(page.request, 2);
    test.skip(!album, "Needs an album with two tracks.");
    let unavailable = "";
    await page.route(`**/api/v1/albums/${album!.id}`, async (route) => {
      const response = await route.fetch();
      const body = (await response.json()) as { tracks: { id: string; availability?: string }[] };
      body.tracks = body.tracks.map((t, i) => ({ ...t, availability: i === 0 ? "unavailable" : "available" }));
      unavailable = body.tracks[0].id;
      await route.fulfill({ response, json: body });
    });
    const unreadable = { error: { code: "media_unavailable", message: "Stored on a location that’s unavailable right now.", details: { reason: "unavailable" } } };
    await page.route(/\/api\/v1\/tracks\/[^/]+\/stream(\?.*)?$/, (route) =>
      route.request().url().includes(`/tracks/${unavailable}/`) ? json(route, unreadable, 503) : route.continue(),
    );
    await page.route(/\/api\/v1\/tracks\/[^/]+\/stream-info(\?.*)?$/, (route) =>
      route.request().url().includes(`/tracks/${unavailable}/`) ? json(route, unreadable, 503) : route.continue(),
    );

    await page.goto(`/albums/${album!.id}`);
    const row = page.locator("[data-testid=track-row][data-availability=unavailable]");
    await expect(row).toHaveCount(1);
    await expect(row).toHaveAttribute("aria-label", /, unavailable right now$/);
    const mark = row.getByTestId("availability-mark");
    await expect(mark).toHaveText("Unavailable");
    await mark.hover();
    await expect(page.getByRole("tooltip")).toHaveText("Stored on a location that’s unavailable right now");

    const title = ((await row.getAttribute("aria-label")) ?? "").split(" by ")[0];
    // Enter on the row plays it (a double-click could land on an artist link, which doesn't play).
    await row.focus();
    await page.keyboard.press("Enter");
    await expect(page.getByText(`“${title}” is unavailable right now`)).toBeVisible({ timeout: 20_000 });
    await expect(row).toBeVisible();
    await page.getByTestId("player-bar").getByRole("button", { name: "Pause" }).click({ timeout: 20_000 }).catch(() => undefined);
  });

  for (const theme of ["dark", "light"] as const) {
    test(`the storage pages have no serious or critical axe findings (${theme})`, async ({ page }) => {
      test.setTimeout(120_000);
      await page.emulateMedia({ colorScheme: theme });
      await storageBasics(page);
      const rule = {
        id: RULE,
        name: "Tier old music",
        enabled: true,
        priority: 10,
        action: "migrate",
        content_type: "audio",
        conditions: { all: [{ field: "last_played_at", op: "not_in_last", value: 365 * 86_400 }] },
        location: { id: COLD, name: "Cold archive", tier: "cold" },
        role: null,
        schedule: "weekly",
        options: { delete_source: false, verify: "checksum" },
        last_run_at: "2026-11-29T03:00:00Z",
        created_at: "2026-11-01T10:00:00Z",
      };
      await page.route(/\/api\/v1\/storage\/rules$/, (route) => json(route, { items: [rule] }));
      const running = migration("running", { items_done: 400, bytes_done: 10 * GB, started_at: "2026-11-30T10:01:00Z" });
      await page.route(/\/api\/v1\/storage\/migrations(\?.*)?$/, (route) => json(route, { items: [running], next_cursor: null }));
      await page.route(`**/api/v1/storage/migrations/${JOB}`, (route) => json(route, migration("ready")));
      await page.route(new RegExp(`/api/v1/storage/migrations/${JOB}/items`), (route) => json(route, { items: [], next_cursor: null }));
      await page.route(/\/api\/v1\/storage\/replications(\?.*)?$/, (route) => json(route, { items: [], next_cursor: null }));
      await page.route("**/api/v1/storage/integrity/summary", (route) => json(route, { checked_7d: 350, failed_7d: 1, last_checked_at: "2026-11-30T03:00:00Z" }));
      await page.route(/\/api\/v1\/storage\/integrity(\?.*)?$/, (route) =>
        json(route, {
          items: [
            { id: "c1", asset_type: "audio", track: { id: "t", title: "Midnight City", artists: ["M83"] }, location: { id: COLD, name: "Cold archive" }, object_key: "M83/01.flac", method: "sha256", result: "mismatch", detail: "The checksum doesn’t match.", checked_at: "2026-11-30T03:00:00Z" },
            { id: "c2", asset_type: "audio", track: null, location: { id: NAS, name: "Fast NAS" }, object_key: "x/02.flac", method: "size", result: "ok", detail: null, checked_at: "2026-11-30T03:00:00Z" },
          ],
          next_cursor: null,
        }),
      );

      const findings: string[] = [];
      const audit = async (label: string, path: string, ready: () => Promise<void>) => {
        await page.goto(path);
        await ready();
        await page.waitForTimeout(400);
        const result = await new AxeBuilder({ page }).withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"]).analyze();
        for (const v of result.violations.filter((x) => x.impact === "serious" || x.impact === "critical")) {
          findings.push(`${label}: ${v.id} (${v.impact}) ${v.help} → ${v.nodes.slice(0, 3).map((n) => n.target.join(" ")).join(" | ")}`);
        }
      };
      await audit("rules", "/settings/storage/rules", async () => void (await expect(page.getByTestId("rule-row")).toHaveCount(1)));
      await audit("rule editor", "/settings/storage/rules", async () => {
        await expect(page.getByTestId("rule-row")).toHaveCount(1);
        await page.getByTestId("add-rule").click();
        await expect(page.getByTestId("rule-editor")).toBeVisible();
      });
      await audit("migrations", "/settings/storage/migrations", async () => void (await expect(page.getByTestId("job-row")).toHaveCount(1)));
      await audit("new migration", "/settings/storage/migrations/new", async () => void (await expect(page.getByTestId("selection-picker")).toBeVisible()));
      await audit("migration", `/settings/storage/migrations/${JOB}`, async () => void (await expect(page.getByTestId("job-estimate")).toBeVisible()));
      await audit("replications", "/settings/storage/replications", async () => void (await expect(page.getByText("No replications yet")).toBeVisible()));
      await audit("integrity", "/settings/storage/integrity", async () => void (await expect(page.getByTestId("integrity-row")).toHaveCount(2)));
      expect(findings, findings.join("\n")).toEqual([]);
    });
  }
});
