import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { Upgrades } from "@/components/quality/track/upgrades";
import type { TrackUpgrades, UpgradeCandidate, WatchEntry } from "@/lib/quality/upgrades";
import { AvailableUpgrades } from "./available-upgrades";
import { CandidateItem, candidateActions } from "./candidate-item";
import { MasteringList } from "./mastering-list";
import { QualityReviewQueue } from "./review-queue";
import { Watchlist } from "./watchlist";

let permissions: string[] = ["quality.use"];
const fns = vi.hoisted(() => ({
  list: vi.fn(),
  approve: vi.fn(),
  reject: vi.fn(),
  reviews: vi.fn(),
  decide: vi.fn(),
  watchlist: vi.fn(),
  budget: vi.fn(),
  trackCandidates: vi.fn(),
  track: vi.fn(),
  search: vi.fn(),
  monitor: vi.fn(),
  unmonitor: vi.fn(),
  pinMastering: vi.fn(),
}));

vi.mock("next/navigation", () => ({ useRouter: () => ({ push: vi.fn() }), usePathname: () => "/quality/upgrades", useSearchParams: () => new URLSearchParams() }));
vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));
vi.mock("@/lib/auth/auth-provider", () => ({ useCurrentUser: () => ({ id: "me", permissions }) }));
vi.mock("@/lib/quality/upgrades", async (original) => {
  const actual = await original<typeof import("@/lib/quality/upgrades")>();
  const wrap = Object.fromEntries(Object.entries(fns).map(([name, fn]) => [name, (...args: unknown[]) => fn(...args)]));
  return { ...actual, upgradesApi: { ...actual.upgradesApi, ...wrap } };
});

const TRACK = "0193a2b4-0000-7000-8000-0000000000aa";

function candidate(over: Partial<UpgradeCandidate> = {}): UpgradeCandidate {
  return {
    id: "0193a2b4-0000-7000-8000-000000000001",
    track_id: TRACK,
    track: { id: TRACK, title: "Night Drive", artist: "Mira Vale", primary_audio_file_id: "cur" },
    watch_id: null,
    source: "provider",
    provider: "internet_archive",
    source_key: "internet_archive:track:nightdrive/night-drive.flac",
    url: "https://archive.org/download/nightdrive/night-drive.flac",
    title: "Night Drive",
    claimed: { codec: "flac", lossless: true, bit_depth: 24, sample_rate_hz: 96000, provider: "internet_archive" },
    match: { verdict: "same", confidence: 1, mastering: "unknown", method: "title_duration", reasons: [] },
    measured: {},
    improvement: { assessed: true, eligible: true, tier: { key: "lossless", label: "Lossless", rank: 0, kind: "preferred" }, current_tier: { key: "mp3", label: "MP3", rank: 2, kind: "temporary" }, reasons: ["It's in a better tier."] },
    state: "found",
    reason: null,
    review_reason: null,
    awaiting_approval: false,
    rejected_permanently: false,
    decided_by_id: null,
    decided_at: null,
    audio_file_id: null,
    related_track_id: null,
    download_job_id: null,
    inbox_item_id: null,
    expires_at: null,
    created_at: "2026-12-01T10:00:00Z",
    updated_at: "2026-12-01T10:00:00Z",
    ...over,
  };
}

function entry(over: Partial<WatchEntry> = {}): WatchEntry {
  return {
    id: "0193a2b4-0000-7000-8000-0000000000e1",
    track_id: TRACK,
    track: { id: TRACK, title: "Night Drive", artist: "Mira Vale" },
    status: "active",
    reason: "temporary_fallback",
    target_tier_rank: null,
    requested_by_id: null,
    requested_profile_id: null,
    collection_id: null,
    request_only: false,
    attempts: 2,
    empty_searches: 2,
    last_searched_at: "2026-12-01T10:00:00Z",
    next_search_at: "2026-12-03T10:00:00Z",
    failure: null,
    deferred_reason: null,
    stopped_reason: null,
    monitoring: "manual",
    upgrade_available: false,
    created_at: "2026-11-30T10:00:00Z",
    updated_at: "2026-12-01T10:00:00Z",
    ...over,
  };
}

const job = { id: "j1", kind: "search", state: "queued", waiting_for: null };

function wrap(node: ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={client}>{node}</QueryClientProvider>);
}

beforeEach(() => {
  permissions = ["quality.use"];
  for (const fn of Object.values(fns)) fn.mockReset();
});

describe("what a person may do with a candidate", () => {
  const who = (...p: string[]) => ({ permissions: p }) as never;

  it("lets anyone with quality.use reject once, and only managers approve or reject for good", () => {
    expect(candidateActions(who("quality.use"), candidate())).toMatchObject({ approve: false, reject: true, rejectForGood: false });
    expect(candidateActions(who("quality.use", "quality.manage", "acquisition.request"), candidate())).toMatchObject({ approve: true, reject: true, rejectForGood: true, approveNote: null });
  });

  it("needs permission to request acquisitions to approve a download, and sends duplicates to Duplicates", () => {
    const manager = who("quality.use", "quality.manage");
    expect(candidateActions(manager, candidate())).toMatchObject({ approve: false, approveNote: "Approving downloads a file: it needs permission to request acquisitions." });
    expect(candidateActions(manager, candidate({ source: "library" })).approve).toBe(true);
    expect(candidateActions(manager, candidate({ source: "duplicate" }))).toMatchObject({ approve: false, approveNote: "This better copy is another track: merge the two in Duplicates." });
  });

  it("never offers approving another recording or a closed candidate", () => {
    const all = who("quality.use", "quality.manage", "acquisition.request");
    expect(candidateActions(all, candidate({ match: { verdict: "different" } })).approve).toBe(false);
    expect(candidateActions(all, candidate({ state: "excluded" }))).toMatchObject({ approve: false, reject: false });
    expect(candidateActions(all, candidate({ state: "review" })).keepBoth).toBe(true);
  });

  it("leaves declining a downloaded file that waits for approval to managers", () => {
    const waiting = candidate({ state: "review", awaiting_approval: true });
    expect(candidateActions(who("quality.use"), waiting).reject).toBe(false);
    expect(candidateActions(who("quality.use", "quality.manage"), waiting).reject).toBe(true);
    expect(candidateActions(who("quality.use"), candidate({ state: "review" })).reject).toBe(true);
  });
});

describe("Available upgrades", () => {
  it("lists candidates with their claims labelled claimed, and rejects one", async () => {
    fns.list.mockResolvedValue({ items: [candidate()], next_cursor: null });
    fns.reject.mockResolvedValue(candidate({ state: "rejected" }));
    wrap(<AvailableUpgrades />);
    const item = await screen.findByTestId("upgrade-candidate");
    expect(fns.list).toHaveBeenCalledWith({ state: "found", cursor: null, limit: 50 });
    expect(within(item).getByText("FLAC · 24-bit · 96 kHz (claimed, not measured)")).toBeInTheDocument();
    expect(within(item).getByText(/Lossless \(preferred\); the current file is MP3 \(temporary\)/)).toBeInTheDocument();
    expect(within(item).getByText("This recording · Mastering not compared yet")).toBeInTheDocument();
    expect(within(item).queryByRole("button", { name: /Approve upgrade/ })).not.toBeInTheDocument();
    expect(screen.getByRole("link", { name: /Review queue/ })).toHaveAttribute("href", "/quality/reviews");
    await userEvent.click(within(item).getByRole("button", { name: "Reject" }));
    await waitFor(() => expect(fns.reject).toHaveBeenCalledWith(candidate().id, { permanently: false }));
  });

  it("says so when there's nothing to offer", async () => {
    fns.list.mockResolvedValue({ items: [], next_cursor: null });
    wrap(<AvailableUpgrades />);
    expect(await screen.findByText("No upgrades available")).toBeInTheDocument();
  });

  it("shows what the profile's mastering preference says, including what isn't known", () => {
    const note = "The profile prefers the original mastering; whether this one is isn't known. Its title doesn't say (that doesn't make it the original).";
    const unknown = candidate({ improvement: { ...candidate().improvement, mastering_preference: { preference: "original", candidate: null, current: "original", wanted: null, effect: "none", note } } });
    const { unmount } = render(<ul><CandidateItem candidate={unknown} /></ul>);
    expect(screen.getByText("Preferred mastering")).toBeInTheDocument();
    expect(screen.getByText(note)).toBeInTheDocument();
    unmount();
    // when the note is the reason itself (set aside or held for review), it isn't repeated
    const reason = "It's a remaster; the profile prefers the original mastering, which the current file is.";
    const excluded = candidate({ state: "excluded", reason, improvement: { ...candidate().improvement, mastering_preference: { preference: "original", candidate: "remastered", current: "original", wanted: false, effect: "exclude", note: reason } } });
    render(<ul><CandidateItem candidate={excluded} /></ul>);
    expect(screen.getAllByText(reason)).toHaveLength(1);
    expect(screen.queryByText("Preferred mastering")).not.toBeInTheDocument();
  });
});

describe("the review queue", () => {
  it("approves, keeps both and rejects for good through review decisions", async () => {
    permissions = ["quality.use", "quality.manage", "acquisition.request"];
    const review = candidate({ state: "review", review_reason: "mastering_different", match: { verdict: "review", mastering: "different" }, title: "Night Drive (2015 Remaster)" });
    fns.reviews.mockResolvedValue({ items: [review], next_cursor: null });
    fns.decide.mockResolvedValue({ candidate: { ...review, state: "approved" }, job });
    wrap(<QualityReviewQueue />);
    const item = await screen.findByTestId("quality-review-item");
    expect(within(item).getByText("Another mastering", { selector: "span" })).toBeInTheDocument();
    await userEvent.click(within(item).getByRole("button", { name: /Approve upgrade/ }));
    await waitFor(() => expect(fns.decide).toHaveBeenCalledWith(review.id, { decision: "approve" }));
    await userEvent.click(within(item).getByRole("button", { name: /Keep both/ }));
    await waitFor(() => expect(fns.decide).toHaveBeenCalledWith(review.id, { decision: "keep_both" }));
    await userEvent.click(within(item).getByRole("button", { name: "Reject for good" }));
    await userEvent.click(await screen.findByRole("button", { name: "Reject for good" }));
    await waitFor(() => expect(fns.decide).toHaveBeenCalledWith(review.id, { decision: "reject_permanently" }));
  });

  it("filters by why a candidate waits", async () => {
    fns.reviews.mockResolvedValue({ items: [], next_cursor: null });
    wrap(<QualityReviewQueue />);
    expect(await screen.findByText("Nothing to review")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("tab", { name: "From the Inbox" }));
    await waitFor(() => expect(fns.reviews).toHaveBeenLastCalledWith({ reason: "inbox", cursor: null, limit: 50 }));
  });
});

describe("Mastering comparison", () => {
  it("opens files on the server side by side and says when a download can't be compared yet", async () => {
    fns.reviews.mockResolvedValue({
      items: [
        candidate({ id: "a", state: "review", review_reason: "mastering_different", source: "library", audio_file_id: "other", match: { verdict: "same", mastering: "different" } }),
        candidate({ id: "b", state: "review", review_reason: "mastering_different", match: { verdict: "review", mastering: "different" } }),
      ],
      next_cursor: null,
    });
    wrap(<MasteringList />);
    const items = await screen.findAllByTestId("mastering-item");
    expect(fns.reviews).toHaveBeenCalledWith({ reason: "mastering_different", cursor: null, limit: 50 });
    expect(within(items[0]).getByRole("link", { name: /Compare side by side/ })).toHaveAttribute("href", "/quality/compare?audio_file_id=cur&audio_file_id=other");
    expect(within(items[1]).getByText("Its mastering is measured once it’s downloaded.")).toBeInTheDocument();
  });
});

describe("the Quality watchlist", () => {
  it("lists entries with their searches and starts a search", async () => {
    fns.watchlist.mockResolvedValue({ items: [entry({ request_only: true, failure: { reason: "providers_failed", providers: { youtube: "error" } } })], next_cursor: null });
    fns.search.mockResolvedValue({ job });
    wrap(<Watchlist />);
    const item = await screen.findByTestId("watch-entry");
    expect(fns.watchlist).toHaveBeenCalledWith({ status: "active", cursor: null, limit: 50 });
    expect(within(item).getByText("Temporary fallback")).toBeInTheDocument();
    expect(within(item).getByText("Request only")).toBeInTheDocument();
    expect(within(item).getByText(/2 found nothing new in a row/)).toBeInTheDocument();
    expect(within(item).getByText(/couldn’t reach YouTube/)).toBeInTheDocument();
    expect(screen.queryByTestId("search-budget")).not.toBeInTheDocument(); // the budget is for managers
    await userEvent.click(within(item).getByRole("button", { name: /Search now/ }));
    await waitFor(() => expect(fns.search).toHaveBeenCalledWith(TRACK));
  });

  it("shows managers today's search budget and providers that asked to slow down", async () => {
    permissions = ["quality.use", "quality.manage"];
    fns.watchlist.mockResolvedValue({ items: [], next_cursor: null });
    fns.budget.mockResolvedValue({ searches_left: 12, searches_per_day: 200, used_today: 188, searches_per_run: 20, monitoring_enabled: true, auto_upgrade_enabled: false, resets_at: "2026-12-05T00:00:00Z",
      per_provider: { internet_archive: { searches_today: 3, searchable: true, blocked_until: "2026-12-04T10:15:00Z", last_outcome: "rate_limited" } } });  // prettier-ignore
    wrap(<Watchlist />);
    const budget = await screen.findByTestId("search-budget");
    expect(budget).toHaveTextContent("12 of 200 searches left today");
    expect(budget).toHaveTextContent("Internet Archive asked Sonara to slow down");
  });
});

describe("the track's Upgrades part", () => {
  const state = (over: Partial<TrackUpgrades> = {}): TrackUpgrades => ({ track_id: TRACK, monitoring: "off", pinned_mastering: null, upgrade_available: false, accepted_permanently: false, watch: null, ...over });

  it("is available, shows monitoring and candidates, and turns monitoring on", async () => {
    expect(Upgrades.available).toBe(true);
    fns.track.mockResolvedValue(state());
    fns.trackCandidates.mockResolvedValue({ items: [candidate(), candidate({ id: "x", state: "excluded", reason: "It's another version (live), not this recording." })], next_cursor: null });
    fns.monitor.mockResolvedValue(entry());
    wrap(<Upgrades.Component trackId={TRACK} title="Night Drive" />);
    const part = await screen.findByTestId("track-upgrades");
    expect(within(part).getByText("Not monitored")).toBeInTheDocument();
    expect(within(part).getAllByTestId("upgrade-candidate")).toHaveLength(2);
    expect(within(part).getByText("1 other candidate (set aside, rejected or done)")).toBeInTheDocument();
    expect(within(part).queryByRole("button", { name: /Pin current mastering/ })).not.toBeInTheDocument();
    expect(within(part).queryByRole("button", { name: /Allow automatic upgrades/ })).not.toBeInTheDocument();
    await userEvent.click(within(part).getByRole("button", { name: /Enable monitoring/ }));
    await waitFor(() => expect(fns.monitor).toHaveBeenCalledWith(TRACK, "manual"));
  });

  it("lets managers pin the mastering and allow automatic upgrades, and turns monitoring off", async () => {
    permissions = ["quality.use", "quality.manage"];
    fns.track.mockResolvedValue(state({ monitoring: "manual", watch: entry() }));
    fns.trackCandidates.mockResolvedValue({ items: [], next_cursor: null });
    fns.pinMastering.mockResolvedValue(state({ pinned_mastering: "file:cur" }));
    fns.unmonitor.mockResolvedValue(undefined);
    fns.search.mockResolvedValue({ job: { ...job, waiting_for: "budget" } });
    wrap(<Upgrades.Component trackId={TRACK} title="Night Drive" />);
    const part = await screen.findByTestId("track-upgrades");
    expect(within(part).getByText("No better file found yet.")).toBeInTheDocument();
    await userEvent.click(within(part).getByRole("button", { name: /Pin current mastering/ }));
    await waitFor(() => expect(fns.pinMastering).toHaveBeenCalledWith(TRACK, "current"));
    await userEvent.click(within(part).getByRole("button", { name: /Search for upgrade/ }));
    await waitFor(() => expect(fns.search).toHaveBeenCalledWith(TRACK));
    await userEvent.click(within(part).getByRole("button", { name: /Disable monitoring/ }));
    await waitFor(() => expect(fns.unmonitor).toHaveBeenCalledWith(TRACK));
    expect(within(part).getByRole("button", { name: /Allow automatic upgrades/ })).toBeInTheDocument();
  });

  it("offers turning monitoring off only to those the server lets do it", async () => {
    fns.trackCandidates.mockResolvedValue({ items: [], next_cursor: null });
    // automatic upgrades a manager allowed
    fns.track.mockResolvedValue(state({ monitoring: "auto", watch: entry({ requested_by_id: "me", monitoring: "auto" }) }));
    const { unmount } = wrap(<Upgrades.Component trackId={TRACK} title="Night Drive" />);
    let part = await screen.findByTestId("track-upgrades");
    expect(within(part).queryByRole("button", { name: /Disable monitoring/ })).not.toBeInTheDocument();
    expect(within(part).getByText(/Automatic upgrades were allowed by someone who manages Quality/)).toBeInTheDocument();
    unmount();
    // someone else's request
    fns.track.mockResolvedValue(state({ monitoring: "manual", watch: entry({ requested_by_id: "someone-else" }) }));
    const other = wrap(<Upgrades.Component trackId={TRACK} title="Night Drive" />);
    part = await screen.findByTestId("track-upgrades");
    expect(within(part).queryByRole("button", { name: /Disable monitoring/ })).not.toBeInTheDocument();
    expect(within(part).getByText(/Someone else asked Sonara to watch this recording/)).toBeInTheDocument();
    other.unmount();
    // their own request
    fns.track.mockResolvedValue(state({ monitoring: "manual", watch: entry({ requested_by_id: "me" }) }));
    wrap(<Upgrades.Component trackId={TRACK} title="Night Drive" />);
    part = await screen.findByTestId("track-upgrades");
    expect(within(part).getByRole("button", { name: /Disable monitoring/ })).toBeInTheDocument();
  });

  it("offers no searching once the current file was accepted permanently", async () => {
    fns.track.mockResolvedValue(state({ accepted_permanently: true }));
    fns.trackCandidates.mockResolvedValue({ items: [], next_cursor: null });
    wrap(<Upgrades.Component trackId={TRACK} title="Night Drive" />);
    expect(await screen.findByText(/accepted permanently/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Search for upgrade/ })).not.toBeInTheDocument();
  });
});
