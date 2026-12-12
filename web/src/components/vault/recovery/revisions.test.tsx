import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { RevisionHistory } from "./revisions";
import { BIN_IDS, binFake } from "./recycle-fixtures";

let permissions: string[] = ["vault.use"];
let features: unknown = null;
let search = "";
const replace = vi.fn();

vi.mock("next/navigation", () => ({
  useRouter: () => ({ push: vi.fn(), replace }),
  useSearchParams: () => new URLSearchParams(search),
  usePathname: () => "/vault/revisions",
  useParams: () => ({}),
}));
vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn(), message: vi.fn() } }));
vi.mock("@/lib/auth/auth-provider", () => ({ useCurrentUser: () => ({ id: BIN_IDS.me, permissions }), useAuth: () => ({ user: { id: BIN_IDS.me, permissions }, features }) }));
vi.mock("@/lib/api/client", async (original) => {
  const actual = await original<typeof import("@/lib/api/client")>();
  const { binClient } = await import("./recycle-fixtures");
  return { ...actual, ...binClient() };
});

const PLAYLIST = "0193a2b4-0000-7000-8000-0000000000f1";

function wrap(children: ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
  return render(<QueryClientProvider client={client}>{children}</QueryClientProvider>);
}

function answer() {
  binFake.on("GET", "/vault/revisions", {
    items: [
      {
        id: "rev-1", entity_type: "playlist", entity_id: PLAYLIST, number: 1, name: "Road trip", summary: "Before it was renamed", source: "user", actor_id: null,
        owner_id: BIN_IDS.me, operation_id: null, significant: false, created_at: "2026-12-01T10:00:00Z", details: {},
      },
    ],
    next_cursor: null,
  });
}

describe("RevisionHistory", () => {
  beforeEach(() => {
    binFake.reset();
    replace.mockClear();
    permissions = ["vault.use"];
    features = null;
    search = "";
  });

  it("lists everything you may see, labelled by kind", async () => {
    answer();
    wrap(<RevisionHistory />);
    expect(screen.getByRole("heading", { name: "Revision history" })).toBeTruthy();
    expect(await screen.findByText("Road trip")).toBeTruthy();
    expect(screen.getByText("Playlist")).toBeTruthy();
    expect(binFake.sent("GET", "/vault/revisions")[0].query).toMatchObject({ entity_type: undefined, entity_id: undefined, mine: undefined });
    expect(screen.getByTestId("vault-revisions").textContent).toContain("choose Versions");
  });

  it("needs vault.use, and isn't for demo guests", () => {
    permissions = [];
    const view = wrap(<RevisionHistory />);
    expect(screen.getByText("Revision history isn’t available for your account")).toBeTruthy();
    view.unmount();
    permissions = ["vault.use"];
    features = { demo: { guest: true, restricted: { vault: true } } };
    wrap(<RevisionHistory />);
    expect(screen.getByText("Revision history isn’t available in the demo")).toBeTruthy();
    expect(binFake.sent("GET", "/vault/revisions")).toHaveLength(0);
  });

  it("opens one item's history from the address", async () => {
    search = `entity_type=playlist&entity_id=${PLAYLIST}`;
    answer();
    wrap(<RevisionHistory />);
    await screen.findByText("Road trip");
    expect(binFake.sent("GET", "/vault/revisions")[0].query).toMatchObject({ entity_type: "playlist", entity_id: PLAYLIST });
    const banner = screen.getByTestId("vault-revisions-item");
    expect(banner.textContent).toContain("Showing the revisions of one playlist.");
    expect(screen.getByRole("link", { name: "Open the playlist" }).getAttribute("href")).toBe(`/playlists/${PLAYLIST}`);
    fireEvent.click(screen.getByRole("button", { name: /Show all playlists/ }));
    expect(replace).toHaveBeenCalledWith("/vault/revisions?entity_type=playlist", { scroll: false });
  });

  it("ignores kinds it doesn't know, and filters to what you own", async () => {
    search = "entity_type=nope&entity_id=x&mine=true";
    answer();
    wrap(<RevisionHistory />);
    await screen.findByText("Road trip");
    expect(binFake.sent("GET", "/vault/revisions")[0].query).toMatchObject({ entity_type: undefined, entity_id: undefined, mine: true });
    expect(screen.queryByTestId("vault-revisions-item")).toBeNull();
    fireEvent.click(screen.getByRole("checkbox", { name: "Only things I own" }));
    await waitFor(() => expect(replace).toHaveBeenCalledWith("/vault/revisions?entity_type=nope&entity_id=x", { scroll: false }));
  });

  it("says when filters match nothing", async () => {
    search = "entity_type=theme";
    binFake.on("GET", "/vault/revisions", { items: [], next_cursor: null });
    wrap(<RevisionHistory />);
    expect(await screen.findByText("No revisions match these filters")).toBeTruthy();
  });
});
