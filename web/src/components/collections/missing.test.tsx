import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { MissingRecording, PreviewResult, ReviewItem } from "@/lib/collections/missing";
import type { Collection } from "@/lib/collections/types";
import { AcquisitionHistory } from "./acquisition-history";
import { CompletionPreviewDialog } from "./completion-preview-dialog";
import { MissingRecordings } from "./missing-recordings";
import { ReviewQueue } from "./review-queue";

let permissions = ["collections.use", "acquisition.request"];
let search = new URLSearchParams();
const list = vi.fn();
const counts = vi.fn();
const act = vi.fn();
const bulk = vi.fn();
const preview = vi.fn();
const confirm = vi.fn();
const review = vi.fn();
const reviewCounts = vi.fn();
const history = vi.fn();
const job = vi.fn();
const getCollection = vi.fn();
const post = vi.fn();

vi.mock("next/navigation", () => ({
  useRouter: () => ({ push: vi.fn(), replace: vi.fn() }),
  useSearchParams: () => search,
  usePathname: () => "/collections/missing",
}));
vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn(), warning: vi.fn() } }));
vi.mock("@/lib/auth/auth-provider", () => ({ useCurrentUser: () => ({ id: "me", permissions }) }));
vi.mock("@/lib/api/client", () => ({ api: { post: (...a: unknown[]) => post(...a), get: vi.fn(), patch: vi.fn(), put: vi.fn(), delete: vi.fn() } }));
vi.mock("@/lib/collections/missing", async (original) => {
  const actual = await original<typeof import("@/lib/collections/missing")>();
  return {
    ...actual,
    missingApi: {
      ...actual.missingApi,
      list: (p: unknown) => list(p),
      counts: (c: unknown) => counts(c),
      act: (id: string, a: string) => act(id, a),
      bulk: (ids: string[], a: string) => bulk(ids, a),
      preview: (id: string) => preview(id),
      confirm: (id: string) => confirm(id),
      review: (p: unknown) => review(p),
      reviewCounts: () => reviewCounts(),
      history: (p: unknown) => history(p),
    },
  };
});
vi.mock("@/lib/collections/api", async (original) => {
  const actual = await original<typeof import("@/lib/collections/api")>();
  return { ...actual, collectionsApi: { ...actual.collectionsApi, job: (id: string) => job(id), get: (id: string) => getCollection(id) } };
});

const ID = "0193a2b4-0000-7000-8000-000000000001";
const CID = "0193a2b4-0000-7000-8000-0000000000c1";

function row(over: Partial<MissingRecording> = {}): MissingRecording {
  return {
    id: ID,
    identity_key: "isrc:USRC17607839",
    title: "Mirage",
    artist_name: "Desert Lights",
    release_title: "Dunes",
    length_ms: 200_000,
    isrc: "USRC17607839",
    musicbrainz_recording_id: null,
    required_version: null,
    quality_constraint: {},
    status: "missing",
    priority: 35,
    priority_score: 35,
    priority_override: null,
    candidate_confidence: null,
    candidates: 0,
    authorized_candidates: 0,
    discovered_at: "2026-12-01T10:00:00Z",
    discovery_source: "catalog",
    last_searched_at: null,
    search_count: 0,
    next_retry_at: null,
    deferred_reason: null,
    failure: null,
    decision: null,
    decided_at: null,
    download_job: null,
    resolved_track_id: null,
    resolved_at: null,
    collections: [{ id: CID, name: "Road trip" }],
    collections_count: 1,
    ...over,
  };
}

function collection(over: Partial<Collection> = {}): Collection {
  return {
    id: CID,
    kind: "recording_set",
    name: "Road trip",
    description: null,
    scope: "personal",
    owner_id: "me",
    owner_name: "Me",
    access: "owner",
    state: "active",
    state_changed_at: null,
    definition: {},
    artist_id: null,
    album_id: null,
    release_group_id: null,
    edition_id: null,
    profile_id: null,
    monitoring: "disabled",
    acquisition_mode: "disabled",
    artwork_id: null,
    artwork_url: null,
    origin: "user",
    needs_review: false,
    stats: { eligible: 3, satisfied: 1, owned: 1, playable: 1, quality_ok: 0, replicated: 0, unverified: 0, missing: 2, excluded: 0, completion: 33.33, provisional: false, extra: {}, computed_at: null },
    refreshed_at: null,
    created_at: "2026-12-04T10:00:00Z",
    updated_at: "2026-12-04T10:00:00Z",
    ...over,
  };
}

const RESULT: PreviewResult = {
  estimated: true,
  expected: { artists: 1, releases: 2, recordings: 120 },
  existing: 60,
  quality_upgrades: 0,
  missing: 58,
  excluded: 4,
  unverified: 2,
  duplicates_avoided: { total: 3, same_recording: 1, already_requested: 1, already_owned: 1 },
  to_acquire: 55,
  ignored: 0,
  storage: { estimated: true, basis: "acquired", bytes_per_recording: 5_000_000, local_bytes: 275_000_000, cloud_bytes: 0, acquisition_bytes: 275_000_000, replication_bytes: 0, replication_locations: [], acquisition_seconds: null, replication_seconds: null },
  cost: { estimated: true, notice: "Estimated from the prices entered for the locations.", totals: [], not_priced: [] },
  quotas: [{ key: "server_day", label: "Automatic acquisitions today, server", value: 3, maximum: 25, unit: "acquisitions", applies_to: "automatic", blocks: true }],
  unavailable: { count: 1, items: [{ id: ID, title: "Nowhere", artist: "Desert Lights", status: "unavailable" }] },
  policies: { mode: "ask", source: "collection", collection_mode: "ask", monitoring: "full", profile: null, auto_acquire_enabled: false, requester_can_request: true, require_approval: true, authorized_sources_only: true, quality_known_before_download: false },
  needs_confirmation: true,
  thresholds: { confirm_over_requirements: 50, confirm_over_gb: 5 },
  missing_items: [],
  computed_at: "2026-12-04T10:00:00Z",
};

function wrap(children: ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={client}>{children}</QueryClientProvider>);
}

beforeEach(() => {
  vi.clearAllMocks();
  permissions = ["collections.use", "acquisition.request"];
  search = new URLSearchParams();
  counts.mockResolvedValue({ open: 2, review: 1, awaiting_approval: 0, queued: 1, acquiring: 0, processing: 0, verifying: 0, deferred: 1 });
});

describe("Missing recordings manager", () => {
  it("lists recordings with their state, priority and collections, and requests one", async () => {
    list.mockResolvedValue({ items: [row(), row({ id: "two", title: "Dunes", status: "review", failure: { kind: "verification", message: "It's another version (nightcore), not the original recording." } })], next_cursor: null });
    act.mockResolvedValue({ id: ID, status: "queued", message: "Requested.", job_id: "j" });
    wrap(<MissingRecordings />);
    const rows = await screen.findAllByTestId("missing-recording");
    expect(rows).toHaveLength(2);
    expect(within(rows[0]).getByText("Missing")).toBeInTheDocument();
    expect(within(rows[0]).getByText("Priority 35")).toBeInTheDocument();
    expect(within(rows[0]).getByRole("link", { name: "Road trip" })).toHaveAttribute("href", `/collections/${CID}`);
    expect(within(rows[1]).getByText("Needs review")).toBeInTheDocument();
    expect(within(rows[1]).getByTestId("missing-note")).toHaveTextContent("nightcore");
    expect(await screen.findByTestId("missing-counts")).toHaveTextContent("2 still missing · 1 waiting for a decision · 1 on their way · 1 waiting for a limit");
    expect(list).toHaveBeenCalledWith(expect.objectContaining({ status: "open", sort: "priority" }));
    const user = userEvent.setup();
    await user.click(within(rows[0]).getByRole("button", { name: "Request" }));
    await waitFor(() => expect(act).toHaveBeenCalledWith(ID, "acquire"));
  });

  it("puts recordings on the wishlist for people who can't request downloads, and acts on a selection", async () => {
    permissions = ["collections.use"];
    list.mockResolvedValue({ items: [row(), row({ id: "two", title: "Dunes" })], next_cursor: null });
    bulk.mockResolvedValue({ items: [{ id: ID, ok: true, status: "ignored", message: null }, { id: "two", ok: true, status: "ignored", message: null }] });
    wrap(<MissingRecordings />);
    const rows = await screen.findAllByTestId("missing-recording");
    expect(within(rows[0]).getByRole("button", { name: "Add to wishlist" })).toBeInTheDocument();
    expect(within(rows[0]).queryByRole("button", { name: "Request" })).not.toBeInTheDocument();
    const user = userEvent.setup();
    await user.click(screen.getByLabelText("Select all shown"));
    expect(screen.getByText("2 selected")).toBeInTheDocument();
    await user.click(within(screen.getByTestId("missing-bulk")).getByRole("button", { name: "Ignore" }));
    await waitFor(() => expect(bulk).toHaveBeenCalledWith([ID, "two"], "ignore"));
  });

  it("shows ignored items with restore, and one collection with its completion preview", async () => {
    list.mockResolvedValue({ items: [row({ status: "ignored" })], next_cursor: null });
    wrap(<MissingRecordings ignored />);
    const rows = await screen.findAllByTestId("missing-recording");
    expect(within(rows[0]).getByRole("button", { name: "Restore" })).toBeInTheDocument();
    expect(list).toHaveBeenCalledWith(expect.objectContaining({ status: "ignored,excluded" }));
    expect(screen.queryByTestId("missing-preview-completion")).not.toBeInTheDocument();
  });

  it("offers a completion preview for a collection you manage", async () => {
    search = new URLSearchParams(`collection=${CID}`);
    list.mockResolvedValue({ items: [row()], next_cursor: null });
    getCollection.mockResolvedValue(collection());
    wrap(<MissingRecordings />);
    expect(await screen.findByRole("heading", { name: "Missing from “Road trip”" })).toBeInTheDocument();
    expect(await screen.findByTestId("missing-preview-completion")).toBeInTheDocument();
    expect(list).toHaveBeenCalledWith(expect.objectContaining({ collection_id: CID }));
  });

  it("says when nothing is missing", async () => {
    list.mockResolvedValue({ items: [], next_cursor: null });
    wrap(<MissingRecordings />);
    expect(await screen.findByText("Nothing is missing")).toBeInTheDocument();
  });
});

describe("Completion preview", () => {
  it("shows estimates as estimates and confirms", async () => {
    preview.mockResolvedValue({ job: { id: "p1", state: "queued" } });
    job.mockResolvedValue({ id: "p1", kind: "preview", state: "ready", result: RESULT, error: null });
    confirm.mockResolvedValue({ job: { id: "c1", kind: "complete", state: "queued" } });
    const onOpenChange = vi.fn();
    wrap(<CompletionPreviewDialog open onOpenChange={onOpenChange} collection={collection({ acquisition_mode: "ask" })} />);
    const result = await screen.findByTestId("preview-result");
    expect(within(result).getByTestId("preview-expected")).toHaveTextContent("120");
    expect(within(result).getByTestId("preview-to-acquire")).toHaveTextContent("55");
    expect(within(result).getByTestId("preview-local-bytes")).toHaveTextContent("275 MB");
    expect(within(result).getAllByText("(estimated)", { exact: false }).length).toBeGreaterThan(0);
    expect(screen.getByTestId("preview-notice")).toHaveTextContent("Estimates:");
    expect(screen.getByTestId("preview-quotas")).toHaveTextContent("Request approval");
    expect(within(result).getByText("Would be reached")).toBeInTheDocument();
    expect(within(result).getByRole("link", { name: "the collection’s rules" })).toHaveAttribute("href", `/collections/${CID}`);
    const user = userEvent.setup();
    await user.click(screen.getByTestId("preview-confirm"));
    await waitFor(() => expect(confirm).toHaveBeenCalledWith("p1"));
    expect(screen.getByTestId("preview-confirm")).toHaveTextContent("Confirm and request 55");
    await waitFor(() => expect(onOpenChange).toHaveBeenCalledWith(false));
  });
});

describe("Review queue", () => {
  it("lists what waits and decides it", async () => {
    const items: ReviewItem[] = [
      { kind: "candidate", id: ID, collection_id: CID, collection_name: "Road trip", title: "Desert Lights — Mirage", detail: "Sonara couldn't verify the downloaded recording.", created_at: "2026-12-04T10:00:00Z", actions: ["approve", "reject"], link: null },
      { kind: "match", id: "m1", collection_id: CID, collection_name: "Road trip", title: "Midnight City", detail: "A possible match (85% confidence)", created_at: "2026-12-03T10:00:00Z", actions: ["confirm", "reject"], link: null },
    ];
    review.mockResolvedValue({ items, next_cursor: null });
    reviewCounts.mockResolvedValue({ match: 1, candidate: 1, approval: 0, import: 0, total: 2 });
    act.mockResolvedValue({ id: ID, status: "completed", message: null, job_id: null });
    post.mockResolvedValue({});
    wrap(<ReviewQueue />);
    const found = await screen.findAllByTestId("review-item");
    expect(found).toHaveLength(2);
    const user = userEvent.setup();
    await user.click(within(found[0]).getByRole("button", { name: "Approve" }));
    await waitFor(() => expect(act).toHaveBeenCalledWith(ID, "approve"));
    await user.click(within(found[1]).getByRole("button", { name: "Confirm match" }));
    await waitFor(() => expect(post).toHaveBeenCalledWith("/recording-matches/m1/confirm"));
    expect(screen.getByTestId("review-tab-all")).toHaveTextContent("2");
  });
});

describe("Acquisition history", () => {
  it("shows what was requested and acquired", async () => {
    history.mockResolvedValue({
      items: [
        { id: "h1", action: "recording_acquired", collection_id: CID, collection_name: "Road trip", title: "Mirage", artist: "Desert Lights", missing_recording_id: ID, job_id: "j", track_id: "t", reason: null, automatic: true, verified: true, count: 1, actor: null, at: "2026-12-04T10:00:00Z", updated_at: "2026-12-04T10:00:00Z" },
      ],
      next_cursor: null,
    });
    wrap(<AcquisitionHistory />);
    const item = await screen.findByTestId("history-item");
    expect(item).toHaveTextContent("Acquired and verified");
    expect(within(item).getByRole("link", { name: "Desert Lights — Mirage" })).toHaveAttribute("href", "/tracks/t");
    expect(item).toHaveTextContent("requested automatically");
  });
});
