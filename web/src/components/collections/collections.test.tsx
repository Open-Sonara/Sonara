import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { Collection, CollectionListParams } from "@/lib/collections/types";
import { CollectionDetail, DELETE_PROMISE } from "./collection-detail";
import { CollectionList } from "./collection-list";
import { CollectionsShell } from "./collections-shell";

const push = vi.fn();
const replace = vi.fn();
let permissions = ["collections.use", "library.view"];
const list = vi.fn();
const create = vi.fn();
const get = vi.fn();
const remove = vi.fn();
const archive = vi.fn();

vi.mock("next/navigation", () => ({
  useRouter: () => ({ push, replace }),
  useSearchParams: () => new URLSearchParams(),
  usePathname: () => "/collections/mine",
}));
vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));
vi.mock("@/lib/auth/auth-provider", () => ({ useCurrentUser: () => ({ id: "me", permissions }), useAuth: () => ({ user: { id: "me", permissions } }) }));
vi.mock("@/lib/collections/api", async (original) => {
  const actual = await original<typeof import("@/lib/collections/api")>();
  return {
    ...actual,
    collectionsApi: {
      ...actual.collectionsApi,
      list: (params: CollectionListParams) => list(params),
      create: (body: unknown) => create(body),
      get: (id: string) => get(id),
      remove: (id: string) => remove(id),
      archive: (id: string) => archive(id),
    },
  };
});

const ID = "0193a2b4-0000-7000-8000-000000000001";

function collection(over: Partial<Collection> = {}): Collection {
  return {
    id: ID,
    kind: "custom",
    name: "Road trip",
    description: "Songs for the drive",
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
    stats: { eligible: 0, satisfied: 0, owned: 0, playable: 0, quality_ok: 0, replicated: 0, unverified: 0, missing: 0, excluded: 0, completion: null, provisional: false, extra: {}, computed_at: null },
    refreshed_at: null,
    created_at: "2026-12-04T10:00:00Z",
    updated_at: "2026-12-04T10:00:00Z",
    ...over,
  };
}

function wrap(children: ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={client}>{children}</QueryClientProvider>);
}

beforeEach(() => {
  permissions = ["collections.use", "library.view"];
  list.mockResolvedValue({ items: [], next_cursor: null });
});

describe("Collections shell", () => {
  it("explains the permission to people without collections.use", () => {
    permissions = ["library.view"];
    wrap(<CollectionsShell>inside</CollectionsShell>);
    expect(screen.getByText("Collections isn’t available for your account")).toBeInTheDocument();
    expect(screen.queryByText("inside")).not.toBeInTheDocument();
  });

  it("shows only sections that work, the current one marked", () => {
    wrap(<CollectionsShell>inside</CollectionsShell>);
    const nav = screen.getByRole("navigation", { name: "Collections" });
    const links = within(nav).getAllByRole("link");
    // Monitored artists, Monitored releases and Upcoming releases moved to the Watch center (Phase 37)
    expect(links.map((l) => l.textContent)).toEqual(["Overview", "My collections", "Albums", "Missing recordings", "Missing originals", "Missing videos", "Review queue", "Acquisition history", "Ignored items", "Collection profiles", "Settings"]);
    expect(within(nav).getByRole("link", { name: "My collections" })).toHaveAttribute("aria-current", "page");
    expect(screen.getByText("inside")).toBeInTheDocument();
  });
});

describe("Collection list", () => {
  it("offers to start a collection when there's none, and creates one", async () => {
    create.mockResolvedValue(collection({ name: "Covers I love", kind: "recording_set" }));
    wrap(<CollectionList />);
    expect(await screen.findByText("Start a collection")).toBeInTheDocument();
    expect(list).toHaveBeenCalledWith(expect.objectContaining({ scope: "mine", state: "current" }));
    const user = userEvent.setup();
    await user.click(screen.getAllByRole("button", { name: /New collection/ })[0]);
    const dialog = await screen.findByTestId("collection-form");
    await user.click(within(dialog).getByRole("button", { name: "Create collection" }));
    expect(await within(dialog).findByRole("alert")).toHaveTextContent("Enter a name.");
    expect(create).not.toHaveBeenCalled();
    await user.type(within(dialog).getByLabelText("Name"), "Covers I love");
    await user.click(within(dialog).getByLabelText("Recording set"));
    await user.type(within(dialog).getByLabelText(/Description/), "Every cover worth keeping");
    await user.click(within(dialog).getByRole("button", { name: "Create collection" }));
    await waitFor(() =>
      expect(create).toHaveBeenCalledWith({ name: "Covers I love", description: "Every cover worth keeping", kind: "recording_set", scope: "personal" }),
    );
    await waitFor(() => expect(push).toHaveBeenCalledWith(`/collections/${ID}`));
  });

  it("lists collections with their completion, never 100 % without requirements", async () => {
    list.mockResolvedValue({
      items: [collection(), collection({ id: "0193a2b4-0000-7000-8000-000000000002", name: "Album", kind: "release", state: "paused", stats: { ...collection().stats, eligible: 15, satisfied: 13, completion: 86.67 } })],
      next_cursor: null,
    });
    wrap(<CollectionList />);
    const rows = await screen.findAllByTestId("collection-row");
    expect(rows).toHaveLength(2);
    expect(within(rows[0]).getByRole("link", { name: "Road trip" })).toHaveAttribute("href", `/collections/${ID}`);
    expect(within(rows[0]).getByTestId("collection-completion")).toHaveTextContent("Not applicable");
    expect(within(rows[1]).getByTestId("collection-completion")).toHaveTextContent("86.67 %");
    expect(within(rows[1]).getByText("Paused")).toBeInTheDocument();
    expect(within(rows[1]).getByText(/13 of 15 recordings/)).toBeInTheDocument();
  });
});

describe("Collection page", () => {
  it("deletes the definition after saying music stays", async () => {
    get.mockResolvedValue(collection());
    remove.mockResolvedValue({ id: ID, name: "Road trip", requirements_removed: 0, media_removed: 0 });
    wrap(<CollectionDetail id={ID} />);
    expect(await screen.findByTestId("collection-title")).toHaveTextContent("Road trip");
    expect(screen.getByTestId("collection-fact-completion")).toHaveTextContent("Not applicable");
    const user = userEvent.setup();
    await user.click(screen.getByRole("button", { name: "Delete" }));
    expect(await screen.findByText(DELETE_PROMISE)).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Delete collection" }));
    await waitFor(() => expect(remove).toHaveBeenCalledWith(ID));
    await waitFor(() => expect(push).toHaveBeenCalledWith("/collections/mine"));
  });

  it("offers only viewing to people with view access", async () => {
    get.mockResolvedValue(collection({ access: "view", scope: "system", owner_id: null, owner_name: null }));
    wrap(<CollectionDetail id={ID} />);
    expect(await screen.findByTestId("collection-title")).toBeInTheDocument();
    for (const name of ["Edit", "Pause", "Archive", "Delete"]) expect(screen.queryByRole("button", { name })).not.toBeInTheDocument();
    expect(screen.getByTestId("collection-fact-owner")).toHaveTextContent("Everyone on this server");
  });

  it("archives and then offers to restore", async () => {
    get.mockResolvedValue(collection());
    archive.mockResolvedValue(collection({ state: "archived" }));
    wrap(<CollectionDetail id={ID} />);
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "Archive" }));
    expect(await screen.findByRole("button", { name: "Restore" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Edit" })).not.toBeInTheDocument();
  });
});
