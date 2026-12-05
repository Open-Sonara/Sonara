import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page, type Route } from "@playwright/test";
import { login } from "./helpers";

/**
 * Phase 37 (Sonara Watch), WM: watching a YouTube channel for new music videos, acting on a discovered video, and
 * setting an external playlist's watch behaviour. The channel targets, videos and playlists are answered here
 * (`page.route`), so the spec needs no provider, no feed and no state from other specs; nothing on the server changes.
 */

const TAGS = ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"];
const CHANNEL_ID = "UCkestrelkestrelkestrel1";

async function noSeriousViolations(page: Page, include: string) {
  await page.waitForTimeout(300);
  const result = await new AxeBuilder({ page }).withTags(TAGS).include(include).analyze();
  const blocking = result.violations.filter((v) => v.impact === "serious" || v.impact === "critical");
  expect(blocking.map((v) => `${v.id}: ${v.help}`)).toEqual([]);
}

function json(route: Route, body: unknown, status = 200) {
  return route.fulfill({ status, contentType: "application/json", body: JSON.stringify(body) });
}

function channel(name: string, policy: string) {
  return {
    id: "0193a2b4-0000-7000-8000-00000000c001",
    kind: "channel",
    name,
    reference: { provider: "youtube", kind: "channel", external_id: CHANNEL_ID },
    module_type: null,
    state: "active",
    paused_reason: null,
    monitoring: "future",
    acquisition_mode: "disabled",
    profile_id: null,
    filters: { policy, exclude: ["short", "interview", "promo", "teaser", "reaction"] },
    overrides: {},
    priority: 0,
    origin: "user",
    artist_id: null,
    composition_id: null,
    created_at: new Date().toISOString(),
    paused_at: null,
    last_matched_at: null,
    last_checked_at: null,
    next_check_at: null,
    last_error: null,
    matches: null,
  };
}

const VIDEO = {
  id: "0193a2b4-0000-7000-8000-00000000v001",
  title: "Kestrel - Low Tide (Official Video)",
  channel: "Kestrel",
  kind: "official",
  duration: null,
  discovered_at: new Date().toISOString(),
  dated_by: "discovery",
  artist_id: null,
  track_ids: [],
  link_statuses: {},
  policy: "wishlist",
  state: "new",
  source: "youtube",
  origin: "channel",
  target_id: "0193a2b4-0000-7000-8000-00000000c001",
  message: null,
  url: "https://www.youtube.com/watch?v=offic1al001",
  actions: ["view_source", "wishlist", "dismiss"],
};

const PLAYLIST = {
  subscription_id: "0193a2b4-0000-7000-8000-00000000s001",
  name: "Fresh Finds",
  provider: "spotify",
  source_url: "https://open.spotify.com/playlist/37i9dQZF1DXcBWIGoYBM5M",
  entries: 4,
  mode: "sync",
  enabled: true,
  notify_changes: false,
  acquisition_mode: "none",
  acquisition_origin: "subscription",
  removal_policy: "unlink",
  playlist_id: null,
  playlist_name: null,
  syncs_into_own_playlist: false,
  discovery_playlist_id: null,
  discovery_playlist_name: null,
  last_synced_at: new Date().toISOString(),
  last_changes: { added: 2, removed: 1, replaced: 1 },
  last_error: null,
  available: true,
  limits: "Spotify lets Sonara read only playlists you own or collaborate on, with your own connected account. Metadata only: missing songs are looked for on YouTube.",
  behaviours: [],
};

const CHANGES = {
  items: [
    {
      run_id: "0193a2b4-0000-7000-8000-00000000r001",
      at: new Date().toISOString(),
      counts: { added: 2, removed: 1, reordered: 0, newly_available: 0, metadata_changed: 0, replaced: 1 },
      items: [
        { kind: "added", title: "Paper Boats", artist: "Aurora Fields", entry_id: "e4", position: 2 },
        { kind: "removed", title: "Low Tide", artist: "Kestrel", entry_id: "e3", position: 2 },
        { kind: "replaced", title: "Paper Boats", old_title: "Low Tide", artist: "Aurora Fields", entry_id: "e4", position: 2 },
      ],
      state: "completed",
      trigger: "scheduled",
      error: null,
      availability: null,
    },
  ],
  next_cursor: null,
};

test.describe("Sonara Watch: music videos and external playlists", () => {
  test.beforeEach(async ({ page }) => {
    await login(page);
  });

  test("watch a channel for new music videos and save a found video for later", async ({ page }) => {
    let channels: unknown[] = [];
    let created: Record<string, unknown> | null = null;
    let acted: Record<string, unknown> | null = null;
    await page.route("**/api/v1/watch/targets**", async (route) => {
      const request = route.request();
      if (request.method() === "POST") {
        created = request.postDataJSON() as Record<string, unknown>;
        const made = channel("Kestrel", "wishlist");
        channels = [made];
        return json(route, made, 201);
      }
      if (request.method() === "GET" && new URL(request.url()).pathname.endsWith("/watch/targets")) return json(route, { items: channels, next_cursor: null });
      return route.fallback();
    });
    await page.route("**/api/v1/watch/videos**", async (route) => {
      const request = route.request();
      if (request.method() === "POST" && request.url().includes("/action")) {
        acted = request.postDataJSON() as Record<string, unknown>;
        return json(route, { ...VIDEO, state: "wishlisted", message: "Saved for later.", actions: ["view_source", "dismiss"] });
      }
      return json(route, { items: [acted ? { ...VIDEO, state: "wishlisted", actions: ["view_source", "dismiss"] } : VIDEO], next_cursor: null });
    });

    await page.goto("/watch/videos");
    const nav = page.getByRole("navigation", { name: "Watch" });
    await expect(nav.getByRole("link", { name: "Music videos" })).toHaveAttribute("aria-current", "page");
    await expect(nav.getByRole("link", { name: "External playlists" })).toHaveAttribute("href", "/watch/playlists");
    await expect(page.getByText("You don’t watch any channels yet.")).toBeVisible();

    await page.getByRole("button", { name: "Watch a channel" }).click();
    const form = page.getByRole("form", { name: "Watch a channel" });
    await expect(form.getByText("latest uploads only, about 15", { exact: false })).toBeVisible();
    await form.getByRole("textbox", { name: "Channel link" }).fill("https://www.youtube.com/@kestrel");
    await form.getByRole("combobox", { name: "When a new video appears" }).click();
    await page.getByRole("option", { name: "Save it for later" }).click();
    await form.getByRole("checkbox", { name: "Official video" }).click();
    await noSeriousViolations(page, '[data-testid="watch-videos"]');
    await form.getByRole("button", { name: "Watch channel" }).click();

    const row = page.getByTestId("watched-channel");
    await expect(row.getByText("Kestrel", { exact: true })).toBeVisible();
    await expect(row.getByRole("link", { name: "YouTube channel" })).toHaveAttribute("href", `https://www.youtube.com/channel/${CHANNEL_ID}`);
    expect(created).toEqual({
      kind: "channel",
      subject: { channel_url: "https://www.youtube.com/@kestrel" },
      filters: { policy: "wishlist", exclude: ["short", "interview", "promo", "teaser", "reaction"], kinds: ["official"] },
    });

    const video = page.getByTestId("watch-video");
    await expect(video.getByRole("link", { name: /Kestrel - Low Tide \(Official Video\)/ })).toHaveAttribute("href", "https://www.youtube.com/watch?v=offic1al001");
    await expect(video.getByText("Official video", { exact: true })).toBeVisible();
    await video.getByRole("button", { name: "Save for later: Kestrel - Low Tide (Official Video)" }).click();
    await expect(video.getByText("Saved for later", { exact: true })).toBeVisible();
    expect(acted).toEqual({ action: "wishlist", params: {} });
  });

  test("set what an external playlist does with its changes and read its change history", async ({ page }) => {
    const patches: Record<string, unknown>[] = [];
    let current: Record<string, unknown> = { ...PLAYLIST };
    await page.route("**/api/v1/watch/playlists/external**", async (route) => {
      const request = route.request();
      const path = new URL(request.url()).pathname;
      if (path.endsWith("/changes")) return json(route, CHANGES);
      if (request.method() === "PATCH") {
        const body = request.postDataJSON() as Record<string, unknown>;
        patches.push(body);
        current = { ...current, ...body };
        return json(route, current);
      }
      return json(route, { items: [current], next_cursor: null });
    });

    await page.goto("/watch/playlists");
    await expect(page.getByRole("navigation", { name: "Watch" }).getByRole("link", { name: "External playlists" })).toHaveAttribute("aria-current", "page");
    const card = page.getByTestId("watched-playlist");
    await expect(card.getByRole("heading", { name: "Fresh Finds" })).toBeVisible();
    await expect(card.getByText("Spotify", { exact: true })).toBeVisible();
    await expect(card.getByText("only playlists you own or collaborate on", { exact: false })).toBeVisible();
    await expect(card.getByText("last sync: 2 added, 1 removed, 1 replaced", { exact: false })).toBeVisible();

    await card.getByRole("switch", { name: "Tell me what changes" }).click();
    await expect.poll(() => patches).toContainEqual({ notify_changes: true });
    await card.getByRole("combobox", { name: "Songs you don’t have" }).click();
    await page.getByRole("option", { name: "Add them to my wishlist" }).click();
    await expect.poll(() => patches).toContainEqual({ acquisition_mode: "wishlist" });

    await card.getByRole("button", { name: "Show the change history" }).click();
    const history = card.getByRole("list", { name: "Change history" });
    await expect(history.getByText("“Low Tide” replaced by “Paper Boats” by Aurora Fields")).toBeVisible();
    await expect(history.getByText("Added “Paper Boats” by Aurora Fields")).toBeVisible();
    await noSeriousViolations(page, '[data-testid="watch-playlists"]');
  });
});
