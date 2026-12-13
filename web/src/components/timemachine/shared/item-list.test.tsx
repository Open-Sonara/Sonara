import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render as rtlRender, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactElement } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { TooltipProvider } from "@/components/ui/tooltip";
import { initialPlayerData, usePlayerStore } from "@/stores/player-store";
import { ItemList } from "./item-list";
import { tmItem, tmReference } from "./test-fixtures";

let permissions: string[] = ["library.stream"];
const { play } = vi.hoisted(() => ({ play: vi.fn(() => true) }));

vi.mock("@/lib/library/play", async (original) => ({ ...(await original<typeof import("@/lib/library/play")>()), playTracks: play }));
vi.mock("@/lib/auth/auth-provider", () => ({ useAuth: () => ({ user: { id: "me", permissions } }), useCurrentUser: () => ({ id: "me", permissions }) }));
vi.mock("@/components/library/like-button", () => ({ LikeButton: () => null }));
vi.mock("@/components/library/track-menu", () => ({ TrackMenuItems: () => null, AddToPlaylistSub: () => null, AddToPlaylistItems: () => null }));

const render = (ui: ReactElement) =>
  rtlRender(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <TooltipProvider>{ui}</TooltipProvider>
    </QueryClientProvider>,
  );

beforeEach(() => {
  permissions = ["library.stream"];
  play.mockClear();
  usePlayerStore.setState({ ...initialPlayerData });
});

describe("ItemList", () => {
  it("keeps references in their place, without any way to play them", async () => {
    const items = [tmItem(0), tmReference(1, "file_missing"), tmItem(2), tmReference(3, "not_imported")];
    render(<ItemList items={items} label="Most played in 2019" contextId="test:1" />);
    const list = screen.getByRole("list", { name: "Most played in 2019" });
    const rows = within(list).getAllByRole("listitem");
    expect(rows).toHaveLength(4);
    expect(rows.map((r) => r.getAttribute("aria-label"))).toEqual([
      "Song t0 by Artist t0",
      "Gone 1 by Someone 1, can’t be played: The file is missing",
      "Song t2 by Artist t2",
      "Gone 3 by Someone 3, can’t be played: Not in your library",
    ]);
    // positions are the API's, kept in order
    expect(rows.map((r) => within(r).getByText(/^\d+$/).textContent)).toEqual(["1", "2", "3", "4"]);
    for (const reference of screen.getAllByTestId("timemachine-reference-row")) {
      expect(within(reference).queryByRole("button")).toBeNull();
      fireEvent.keyDown(reference, { key: "Enter" });
      fireEvent.doubleClick(reference);
    }
    expect(play).not.toHaveBeenCalled();
    expect(within(rows[1]).getByTestId("timemachine-reference-reason")).toHaveTextContent("Can’t be played: The file is missing");
    expect(within(rows[0]).getByRole("button", { name: "Play Song t0" })).toBeInTheDocument();
  });

  it("plays the playable tracks from the row chosen, in the timemachine context", async () => {
    const items = [tmItem(0), tmReference(1), tmItem(2), tmItem(3)];
    render(<ItemList items={items} label="Soundtrack" contextId="mix:abc" />);
    await userEvent.setup().click(screen.getByRole("button", { name: "Play Song t2" }));
    expect(play).toHaveBeenCalledWith([items[0].track, items[2].track, items[3].track], 1, { context: { type: "timemachine", id: "mix:abc" } });
  });

  it("shows the evidence line, the substitution note and Suggestion on every recommendation", () => {
    const items = [
      tmItem(0, { evidence: { kinds: ["played"], plays: 42 } }),
      tmItem(1, { key: "t:gone", kind: "recommendation", evidence: { kinds: ["recommended"], reason: "Released in 2020, like your 2019 favorites" } }),
      tmItem(2, { key: "t:old", substitution: { mode: "related_approved", track_id: "t2", reason: "A version you approved to play instead: Song t2" } }),
      tmReference(3, "deleted", { kind: "recommendation", evidence: { kinds: ["recommended"], reason: "Released after your 2019 favorites" } }),
    ];
    render(<ItemList items={items} label="Then" contextId="x" period="2019" />);
    const rows = screen.getAllByRole("listitem");
    expect(rows[0]).toHaveAccessibleDescription("Played 42 times in 2019");
    expect(within(rows[1]).getByText("Suggestion")).toBeInTheDocument();
    expect(within(rows[3]).getByText("Suggestion")).toBeInTheDocument();
    expect(within(rows[0]).queryByText("Suggestion")).toBeNull();
    expect(within(rows[2]).getByTestId("timemachine-substitution")).toHaveTextContent("A version you approved to play instead: Song t2");
  });

  it("takes the area's own evidence line, item numbering and a limited first page", async () => {
    const items = Array.from({ length: 5 }, (_, i) => tmItem(i + 10));
    render(<ItemList items={items} label="Long" contextId="x" evidence={(item) => `Entry ${item.position}`} numbering="index" limit={2} hidden={3} />);
    let rows = screen.getAllByRole("listitem");
    expect(rows).toHaveLength(2);
    expect(rows[0]).toHaveAccessibleDescription("Entry 10");
    expect(within(rows[0]).getByText("1")).toBeInTheDocument();
    await userEvent.setup().click(screen.getByTestId("timemachine-item-list-more"));
    rows = screen.getAllByRole("listitem");
    expect(rows).toHaveLength(4);
    expect(screen.getByTestId("timemachine-item-list-left-out")).toHaveTextContent("3 recordings are hidden by your library restrictions.");
  });

  it("shows the empty state and what was left out when there are no items", () => {
    render(<ItemList items={[]} label="Empty" contextId="x" empty={<p>No plays recorded on this date.</p>} skipped={1} />);
    expect(screen.getByText("No plays recorded on this date.")).toBeInTheDocument();
    expect(screen.queryByRole("list")).toBeNull();
    expect(screen.getByTestId("timemachine-item-list-left-out")).toHaveTextContent("1 recording that can’t be played now is left out");
  });
});
