import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { CacheEntry, StorageLocation, UsageReport } from "@/lib/storage/types";
import { CachePage } from "./cache-page";
import { LocationDetailPage } from "./location-detail";
import { StorageOverviewPage } from "./storage-overview";
import { UsagePage } from "./usage-page";

const api = vi.hoisted(() => ({
  flavors: vi.fn(),
  locations: vi.fn(),
  location: vi.fn(),
  health: vi.fn(),
  cache: vi.fn(),
  cacheEntries: vi.fn(),
  cachePolicies: vi.fn(),
  pin: vi.fn(),
  unpin: vi.fn(),
  evict: vi.fn(),
  usage: vi.fn(),
  providers: vi.fn(),
  deleteLocation: vi.fn(),
  directCheck: vi.fn(),
  mediaOrigins: vi.fn(),
  configureCors: vi.fn(),
  updateLocation: vi.fn(),
}));
const probe = vi.hoisted(() => vi.fn());
const settings = vi.hoisted(() => ({ get: vi.fn(), put: vi.fn() }));
const toasts = vi.hoisted(() => ({ success: vi.fn(), error: vi.fn() }));

// Its own tests are in components/insights
vi.mock("@/components/insights/insights-link", () => ({ InsightsLink: () => null }));
vi.mock("sonner", () => ({ toast: toasts }));
vi.mock("./direct-check", () => ({ probeAudio: probe }));
vi.mock("next/navigation", () => ({ useRouter: () => ({ push: vi.fn() }), usePathname: () => "/settings/storage" }));
vi.mock("@/lib/storage/api", async (importOriginal) => ({ ...(await importOriginal<typeof import("@/lib/storage/api")>()), storageApi: api }));
vi.mock("@/lib/api/endpoints", async (importOriginal) => ({ ...(await importOriginal<typeof import("@/lib/api/endpoints")>()), settingsApi: settings }));

const STORAGE_SETTINGS = {
  allow_private_endpoints: false,
  default_url_expiry_s: 300,
  health_check_interval_s: 300,
  failure_threshold: 3,
  circuit_base_s: 30,
  circuit_max_s: 900,
  staging_max_gb: 10,
  background_fetch_daily_gb: 50,
  default_scan_rps: 20,
  integrity_daily_sample: 50,
  verify_by_readback: true,
  remote_backups_include_secret_key: false,
};
const CACHE_SETTINGS = { enabled: true, max_size_gb: 20, min_free_gb: 5, expiration_days: 30, eviction: "lru", cache_on_play: true, prefetch: true, prefetch_interval_minutes: 60, max_concurrent_downloads: 2, auto_cleanup: true, max_item_mb: 2048 };

function location(over: Partial<StorageLocation> = {}): StorageLocation {
  return {
    id: "loc1",
    name: "Music on R2",
    purpose: "library",
    provider: { id: "prov1", name: "Cloudflare R2", kind: "s3", flavor: "r2" },
    bucket: "my-music",
    prefix: "library/",
    base_path: null,
    mode: "read_only",
    enabled: true,
    quota_bytes: 100 * 1024 ** 3,
    priority: 100,
    tier: "warm",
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
    health: { status: "healthy", checked_at: new Date().toISOString(), error: null, unavailable_since: null },
    capabilities: { list: true, read: true, presigned_urls: true, cors_config: true },
    used_bytes: 20 * 1024 ** 3,
    object_count: 1200,
    usage_checked_at: new Date().toISOString(),
    library_root: { id: "root1", name: "Main" },
    events: { enabled: false, configured: false },
    last_test_at: new Date().toISOString(),
    last_test_ok: true,
    created_at: "2026-11-01T00:00:00Z",
    ...over,
  };
}

function wrap(children: ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={client}>{children}</QueryClientProvider>);
}

beforeEach(() => {
  for (const fn of [...Object.values(api), ...Object.values(settings), probe]) fn.mockReset();
  api.flavors.mockResolvedValue({ items: [] });
  settings.get.mockImplementation(async (group: string) => (group === "storage" ? STORAGE_SETTINGS : CACHE_SETTINGS));
});

describe("storage overview", () => {
  it("says music is stored on this server when nothing else is configured", async () => {
    api.locations.mockResolvedValue({ items: [] });
    wrap(<StorageOverviewPage />);
    expect(await screen.findByText("Music is stored on this server")).toBeInTheDocument();
    expect(await screen.findByRole("heading", { name: "Storage settings" })).toBeInTheDocument();
  });

  it("lists locations with health and usage, and alerts for unavailable ones and quotas", async () => {
    api.locations.mockResolvedValue({
      items: [
        location({ id: "a", name: "R2", health: { status: "unavailable", checked_at: null, error: "Connection refused", unavailable_since: new Date(Date.now() - 3_600_000).toISOString() } }),
        location({ id: "b", name: "B2", used_bytes: 200 * 1024 ** 3, library_root: null }),
        location({ id: "c", name: "Main", provider: { id: "builtin", name: "This server", kind: "local", flavor: "disk" }, bucket: null, prefix: "", base_path: "/data/music", quota_bytes: null }),
      ],
    });
    wrap(<StorageOverviewPage />);
    const list = await screen.findByRole("list", { name: "Storage locations" });
    expect(within(list).getAllByTestId("storage-location")).toHaveLength(3);
    expect(within(list).getByRole("link", { name: "R2" })).toHaveAttribute("href", "/settings/storage/locations/a");
    expect(screen.getByTestId("storage-alert-unavailable")).toHaveTextContent("R2 became unavailable 1 hour ago: Connection refused");
    expect(screen.getByTestId("storage-alert-quota")).toHaveTextContent("B2 is over its quota");
    expect(screen.queryByTestId("storage-local-only")).not.toBeInTheDocument();
    expect(within(list).getByText("/data/music")).toBeInTheDocument();
  });
});

describe("location page", () => {
  it("shows health, usage and capabilities, and explains what still uses it when deleting fails", async () => {
    const user = userEvent.setup();
    api.location.mockResolvedValue(location());
    api.health.mockResolvedValue({ items: [{ checked_at: new Date().toISOString(), ok: true, latency_ms: 120, error_kind: null, message: null }] });
    const { ApiError } = await import("@/lib/api/errors");
    api.deleteLocation.mockRejectedValue(new ApiError({ status: 409, code: "conflict", message: "In use", details: { references: { library_root: { id: "root1", name: "Main" }, copies: 0, cache_entries: 4, rules: 0, jobs: 0 } } }));
    wrap(<LocationDetailPage id="loc1" />);
    expect(await screen.findByRole("heading", { name: "Music on R2" })).toBeInTheDocument();
    expect(screen.getByTestId("detail-health")).toHaveTextContent("Healthy");
    expect(await screen.findByTestId("health-chart")).toBeInTheDocument();
    expect(screen.getByTestId("capabilities")).toHaveTextContent("Signed links (direct playback)");
    expect(screen.getByTestId("location-disable")).toBeInTheDocument();
    await user.click(screen.getByTestId("location-delete"));
    await user.click(within(await screen.findByRole("alertdialog")).getByRole("button", { name: "Delete location" }));
    const refs = await screen.findByTestId("location-references");
    expect(refs).toHaveTextContent("It backs the library folder “Main”.");
    expect(refs).toHaveTextContent("4 cached files came from there.");
  });

  it("explains a blocked direct check from the web and sets the bucket's CORS addresses", async () => {
    const user = userEvent.setup();
    const capability = (enforcement: "strict" | "estimated", note: string) => ({ available: true, enforcement, metering: enforcement === "strict" ? ("exact" as const) : ("estimated" as const), revocable: enforcement === "strict", single_use: false as const, uses_server_bandwidth: enforcement === "strict", active: enforcement === "estimated", note });
    const enforcement = { direct: capability("estimated", "Anyone who has a link can use it again until it expires; it can't be revoked. CORS settings aren't access control."), proxied: capability("strict", "Every byte passes through Sonara."), gateway: null, mode: "direct", effective: "estimated" as const };
    api.location.mockResolvedValue(location({ mode: "read_write", streaming_mode: "direct", enforcement }));
    api.health.mockResolvedValue({ items: [] });
    api.directCheck.mockResolvedValue({ url: "https://my-music.r2.example.com/.sonara-check.wav?sig=1", expires_at: new Date().toISOString() });
    api.mediaOrigins.mockResolvedValue({ origins: ["https://my-music.r2.example.com"] });
    api.configureCors.mockResolvedValue({ ok: true, detail: "GET and HEAD are allowed from http://localhost:3000, http://192.168.1.5:8080." });
    probe.mockResolvedValue("csp");
    wrap(<LocationDetailPage id="loc1" />);
    await user.click(await screen.findByRole("tab", { name: "Streaming" }));
    // direct streaming's limits are spelled out: estimated, links can't be revoked, CORS isn't access control
    const limits = await screen.findByTestId("location-enforcement");
    expect(limits).toHaveTextContent("Transfer limits on this location: Estimated");
    expect(limits).toHaveTextContent("until it expires");
    await user.click(await screen.findByTestId("direct-check-run"));
    const help = await screen.findByTestId("csp-help");
    // Sonara lists the address now: the page only needs reloading (no environment variable to set).
    expect(await within(help).findByTestId("csp-reload")).toBeInTheDocument();
    expect(within(help).getByTestId("csp-value")).toHaveTextContent("https://my-music.r2.example.com");

    const cors = screen.getByTestId("cors-settings");
    const field = within(cors).getByLabelText("Addresses you open Sonara from");
    expect(field).toHaveValue(window.location.origin);
    await user.clear(field);
    await user.type(field, "music.example.com");
    await user.click(within(cors).getByRole("button", { name: /Configure CORS/ }));
    expect(within(cors).getByRole("alert")).toHaveTextContent("“music.example.com” isn’t an address");
    expect(api.configureCors).not.toHaveBeenCalled();
    await user.clear(field);
    await user.type(field, `${window.location.origin} http://192.168.1.5:8080/`);
    await user.click(within(cors).getByRole("button", { name: /Configure CORS/ }));
    await waitFor(() => expect(api.configureCors).toHaveBeenCalledWith("loc1", [window.location.origin, "http://192.168.1.5:8080"]));
    expect(await within(cors).findByRole("status")).toHaveTextContent("GET and HEAD are allowed from");
  });

  it("says to choose direct streaming when a proxied location's address is blocked", async () => {
    const user = userEvent.setup();
    api.location.mockResolvedValue(location({ streaming_mode: "proxied" }));
    api.health.mockResolvedValue({ items: [] });
    api.directCheck.mockResolvedValue({ url: "https://my-music.r2.example.com/.sonara-check.wav?sig=1", expires_at: new Date().toISOString() });
    api.mediaOrigins.mockResolvedValue({ origins: [] });
    probe.mockResolvedValue("csp");
    wrap(<LocationDetailPage id="loc1" />);
    await user.click(await screen.findByRole("tab", { name: "Streaming" }));
    await user.click(await screen.findByTestId("direct-check-run"));
    expect(await screen.findByText(/Choose direct or automatic streaming above and save/)).toBeInTheDocument();
    // Read-only locations never get their bucket settings changed.
    expect(screen.queryByTestId("cors-settings")).not.toBeInTheDocument();
  });

  it("gives the CORS rule to add by hand when the keys can't set it (an R2 token with object permissions)", async () => {
    const user = userEvent.setup();
    api.location.mockResolvedValue(location({ mode: "read_write", capabilities: { list: true, read: true, presigned_urls: true, cors_config: false } }));
    api.health.mockResolvedValue({ items: [] });
    wrap(<LocationDetailPage id="loc1" />);
    await user.click(await screen.findByRole("tab", { name: "Streaming" }));
    const help = await screen.findByTestId("cors-help");
    expect(screen.queryByTestId("cors-settings")).not.toBeInTheDocument();
    expect(help).toHaveTextContent("Admin Read & Write");
    expect(help).toHaveTextContent("R2 → your bucket → Settings → CORS policy");
    const rule = JSON.parse(within(help).getByTestId("cors-rule").textContent ?? "[]") as { AllowedOrigins: string[]; AllowedMethods: string[] }[];
    expect(rule[0]).toMatchObject({ AllowedOrigins: [window.location.origin], AllowedMethods: ["GET", "HEAD"] });
    expect(within(help).getByRole("button", { name: "Copy the CORS rule" })).toBeInTheDocument();
  });

  it("makes a location backup-only (Phase 36), never a library one", async () => {
    const user = userEvent.setup();
    api.location.mockResolvedValue(location({ purpose: "general", playback_allowed: true }));
    api.health.mockResolvedValue({ items: [] });
    api.updateLocation.mockImplementation(async (_id: string, body: { playback_allowed: boolean }) => location({ purpose: "general", playback_allowed: body.playback_allowed }));
    wrap(<LocationDetailPage id="loc1" />);
    await user.click(await screen.findByRole("tab", { name: "Streaming" }));
    const row = await screen.findByTestId("playback-allowed");
    const toggle = within(row).getByRole("switch", { name: "Playback may read from here" });
    expect(toggle).toBeChecked();
    await user.click(toggle);
    await waitFor(() => expect(api.updateLocation).toHaveBeenCalledWith("loc1", { playback_allowed: false }));
    expect(toasts.success).toHaveBeenCalledWith("This location is now backup-only: playback won’t read from it.");
  });

  it("keeps a library location playable, and hides the switch from older servers", async () => {
    const user = userEvent.setup();
    api.location.mockResolvedValue(location({ purpose: "library", playback_allowed: true }));
    api.health.mockResolvedValue({ items: [] });
    const { unmount } = wrap(<LocationDetailPage id="loc1" />);
    await user.click(await screen.findByRole("tab", { name: "Streaming" }));
    expect(within(await screen.findByTestId("playback-allowed")).getByRole("switch")).toBeDisabled();
    unmount();
    api.location.mockResolvedValue(location());
    wrap(<LocationDetailPage id="loc1" />);
    await user.click(await screen.findByRole("tab", { name: "Streaming" }));
    await screen.findByTestId("direct-check-run");
    expect(screen.queryByTestId("playback-allowed")).not.toBeInTheDocument();
  });

  it("can't be enabled before a passing test", async () => {
    api.location.mockResolvedValue(location({ enabled: false, last_test_at: null, last_test_ok: null }));
    api.health.mockResolvedValue({ items: [] });
    wrap(<LocationDetailPage id="loc1" />);
    expect(await screen.findByTestId("location-enable")).toBeDisabled();
    expect(screen.getByTestId("enable-reason")).toHaveTextContent("Test the connection first.");
  });
});

describe("cache page", () => {
  const entry = (over: Partial<CacheEntry>): CacheEntry => ({
    id: "e1",
    asset_type: "audio",
    asset_id: "f1",
    track: { id: "t1", title: "Song One", artists: ["Artist"], album: "Album" },
    size_bytes: 8 * 1024 ** 2,
    state: "ready",
    pinned: false,
    reason: "played",
    hits: 3,
    last_access_at: new Date().toISOString(),
    created_at: new Date().toISOString(),
    expires_at: null,
    ...over,
  });

  it("pins and unpins entries by track", async () => {
    const user = userEvent.setup();
    api.cache.mockResolvedValue({ enabled: true, used_bytes: 1024 ** 3, max_bytes: 20 * 1024 ** 3, free_bytes: 50 * 1024 ** 3, entries: 2, pinned: 1, downloading: 0, hit_ratio_7d: 0.8 });
    api.cachePolicies.mockResolvedValue({ items: [] });
    api.cacheEntries.mockResolvedValue({ items: [entry({}), entry({ id: "e2", track: { id: "t2", title: "Song Two", artists: [], album: null }, pinned: true })], next_cursor: null });
    api.pin.mockResolvedValue({ pinned: 1, queued: 0 });
    api.unpin.mockResolvedValue({ unpinned: 1 });
    wrap(<CachePage />);
    const list = await screen.findByTestId("cache-entries");
    await user.click(within(list).getByRole("button", { name: "Pin Song One" }));
    await waitFor(() => expect(api.pin).toHaveBeenCalledWith({ track_ids: ["t1"] }));
    await user.click(within(list).getByRole("button", { name: "Unpin Song Two" }));
    await waitFor(() => expect(api.unpin).toHaveBeenCalledWith({ track_ids: ["t2"] }));
    expect(await screen.findByTestId("cache-summary")).toHaveTextContent("80%");
  });
});

describe("usage page", () => {
  it("labels every cost as estimated", async () => {
    const day = { stored_bytes: 10 * 1024 ** 3, uploaded_bytes: 0, downloaded_bytes: 1024 ** 3, requests_class_a: 10, requests_class_b: 500, cache_hits: 9, cache_misses: 1, replication_bytes: 0, migration_bytes: 0, estimated_cost: 0.05 };
    const report: UsageReport = {
      currency: "USD",
      estimated: true,
      cache_hit_ratio: 0.9,
      locations: [
        {
          location: { id: "loc1", name: "Music on R2", tier: "warm" },
          days: [{ day: "2026-11-29", ...day }, { day: "2026-11-30", ...day }],
          totals: { ...day, estimated_cost: 0.1 },
          month_to_date_estimate: 1.5,
          projected_month_estimate: 1.55,
          thresholds: { monthly_cost_warning: 5, restrict_background: true },
          background_restricted: false,
          restricted_reason: null,
        },
      ],
    };
    api.locations.mockResolvedValue({ items: [location()] });
    api.providers.mockResolvedValue({ items: [] });
    api.usage.mockResolvedValue(report);
    wrap(<UsagePage />);
    expect(await screen.findByTestId("usage-estimated-note")).toHaveTextContent("Estimated costs use your prices; Sonara can’t see your bill.");
    const card = await screen.findByTestId("location-usage-card");
    expect(within(card).getByTestId("usage-estimates")).toHaveTextContent("Estimated, this billing period$1.50");
    expect(within(card).getByRole("figure", { name: "Estimated cost per day" })).toBeInTheDocument();
    expect(api.usage).toHaveBeenCalledWith({ period: "month", location_id: undefined, start: undefined, end: undefined });
    // an older server's report (no Cloud Usage sections) still shows the totals it has
    expect(screen.getByTestId("usage-totals")).toHaveTextContent("90%");
  });
});
