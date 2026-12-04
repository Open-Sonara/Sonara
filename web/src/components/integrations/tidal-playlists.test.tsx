import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { TidalPlaylist } from "@/lib/api/types";
import { TidalPlaylists } from "./tidal-account-card";

const importLink = vi.fn();
const push = vi.fn();

const link = (id: string) => `https://tidal.com/browse/playlist/${id}`;
const playlist = (id: string, name: string, extra: Partial<TidalPlaylist> = {}): TidalPlaylist => ({
  id,
  name,
  description: "",
  track_count: 10,
  image_url: null,
  url: link(id),
  ...extra,
});
const PLAYLISTS = [
  playlist("p-1", "Night Drive", {
    in_sonara: { status: "imported", name: "Night Drive (TIDAL)", playlist_id: "pl-1", import_id: "imp-1", subscription_id: null },
  }),
  playlist("p-2", "Morning Run", { in_sonara: { status: "importing", name: "Morning Run", playlist_id: null, import_id: "imp-2", subscription_id: null } }),
  playlist("p-3", "Focus", { in_sonara: null }),
];
let listed: TidalPlaylist[] = PLAYLISTS;

vi.mock("@/lib/api/endpoints", () => ({
  tidalApi: { playlists: () => Promise.resolve({ items: listed }) },
  servicesApi: { importLink: (url: string) => importLink(url) },
}));
vi.mock("next/navigation", () => ({ useRouter: () => ({ push }) }));

beforeEach(() => {
  listed = PLAYLISTS;
  importLink.mockReset().mockResolvedValue({ batch_id: "imp-new", name: "x", source_type: "tidal", total: 10 });
  push.mockReset();
});

function renderList() {
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <TidalPlaylists />
    </QueryClientProvider>,
  );
}

const names = () => screen.getAllByTestId("tidal-playlist").map((li) => li.querySelector("[title]")?.textContent);
const row = (name: string) => screen.getAllByTestId("tidal-playlist").find((li) => li.querySelector("[title]")?.textContent === name)!;

describe("TidalPlaylists already imported", () => {
  it("hides imported playlists until shown, and links each to its playlist or unfinished import", async () => {
    const user = userEvent.setup();
    renderList();
    await screen.findByRole("button", { name: "Import Focus" });
    expect(names()).toEqual(["Focus"]);
    const toggle = screen.getByRole("switch", { name: "Show imported playlists (2)" });

    await user.click(toggle);
    expect(names()).toEqual(["Night Drive", "Morning Run", "Focus"]);
    const night = within(row("Night Drive"));
    expect(night.getByTestId("in-sonara")).toHaveTextContent("Imported as Night Drive (TIDAL)");
    expect(night.getByRole("link", { name: "Night Drive (TIDAL)" })).toHaveAttribute("href", "/playlists/pl-1");
    expect(night.getByRole("button", { name: "Import again Night Drive" })).toBeEnabled();
    const morning = within(row("Morning Run"));
    expect(morning.getByTestId("in-sonara")).toHaveTextContent("Import not finished: Morning Run");
    expect(morning.getByRole("link", { name: "Morning Run" })).toHaveAttribute("href", "/imports/imp-2");

    await user.click(toggle);
    expect(names()).toEqual(["Focus"]);
  });

  it("imports a playlist that isn't in Sonara yet by its link", async () => {
    const user = userEvent.setup();
    renderList();
    await user.click(await screen.findByRole("button", { name: "Import Focus" }));
    await waitFor(() => expect(push).toHaveBeenCalledWith("/imports/imp-new"));
    expect(importLink).toHaveBeenCalledWith(link("p-3"));
  });

  it("says so when every playlist is already imported", async () => {
    const user = userEvent.setup();
    listed = PLAYLISTS.slice(0, 2);
    renderList();
    expect(await screen.findByTestId("tidal-all-imported")).toHaveTextContent("Every playlist on this account is already imported.");
    await user.click(screen.getByRole("switch", { name: "Show imported playlists (2)" }));
    expect(names()).toEqual(["Night Drive", "Morning Run"]);
  });

  it("lists every playlist when the server doesn't say which are imported", async () => {
    listed = PLAYLISTS.map((p) => {
      const older = { ...p };
      delete older.in_sonara;
      return older;
    });
    renderList();
    await screen.findByRole("button", { name: "Import Focus" });
    expect(names()).toEqual(["Night Drive", "Morning Run", "Focus"]);
    expect(screen.queryByRole("switch")).toBeNull();
  });
});
