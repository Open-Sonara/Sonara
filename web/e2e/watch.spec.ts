import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page } from "@playwright/test";
import { login, waitForLibrary } from "./helpers";

/**
 * Phase 37 (Sonara Watch): the Watch center's frame and its entry in the account menu, the overview, the monitored
 * lists moved from Collections (the old URLs redirect), Activity, Settings, the release page (mocked: the test stack
 * has no catalog), the person's Watch preferences, and the artist page's monitoring settings and Activity tab. Other
 * areas' sections and parts appear as they're built; these tests assert only the center's own parts and labelled
 * states. Only the person's own preferences and the server's monitoring switch are written, and put back.
 */

const TAGS = ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"];

async function csrf(page: Page): Promise<string> {
  return (await page.context().cookies()).find((c) => c.name === "sonara_csrf")?.value ?? "";
}

async function noSeriousViolations(page: Page, include: string) {
  await page.waitForTimeout(300);
  const result = await new AxeBuilder({ page }).withTags(TAGS).include(include).analyze();
  const blocking = result.violations.filter((v) => v.impact === "serious" || v.impact === "critical");
  expect(blocking.map((v) => `${v.id}: ${v.help}`)).toEqual([]);
}

const RELEASE_GROUP = "0193a2b4-0000-7000-8000-00000000e237";

/** A release the catalog announced and the library doesn't have (what WR's `GET /watch/releases/{id}` returns). */
const RELEASE_DETAIL = {
  summary: {
    release_group_id: RELEASE_GROUP,
    title: "Northern Lights",
    artist_name: "Aurora Test",
    artist_id: null,
    musicbrainz_artist_id: null,
    musicbrainz_release_group_id: null,
    primary_type: "album",
    secondary_types: [],
    date: "2027-03",
    date_precision: "month",
    date_confidence: "unconfirmed",
    release_timezone: null,
    lifecycle: "announced",
    lifecycle_changed_at: null,
    announced_at: null,
    released_at: null,
    checked_at: null,
    genres: [],
    album_id: null,
    artwork_url: null,
    followed: true,
    monitored: false,
    owned: false,
  },
  editions: [{ id: "0193a2b4-0000-7000-8000-00000000e238", title: "Northern Lights", format: "Digital", country: "XW", date: "2027-03", date_precision: "month", label: "Label One", catalog_number: null, status: "official", track_count: 2, album_id: null, providers: ["musicbrainz"] }],
  sources: [{ provider: "musicbrainz", external_id: "e2e", checked_at: "2026-12-01T10:00:00Z" }],
  date_history: [{ observed_at: "2026-11-01T10:00:00Z", provider: "musicbrainz", edition_id: null, old_value: "2027", new_value: "2027-03", old_precision: "year", new_precision: "month", confidence: "unconfirmed" }],
  changes: [],
  tracks: [
    { position: 1, disc: 1, title: "First light", recording_mbid: null, available_since: "2026-10-01", owned_track_id: null, missing_recording_id: null, state: "released" },
    { position: 2, disc: 1, title: "Polar", recording_mbid: null, available_since: null, owned_track_id: null, missing_recording_id: null, state: "upcoming" },
  ],
  completion: { owned: 0, released: 1, total: 2, partial: true },
  collection_id: null,
  acquisition: null,
  quality: null,
  storage: null,
  regions: null,
};

test.describe("Sonara Watch", () => {
  test.beforeEach(async ({ page }) => {
    await login(page);
  });

  test("the account menu opens the Watch center's overview, which lists the center's pages and says what this server checks", async ({ page }) => {
    await page.goto("/");
    await page.getByTestId("user-menu-trigger").click();
    await page.getByRole("menuitem", { name: "Watch" }).click();
    await expect(page).toHaveURL(/\/watch$/);
    await expect(page.getByTestId("watch-shell")).toBeVisible();
    await expect(page.getByRole("heading", { level: 1, name: "Watch" })).toBeVisible();
    await expect(page.getByText("No Watch pages are available yet")).toHaveCount(0);

    const nav = page.getByRole("navigation", { name: "Watch" });
    await expect(nav.getByRole("link", { name: "Overview" })).toHaveAttribute("aria-current", "page");
    for (const name of ["Monitored artists", "Monitored releases", "Activity", "Settings", "Provider status"]) await expect(nav.getByRole("link", { name })).toBeVisible();

    await expect(page.getByTestId("watch-overview")).toBeVisible();
    // the center computes these itself; other numbers appear once their area is on the server, never as a fake zero
    await expect(page.getByTestId("watch-metric-pending_approvals")).toBeVisible();
    await expect(page.getByTestId("watch-metric-acquisition_opportunities")).toBeVisible();
    await expect(page.getByTestId("watch-pages").getByRole("link", { name: /Activity/ })).toBeVisible();
    // a server that checks no catalog says so (§53.50 #24), and only then
    const overview = (await (await page.request.get("/api/v1/watch/overview")).json()) as { catalog: { local_only: boolean } };
    await expect(page.getByTestId("watch-local-only")).toHaveCount(overview.catalog.local_only ? 1 : 0);
    await noSeriousViolations(page, '[data-testid="watch-shell"]');

    // the widgets dialog opens and closes without saving
    await page.getByTestId("watch-customize").click();
    const dialog = page.getByTestId("watch-widgets-dialog");
    await expect(dialog).toBeVisible();
    await noSeriousViolations(page, '[data-testid="watch-widgets-dialog"]');
    await page.keyboard.press("Escape");
    await expect(dialog).toHaveCount(0);

    // the sidebar pin (not toggled here: pinning also adds Watch to the person's library)
    await expect(page.getByTestId("watch-pin")).toHaveText(/(Pin to|Unpin from) sidebar/);
  });

  test("with monitoring off, the overview labels the server as local-only", async ({ page }) => {
    const headers = { "X-CSRF-Token": await csrf(page) };
    const before = (await (await page.request.get("/api/v1/settings/collections")).json()) as Record<string, unknown>;
    if (before.monitoring_enabled === true) {
      const off = await page.request.put("/api/v1/settings/collections", { data: { ...before, monitoring_enabled: false }, headers });
      expect(off.ok(), await off.text()).toBeTruthy();
    }
    try {
      await page.goto("/watch");
      const notice = page.getByTestId("watch-local-only");
      await expect(notice).toContainText("This server doesn’t check any music catalog");
      await expect(notice).toContainText("monitoring is turned off");
      await expect(notice.getByRole("link", { name: "Watch settings" })).toHaveAttribute("href", "/watch/settings");
    } finally {
      if (before.monitoring_enabled === true) {
        const current = (await (await page.request.get("/api/v1/settings/collections")).json()) as Record<string, unknown>;
        await page.request.put("/api/v1/settings/collections", { data: { ...current, monitoring_enabled: true }, headers });
      }
    }
  });

  test("the monitored lists moved from Collections: the old URLs redirect and Collections no longer lists them", async ({ page }) => {
    await page.goto("/collections/artists");
    await expect(page).toHaveURL(/\/watch\/artists$/);
    await expect(page.getByTestId("watch-monitored-artists")).toBeVisible();
    await expect(page.getByRole("navigation", { name: "Watch" }).getByRole("link", { name: "Monitored artists" })).toHaveAttribute("aria-current", "page");
    await noSeriousViolations(page, '[data-testid="watch-shell"]');

    await page.goto("/collections/releases");
    await expect(page).toHaveURL(/\/watch\/releases$/);
    await expect(page.getByTestId("watch-monitored-releases")).toBeVisible();
    await expect(page.getByRole("navigation", { name: "Watch" }).getByRole("link", { name: "Monitored releases" })).toHaveAttribute("aria-current", "page");
    await noSeriousViolations(page, '[data-testid="watch-shell"]');

    await page.goto("/collections");
    const collections = page.getByRole("navigation", { name: "Collections" });
    await expect(collections.getByRole("link", { name: "Overview" })).toBeVisible();
    await expect(collections.getByRole("link", { name: "Artists", exact: true })).toHaveCount(0);
    await expect(collections.getByRole("link", { name: "Monitored releases" })).toHaveCount(0);
  });

  test("Activity filters by kind and date, and narrows to one artist from the link", async ({ page }) => {
    await page.goto("/watch/activity");
    await expect(page.getByRole("navigation", { name: "Watch" }).getByRole("link", { name: "Activity" })).toHaveAttribute("aria-current", "page");
    const feed = page.getByTestId("watch-activity");
    await expect(feed).toBeVisible();
    await expect(feed.getByRole("list", { name: "Activity" }).or(feed.getByText("No activity yet"))).toBeVisible();
    await noSeriousViolations(page, '[data-testid="watch-shell"]');

    await page.getByLabel("From", { exact: true }).fill("2026-05-02");
    await page.getByLabel("To", { exact: true }).fill("2026-05-01");
    await expect(page.getByText("Choose a day after the first one.")).toBeVisible();
    await page.getByRole("button", { name: "Clear filters" }).click();
    await expect(page.getByText("Choose a day after the first one.")).toHaveCount(0);

    // a far-past range matches nothing
    await page.getByLabel("From", { exact: true }).fill("2001-01-01");
    await page.getByLabel("To", { exact: true }).fill("2001-01-02");
    await expect(feed.getByText("Nothing matches these filters")).toBeVisible();

    await page.goto("/watch/activity?artist_id=0193a2b4-0000-7000-8000-00000000e239");
    await expect(page.getByTestId("watch-activity-narrowed")).toContainText("One artist");
    await expect(feed.getByText("No activity for this artist yet")).toBeVisible();
    await page.getByRole("button", { name: "Show everything" }).click();
    await expect(page).toHaveURL(/\/watch\/activity$/);
    await expect(page.getByTestId("watch-activity-narrowed")).toHaveCount(0);
  });

  test("Settings: your preferences save, notification channels say how they reach you, and managers see the server's part", async ({ page }) => {
    const prefs = (await (await page.request.get("/api/v1/watch/preferences")).json()) as { regions: string[] };
    await page.goto("/watch/settings");
    const form = page.getByTestId("watch-preferences");
    await expect(form).toBeVisible();
    // languages are stored but nothing uses them, so no control offers them
    await expect(form.getByLabel("Languages")).toHaveCount(0);
    await expect(page.getByTestId("watch-delivery-channels")).toContainText("Desktop notifications");
    await expect(page.getByTestId("watch-server-settings")).toBeVisible();
    await expect(page.getByTestId("watch-server-monitoring").getByRole("button", { name: "Save catalog checks" })).toBeVisible();
    await noSeriousViolations(page, '[data-testid="watch-shell"]');

    try {
      await form.getByLabel("Regions").fill("DE, US");
      await form.getByRole("button", { name: "Save preferences" }).click();
      await expect(page.getByText("Preferences saved")).toBeVisible();
      const saved = (await (await page.request.get("/api/v1/watch/preferences")).json()) as { regions: string[] };
      expect(saved.regions.map((r) => r.toUpperCase())).toEqual(["DE", "US"]);
    } finally {
      await page.request.put("/api/v1/watch/preferences", { data: { regions: prefs.regions }, headers: { "X-CSRF-Token": await csrf(page) } });
    }
  });

  test("a release page shows a release that isn't in the library and labels what this server doesn't have", async ({ page }) => {
    // the exact path only: the release's own routes (monitor, refresh …) aren't caught
    await page.route(`**/api/v1/watch/releases/${RELEASE_GROUP}`, (route) => route.fulfill({ json: RELEASE_DETAIL }));
    await page.goto(`/watch/releases/${RELEASE_GROUP}`);
    await expect(page.getByRole("heading", { name: "Northern Lights" })).toBeVisible();
    await expect(page.getByTestId("watch-release-date")).toHaveText("March 2027 · Unconfirmed");
    await expect(page.getByTestId("watch-release-header")).toContainText("Not in your library");
    await expect(page.getByTestId("watch-release-tracks")).toContainText("First light");
    await expect(page.getByTestId("watch-release-quality")).toContainText("isn’t available on this server");
    await expect(page.getByTestId("watch-release-dates")).toContainText("2027 → March 2027");
    await expect(page.getByTestId("release-watch-completeness")).toContainText("0 of 2 tracks in your library");
    await noSeriousViolations(page, '[data-testid="watch-shell"]');

    await page.route(`**/api/v1/watch/releases/${RELEASE_GROUP}`, (route) => route.fulfill({ status: 404, json: { error: { code: "not_found", message: "Release not found." } } }));
    await page.reload();
    await expect(page.getByText("Release not found")).toBeVisible();
  });

  test("a release page offers Approve and Dismiss only for its own Discovery Inbox items, and shows Sound quality by state", async ({ page }) => {
    const detail = { ...RELEASE_DETAIL, quality: { compliance: { preferred: 1, unknown: 1 }, upgrade_available: 0, assessed: 1, owned: 2 } };
    await page.route(`**/api/v1/watch/releases/${RELEASE_GROUP}`, (route) => route.fulfill({ json: detail }));
    // the release's open inbox items (none at first), and the bulk route the buttons use
    let items: Record<string, unknown>[] = [];
    await page.route(/\/api\/v1\/watch\/discoveries\?.*release_group_id=/, (route) => route.fulfill({ json: { items, next_cursor: null, counts: {}, unavailable: [] } }));
    const sent: { item_keys: string[]; action: string }[] = [];
    await page.route("**/api/v1/watch/discoveries/actions", async (route) => {
      const body = route.request().postDataJSON() as { item_keys: string[]; action: string };
      sent.push(body);
      await route.fulfill({ json: { done: body.item_keys, failed: [] } });
    });
    await page.goto(`/watch/releases/${RELEASE_GROUP}`);
    const actions = page.getByTestId("watch-release-actions");
    await expect(actions.getByRole("link", { name: "Discovery Inbox" })).toHaveAttribute("href", "/watch/inbox");
    await expect(actions.getByRole("button", { name: /Approve/ })).toHaveCount(0);
    await expect(actions.getByRole("button", { name: "Dismiss from Discovery Inbox" })).toHaveCount(0);
    const quality = page.getByTestId("watch-release-compliance");
    await expect(quality).toContainText("Preferred");
    await expect(quality).toContainText("Not assessed yet");
    await expect(quality).toContainText("1 of 2 tracks you own");

    const base = { title: "Northern Lights", subtitle: "Aurora Test", observed_at: "2026-12-01T10:00:00Z", reasons: [], playable: false, release_group_id: RELEASE_GROUP, artist_id: null, musicbrainz_artist_id: null, track_id: null, external_recording_id: null, music_video_id: null, target_id: null, collection_id: null, change_event_id: null, score: null, state: null, snooze_until: null, details: {} };
    items = [
      { ...base, item_key: "missing:0193a2b4-0000-7000-8000-00000000e239", kind: "approval", source: "review", missing_recording_id: "0193a2b4-0000-7000-8000-00000000e239", actions: ["approve", "dismiss", "snooze", "ignore", "done"] },
    ];
    await page.reload();
    await expect(actions.getByRole("button", { name: "Approve download" })).toBeVisible();
    await noSeriousViolations(page, '[data-testid="watch-release"]');
    await actions.getByRole("button", { name: "Dismiss from Discovery Inbox" }).click();
    await expect.poll(() => sent.at(-1)).toEqual({ item_keys: ["missing:0193a2b4-0000-7000-8000-00000000e239"], action: "dismiss", params: {} });
  });

  test("preferences round-trip, and the API refuses without a session", async ({ page, playwright }) => {
    const headers = { "X-CSRF-Token": await csrf(page) };
    const before = await page.request.get("/api/v1/watch/preferences");
    expect(before.status()).toBe(200);
    const prefs = (await before.json()) as { reminders: boolean };
    const changed = await page.request.put("/api/v1/watch/preferences", { data: { reminders: !prefs.reminders }, headers });
    expect(changed.status()).toBe(200);
    expect(((await changed.json()) as { reminders: boolean }).reminders).toBe(!prefs.reminders);
    await page.request.put("/api/v1/watch/preferences", { data: { reminders: prefs.reminders }, headers });
    const anonymous = await playwright.request.newContext({ baseURL: new URL(page.url()).origin });
    expect((await anonymous.get("/api/v1/watch/preferences")).status()).toBe(401);
    await anonymous.dispose();
  });

  test("the artist page shows your monitoring settings for the artist and an Activity tab", async ({ page }) => {
    await waitForLibrary(page.request, 1);
    const artists = (await (await page.request.get("/api/v1/artists?limit=1")).json()) as { items: { id: string; name: string }[] };
    const artist = artists.items[0];
    test.skip(!artist, "Needs an artist on the stack.");
    await page.goto(`/artists/${artist.id}`);
    await expect(page.getByRole("heading", { level: 1 })).toBeVisible();
    const panel = page.getByTestId("artist-watch");
    await expect(panel).toBeVisible();
    await expect(panel.getByTestId("artist-watch-policy")).toContainText(artist.name);
    await noSeriousViolations(page, '[data-testid="artist-watch"]');

    await page.getByTestId("artist-tab-activity").click();
    const feed = page.getByTestId("watch-activity");
    await expect(feed).toBeVisible();
    await expect(feed.getByRole("list", { name: "Activity" }).or(feed.getByText("No activity for this artist yet"))).toBeVisible();
    // the tab is about this artist only, so entries don't link to an artist
    await expect(feed.getByRole("link", { name: "Artist", exact: true })).toHaveCount(0);
  });
});
