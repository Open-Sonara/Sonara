import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, renderHook, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import { EntityPicker, useEntityLists } from "@/components/flow/editor/entity-picker";
import { SelectionPicker } from "@/components/storage/selection-picker";
import { locationText, replicationText, type CollectionReplication as Replication } from "@/lib/collections/storage";
import type { Collection } from "@/lib/collections/types";
import { selectionSummary, SELECTION_KINDS } from "@/lib/storage/jobs";
import { CollectionReplication } from "./collection-replication";

let permissions = ["collections.use", "storage.manage"];
const replication = vi.fn();
const replicate = vi.fn();
const locations = vi.fn();
const listCollections = vi.fn();
const listProfiles = vi.fn();

vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));
vi.mock("@/lib/auth/auth-provider", () => ({ useCurrentUser: () => ({ id: "me", permissions }) }));
vi.mock("@/lib/collections/storage", async (original) => {
  const actual = await original<typeof import("@/lib/collections/storage")>();
  return { ...actual, collectionStorageApi: { replication: (id: string) => replication(id), replicate: (id: string, body: unknown) => replicate(id, body) } };
});
vi.mock("@/lib/storage/api", async (original) => {
  const actual = await original<typeof import("@/lib/storage/api")>();
  return { ...actual, storageApi: { ...actual.storageApi, locations: () => locations() } };
});
vi.mock("@/lib/collections/api", async (original) => {
  const actual = await original<typeof import("@/lib/collections/api")>();
  return { ...actual, collectionsApi: { ...actual.collectionsApi, list: (params: unknown) => listCollections(params) } };
});
vi.mock("@/lib/collections/flow", async (original) => {
  const actual = await original<typeof import("@/lib/collections/flow")>();
  return { ...actual, collectionProfilesApi: { list: () => listProfiles() } };
});

beforeAll(() => {
  Element.prototype.hasPointerCapture ??= () => false;
  Element.prototype.releasePointerCapture ??= () => undefined;
  Element.prototype.scrollIntoView ??= () => undefined;
});

const ID = "0193a2b4-0000-7000-8000-000000000001";
const LOCATION = "0193a2b4-0000-7000-8000-0000000000aa";

function collection(over: Partial<Collection> = {}): Collection {
  return {
    id: ID, kind: "custom", name: "Road trip", description: null, scope: "personal", owner_id: "me", owner_name: "Me",
    access: "owner", state: "active", state_changed_at: null, definition: {}, artist_id: null, album_id: null,
    release_group_id: null, edition_id: null, profile_id: null, monitoring: "disabled", acquisition_mode: "disabled",
    artwork_id: null, artwork_url: null, origin: "user", needs_review: false,
    stats: { eligible: 3, satisfied: 3, owned: 3, playable: 3, quality_ok: 3, replicated: 0, unverified: 0, missing: 0, excluded: 0, completion: 100, provisional: false, extra: {}, computed_at: null },
    refreshed_at: null, created_at: "2026-12-04T10:00:00Z", updated_at: "2026-12-04T10:00:00Z", ...over,
  };
}

const STATUS: Replication = {
  owned: 1000,
  replicated: 800,
  cloud: 800,
  percent: 80,
  by_location: [{ location: { id: LOCATION, name: "R2", tier: "warm", remote: true }, replicated: 800, percent: 80 }],
  jobs: [{ job_id: "j1", kind: "storage_replication", name: "Road trip → R2", state: "running", items_total: 200, items_done: 50, bytes_total: 1, schedule_at: null, created_at: null, location_id: LOCATION, estimate: null }],
};

function wrap(children: ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={client}>{children}</QueryClientProvider>);
}

beforeEach(() => {
  permissions = ["collections.use", "storage.manage"];
  replication.mockReset().mockResolvedValue(STATUS);
  replicate.mockReset().mockResolvedValue({ ...STATUS.jobs[0], job_id: "j2", state: "estimating", url: "/settings/storage/replications/j2", starts: "after_review" });
  locations.mockReset().mockResolvedValue({
    items: [
      { id: LOCATION, name: "R2", enabled: true, mode: "read_write", provider: { id: "p", name: "Cloudflare", kind: "s3", flavor: "r2" } },
      { id: "off", name: "Old NAS", enabled: false, mode: "read_write", provider: { id: "q", name: "NAS", kind: "local", flavor: "smb" } },
    ],
  });
});

describe("replication words", () => {
  it("counts owned recordings and says when it doesn't apply", () => {
    expect(replicationText(STATUS)).toBe("800 of 1,000 owned recordings (80 %)");
    expect(replicationText({ owned: 3, replicated: 1, percent: 33.33 })).toBe("1 of 3 owned recordings (33.3 %)");
    expect(replicationText({ owned: 0, replicated: 0, percent: null })).toBe("Not applicable: the collection doesn’t own any recordings yet");
    expect(locationText(STATUS.by_location[0])).toBe("R2 (cloud): 800 recordings");
  });

  it("names collection selections of storage jobs", () => {
    expect(SELECTION_KINDS.map((k) => k.value)).toContain("collections");
    expect(selectionSummary({ kind: "collections", ids: ["a", "b"] })).toBe("2 collections");
  });
});

describe("Cloud replication of a collection", () => {
  it("shows replication apart from ownership, the locations and the jobs", async () => {
    wrap(<CollectionReplication collection={collection()} />);
    expect(await screen.findByTestId("collection-replication-summary")).toHaveTextContent("With a verified copy elsewhere: 800 of 1,000 owned recordings (80 %)");
    expect(screen.getByText("R2 (cloud): 800 recordings")).toBeInTheDocument();
    const jobs = screen.getByRole("list", { name: "Replications asked for this collection" });
    expect(within(jobs).getByRole("link", { name: "Road trip → R2" })).toHaveAttribute("href", "/settings/storage/replications/j1");
    expect(within(jobs).getByText("50 of 200 files")).toBeInTheDocument();
    expect(replication).toHaveBeenCalledWith(ID);
  });

  it("lets storage managers estimate a replication, then review and start it", async () => {
    const user = userEvent.setup();
    wrap(<CollectionReplication collection={collection()} />);
    await user.click(await screen.findByRole("button", { name: "Replicate…" }));
    const dialog = await screen.findByTestId("collection-replicate-dialog");
    await user.click(within(dialog).getByRole("button", { name: "Estimate the copy" }));
    expect(await within(dialog).findByText("Choose a storage location.")).toBeInTheDocument();
    expect(replicate).not.toHaveBeenCalled();
    await user.click(within(dialog).getByRole("combobox", { name: "Storage location" }));
    expect(screen.queryByRole("option", { name: /Old NAS/ })).not.toBeInTheDocument(); // disabled locations aren't offered
    await user.click(await screen.findByRole("option", { name: "R2 (Cloudflare)" }));
    await user.click(within(dialog).getByRole("checkbox", { name: "Wait for the next billing period" }));
    await user.click(within(dialog).getByRole("button", { name: "Estimate the copy" }));
    await waitFor(() =>
      expect(replicate).toHaveBeenCalledWith(ID, { location_id: LOCATION, options: { role: "replica", media: "audio", variants: false, defer: "billing_period" } }),
    );
    expect(await within(dialog).findByRole("link", { name: "Review and start" })).toHaveAttribute("href", "/settings/storage/replications/j2");
  });

  it("offers replication only to storage managers who manage the collection", async () => {
    permissions = ["collections.use"];
    const { unmount } = wrap(<CollectionReplication collection={collection()} />);
    await screen.findByTestId("collection-replication-summary");
    expect(screen.queryByRole("button", { name: "Replicate…" })).not.toBeInTheDocument();
    expect(screen.getByText("Replicating a collection needs a storage manager (Settings → Storage).")).toBeInTheDocument();
    expect(screen.queryByRole("link", { name: "Road trip → R2" })).not.toBeInTheDocument();
    unmount();
    permissions = ["collections.use", "storage.manage"];
    wrap(<CollectionReplication collection={collection({ access: "view" })} />);
    await screen.findByTestId("collection-replication-summary");
    expect(screen.queryByRole("button", { name: "Replicate…" })).not.toBeInTheDocument();
  });

  it("says when nothing is owned yet", async () => {
    replication.mockResolvedValue({ owned: 0, replicated: 0, cloud: 0, percent: null, by_location: [], jobs: [] });
    wrap(<CollectionReplication collection={collection({ state: "archived" })} />);
    expect(await screen.findByTestId("collection-replication-summary")).toHaveTextContent("Not applicable");
    expect(screen.queryByRole("button", { name: "Replicate…" })).not.toBeInTheDocument(); // archived
  });
});

describe("collection pickers", () => {
  it("lists collections and profiles in Flow's pickers", async () => {
    const user = userEvent.setup();
    listCollections.mockResolvedValue({ items: [collection(), collection({ id: "sys", name: "Everyone's", scope: "system", kind: "artist" })], next_cursor: null });
    listProfiles.mockResolvedValue({ items: [{ id: "pr", name: "Album Collector", scope: "system" }] });
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const { result } = renderHook(() => useEntityLists(new Set(["collection", "collection_profile"]), undefined), {
      wrapper: ({ children }) => <QueryClientProvider client={client}>{children}</QueryClientProvider>,
    });
    await waitFor(() => expect(result.current.options.collection).toHaveLength(2));
    expect(listCollections).toHaveBeenCalledWith({ scope: "all", state: "current", sort: "name", limit: 200 });
    expect(result.current.options.collection[1]).toEqual({ value: "sys", label: "Everyone's", hint: "Artist discography · for everyone" });
    await waitFor(() => expect(result.current.options.collection_profile).toEqual([{ value: "pr", label: "Album Collector", hint: "Server profile" }]));
    const onChange = vi.fn();
    render(
      <QueryClientProvider client={client}>
        <EntityPicker type="collection" value={null} onChange={onChange} label="Collection" lists={result.current} labels={{}} onLabel={() => undefined} />
      </QueryClientProvider>,
    );
    await user.click(screen.getByRole("button", { name: "Collection: Choose a collection" }));
    await user.click(screen.getByRole("option", { name: /Road trip/ }));
    expect(onChange).toHaveBeenLastCalledWith(ID);
  });

  it("selects collections for storage jobs", async () => {
    const user = userEvent.setup();
    listCollections.mockResolvedValue({ items: [collection()], next_cursor: null });
    const onChange = vi.fn();
    wrap(<SelectionPicker value={{ kind: "collections", ids: [] }} onChange={onChange} labels={{}} onLabel={() => undefined} />);
    await user.click(await screen.findByRole("checkbox", { name: /Road trip/ }));
    expect(onChange).toHaveBeenLastCalledWith({ kind: "collections", ids: [ID] });
    expect(screen.getByText("The recordings each collection owns; one in several collections is copied once.")).toBeInTheDocument();
  });
});
