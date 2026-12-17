import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { BLEND_ID, blendAccess, blendDetail, blendItem, blendReference } from "@/lib/blend/fixtures";
import type { BlendCollection, CollectionItem, CollectionsAnswer, WatchlistAnswer } from "@/lib/blend/collections";
import type { BlendDetail } from "@/lib/blend/types";
import { BlendCollectionsPage, itemStateText } from "./collections-page";

let blend: BlendDetail;
const { collections, own, toast } = vi.hoisted(() => ({
  collections: { list: vi.fn(), make: vi.fn(), unlink: vi.fn(), items: vi.fn(), addItems: vi.fn(), removeItem: vi.fn(), save: vi.fn(), watchlist: vi.fn(), watch: vi.fn(), setWatchMode: vi.fn(), unwatch: vi.fn() },
  own: { list: vi.fn() },
  toast: { success: vi.fn(), error: vi.fn() },
}));
vi.mock("next/navigation", () => ({ useRouter: () => ({ push: vi.fn() }) }));
vi.mock("sonner", () => ({ toast }));
vi.mock("@/lib/auth/auth-provider", () => ({ useAuth: () => ({ user: { id: "me", permissions: ["library.stream", "collections.use"] } }) }));
vi.mock("@/components/blend/blend-shell", () => ({ useBlend: () => blend }));
vi.mock("@/lib/blend/collections", async (original) => ({ ...(await original<typeof import("@/lib/blend/collections")>()), collectionsApi: collections }));
vi.mock("@/lib/collections/api", async (original) => ({ ...(await original<typeof import("@/lib/collections/api")>()), collectionsApi: own }));

const FAVORITES = "c0110000-0000-4000-8000-000000000001";
const WATCH = "c0110000-0000-4000-8000-000000000009";
const collection = (over: Partial<BlendCollection> = {}): BlendCollection => ({
  id: FAVORITES,
  role: "shared_favorites",
  label: "Shared favorites",
  name: "Road trip favorites",
  kind: "recording_set",
  state: "active",
  stats: { eligible: 12, owned: 9, missing: 3 },
  full: false,
  filling: true,
  made_for_blend: true,
  owned_by_owner: true,
  yours: true,
  can_open: true,
  can_add: true,
  can_remove: true,
  can_unlink: true,
  ...over,
});
const roles: CollectionsAnswer["roles"] = [
  { id: "shared_favorites", label: "Shared favorites", description: "What everyone here loves.", needs: null, fills_itself: true, available: false },
  { id: "album", label: "An album", description: "Every track of one album.", needs: "album", fills_itself: false, available: true },
  { id: "picked", label: "Picked together", description: "Tracks you pick together.", needs: null, fills_itself: false, available: true },
];
const answer = (items: BlendCollection[], over: Partial<CollectionsAnswer> = {}): CollectionsAnswer => ({ enabled: true, items, hidden: 0, roles, can_create: true, can_link: true, ...over });
const item = (n: number, over: Partial<CollectionItem> = {}): CollectionItem => ({ ...blendItem(n), id: `1e000000-0000-4000-8000-00000000000${n}`, state: { code: "in_library", label: "In the library" }, progress: null, ...over });
const missing = (n: number): CollectionItem => ({ ...blendReference(n), id: `1e000000-0000-4000-8000-00000000000${n}`, state: { code: "missing", label: "Missing" }, progress: { code: "searching", label: "Being looked for" } });
const watchlist = (over: Partial<WatchlistAnswer> = {}): WatchlistAnswer => ({
  enabled: true,
  collection: collection({ id: WATCH, role: "watchlist", label: "Watchlist", name: "Road trip watchlist", filling: false }),
  acquisition: { mode: "ask", effective: "wishlist", limited_by: "permissions" },
  modes: [
    { id: "off", description: "Nothing is fetched.", available: true, reason: null },
    { id: "wishlist", description: "It goes on your wishlist.", available: true, reason: null },
    { id: "ask", description: "It’s requested once you approve.", available: true, reason: null },
    { id: "auto", description: "It’s requested right away.", available: false, reason: "Your account can’t request music." },
  ],
  can_change_mode: true,
  can_add: true,
  items: [missing(4)],
  hidden: 0,
  skipped: 0,
  warnings: [],
  next_cursor: null,
  ...over,
});

function show() {
  return render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <BlendCollectionsPage />
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  for (const fn of [...Object.values(collections), ...Object.values(own), ...Object.values(toast)]) fn.mockReset();
  blend = blendDetail({ has_playlist: true });
  collections.list.mockResolvedValue(answer([collection(), collection({ id: WATCH, role: "watchlist", label: "Watchlist", name: "Road trip watchlist" })]));
  collections.items.mockResolvedValue({ collection: collection(), items: [item(1), missing(2)], hidden: 1, skipped: 0, warnings: [], next_cursor: null });
  collections.watchlist.mockResolvedValue(watchlist());
});

describe("a Blend's collections", () => {
  it("lists them by what they're for, without the watchlist, and opens what's in one", async () => {
    show();
    const cards = await screen.findAllByTestId("blend-collection");
    expect(cards).toHaveLength(1);
    expect(cards[0]).toHaveTextContent("Shared favorites");
    expect(cards[0]).toHaveTextContent("Road trip favorites");
    expect(cards[0]).toHaveTextContent("12 recordings · 9 in the library · 3 missing");
    expect(cards[0]).toHaveTextContent("Fills by itself");
    expect(within(cards[0]).getByRole("link", { name: "Open in Collections" })).toHaveAttribute("href", `/collections/${FAVORITES}`);
    await userEvent.click(within(cards[0]).getByRole("button", { name: "Show what’s in it" }));
    const list = await within(cards[0]).findByTestId("blend-collection-items");
    expect(list).toHaveTextContent("In the library");
    expect(list).toHaveTextContent("Missing · Being looked for");
    expect(within(cards[0]).getByRole("button", { name: "Save these to my collections" })).toBeInTheDocument();
    expect(collections.items).toHaveBeenCalledWith(BLEND_ID, FAVORITES, null);
  });

  it("takes a recording out, saying no file is deleted", async () => {
    collections.removeItem.mockResolvedValue({ removed: true });
    show();
    const card = (await screen.findAllByTestId("blend-collection"))[0];
    await userEvent.click(within(card).getByRole("button", { name: "Show what’s in it" }));
    await userEvent.click(await within(card).findByRole("button", { name: "Take Song t1 by Artist t1 out of Road trip favorites" }));
    await waitFor(() => expect(collections.removeItem).toHaveBeenCalledWith(BLEND_ID, FAVORITES, "1e000000-0000-4000-8000-000000000001"));
    expect(toast.success).toHaveBeenCalledWith("“Song t1 by Artist t1” is out of “Road trip favorites”. No file was deleted.");
  });

  it("stops using a collection without deleting it", async () => {
    collections.unlink.mockResolvedValue({ unlinked: true });
    show();
    const card = (await screen.findAllByTestId("blend-collection"))[0];
    await userEvent.click(within(card).getByRole("button", { name: "Stop using it" }));
    const dialog = await screen.findByRole("alertdialog");
    expect(dialog).toHaveTextContent("The collection itself isn’t deleted");
    await userEvent.click(within(dialog).getByRole("button", { name: "Stop using it" }));
    await waitFor(() => expect(collections.unlink).toHaveBeenCalledWith(BLEND_ID, FAVORITES));
  });

  it("offers Open in Collections only to someone who may open it there", async () => {
    collections.list.mockResolvedValue(answer([collection({ can_open: false, can_unlink: false, can_remove: false, yours: false })], { can_create: false, can_link: false }));
    show();
    const card = (await screen.findAllByTestId("blend-collection"))[0];
    expect(within(card).queryByRole("link", { name: "Open in Collections" })).toBeNull();
    expect(within(card).queryByRole("button", { name: "Stop using it" })).toBeNull();
    expect(screen.queryByTestId("blend-collection-make")).toBeNull();
  });

  it("makes one, asking for the album a collection of an album is about", async () => {
    collections.make.mockResolvedValue(collection({ id: "new", role: "picked", name: "Our picks" }));
    show();
    await userEvent.click(await screen.findByTestId("blend-collection-make"));
    const dialog = await screen.findByRole("dialog", { name: "Make a collection for this Blend" });
    expect(within(dialog).queryByRole("radio", { name: "Shared favorites" })).toBeNull();
    expect(within(dialog).getByRole("radio", { name: "An album" })).toBeChecked();
    await userEvent.click(within(dialog).getByRole("button", { name: "Make it" }));
    expect(await within(dialog).findByRole("alert")).toHaveTextContent("Choose an album.");
    expect(collections.make).not.toHaveBeenCalled();
    await userEvent.click(within(dialog).getByRole("radio", { name: "Picked together" }));
    await userEvent.type(within(dialog).getByRole("textbox", { name: /Name/ }), "Our picks");
    await userEvent.click(within(dialog).getByRole("button", { name: "Make it" }));
    await waitFor(() => expect(collections.make).toHaveBeenCalledWith(BLEND_ID, { role: "picked", name: "Our picks", album_id: undefined, artist_id: undefined, genre_id: undefined }));
    expect(toast.success).toHaveBeenCalledWith("Made “Our picks”. It belongs to the Blend’s owner.");
  });

  it("says when Collections is off on the server", async () => {
    collections.list.mockResolvedValue(answer([], { enabled: false }));
    collections.watchlist.mockResolvedValue(watchlist({ enabled: false, collection: null, items: [] }));
    show();
    expect(await screen.findByText("Collections is turned off on this server")).toBeInTheDocument();
    expect(await screen.findByText(/so there’s no watchlist/)).toBeInTheDocument();
  });
});

describe("the watchlist", () => {
  it("lets its owner choose how its music is fetched and says what limits it", async () => {
    collections.setWatchMode.mockResolvedValue(watchlist({ acquisition: { mode: "wishlist", effective: "wishlist", limited_by: null } }));
    show();
    const section = await screen.findByTestId("blend-watchlist");
    const group = await within(section).findByRole("radiogroup");
    expect(within(group).getByRole("radio", { name: "Request after approval" })).toBeChecked();
    expect(within(group).getByRole("radio", { name: "Request right away" })).toBeDisabled();
    expect(within(group).getByRole("radio", { name: "Request right away" })).toHaveAccessibleDescription("It’s requested right away. Your account can’t request music.");
    expect(section).toHaveTextContent("The owner’s permissions allow less. It works as “Wishlist”.");
    expect(within(section).getByTestId("blend-watchlist-items")).toHaveTextContent("Missing · Being looked for");
    await userEvent.click(within(group).getByRole("radio", { name: "Wishlist" }));
    await waitFor(() => expect(collections.setWatchMode).toHaveBeenCalledWith(BLEND_ID, "wishlist"));
  });

  it("tells everyone else how it's fetched, and that the owner chooses", async () => {
    blend = blendDetail({ has_playlist: true, role: "participant", access: blendAccess(["view", "vote", "suggest"]) });
    collections.watchlist.mockResolvedValue(watchlist({ can_change_mode: false }));
    show();
    const section = await screen.findByTestId("blend-watchlist");
    expect(await within(section).findByText(/How its music is fetched: Wishlist\. It goes on your wishlist\. The Blend’s owner chooses\./)).toBeInTheDocument();
    expect(within(section).queryByRole("radiogroup")).toBeNull();
    expect(within(section).queryByRole("button", { name: /off the watchlist/ })).toBeNull();
  });

  it("says nobody started it yet", async () => {
    collections.watchlist.mockResolvedValue(watchlist({ collection: null, items: [] }));
    show();
    expect(await screen.findByText(/Nobody started the watchlist yet/)).toBeInTheDocument();
  });
});

describe("a recording's state in a collection", () => {
  it("says where it is and what happens about it", () => {
    expect(itemStateText(item(1))).toBe("In the library");
    expect(itemStateText(missing(2))).toBe("Missing · Being looked for");
  });
});
