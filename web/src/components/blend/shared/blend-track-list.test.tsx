import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render as rtlRender, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactElement } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { TooltipProvider } from "@/components/ui/tooltip";
import { blendItem, blendReference, blendTrack } from "@/lib/blend/fixtures";
import { initialPlayerData, usePlayerStore } from "@/stores/player-store";
import { BlendTrackList, itemBadges } from "./blend-track-list";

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

const BLEND = "b1e4d000-0000-4000-8000-000000000001";
const context = { type: "blend", id: BLEND };

beforeEach(() => {
  permissions = ["library.stream"];
  play.mockClear();
  usePlayerStore.setState({ ...initialPlayerData });
});

describe("BlendTrackList", () => {
  it("never gives a track the person can't play a way to play it, and keeps it in its place", () => {
    const missing = blendItem(2, { playable: false, availability: { code: "unavailable", label: "Can't be played right now" }, reference: { title: "Song t2", artist: "Artist t2", album: null, external_recording_id: null, reason: "file_missing", reason_label: "The file is missing" } });
    const items = [blendItem(0), blendReference(1), missing, blendItem(3)];
    render(<BlendTrackList items={items} label="Playlist" blendId={BLEND} feedback={() => <button type="button">Like</button>} />);
    const rows = within(screen.getByRole("list", { name: "Playlist" })).getAllByRole("listitem");
    expect(rows.map((r) => r.getAttribute("aria-label"))).toEqual([
      "Song t0 by Artist t0",
      "Gone 1 by Someone 1, you can’t play it: Not in your library",
      "Song t2 by Artist t2, you can’t play it: The file is missing",
      "Song t3 by Artist t3",
    ]);
    expect(rows.map((r) => within(r).getByText(/^\d+$/).textContent)).toEqual(["1", "2", "3", "4"]);
    for (const row of screen.getAllByTestId("blend-reference-row")) {
      expect(within(row).queryByRole("button", { name: /play/i })).toBeNull();
      fireEvent.keyDown(row, { key: "Enter" });
      fireEvent.doubleClick(row);
      fireEvent.click(row);
    }
    expect(play).not.toHaveBeenCalled();
    expect(within(rows[2]).getByTestId("blend-reference-reason")).toHaveTextContent("You can’t play it: The file is missing");
    expect(within(rows[0]).getByRole("button", { name: "Play Song t0" })).toBeInTheDocument();
  });

  it("plays the playable tracks from the row chosen, in the Blend's context", async () => {
    const items = [blendItem(0), blendReference(1), blendItem(2), blendItem(3)];
    render(<BlendTrackList items={items} label="Playlist" blendId={BLEND} />);
    await userEvent.setup().click(screen.getByRole("button", { name: "Play Song t2" }));
    expect(play).toHaveBeenCalledWith([items[0].track, items[2].track, items[3].track], 1, { context });
  });

  it("plays through the whole playlist from a section of it", async () => {
    const all = [blendItem(0, { section: "curated" }), blendItem(1), blendItem(2)];
    render(<BlendTrackList items={all.slice(1)} playScope={all} label="Made for you" blendId={BLEND} numberFrom={2} />);
    expect(within(screen.getAllByRole("listitem")[0]).getByText("2")).toBeInTheDocument();
    await userEvent.setup().click(screen.getByRole("button", { name: "Play Song t2" }));
    expect(play).toHaveBeenCalledWith([all[0].track, all[1].track, all[2].track], 2, { context });
  });

  it("describes each row by its badges, reason and what plays instead, but not by its feedback", () => {
    const items = [
      blendItem(0, { section: "curated", reason: { code: "curated", text: "Added by Ana", people: [] } }),
      blendItem(1, { pinned: true, new: true }),
      blendItem(2, { key: "t:theirs", track: blendTrack("mine"), substitute: { kind: "version", label: "Another version of this song, because you can't play the one in this Blend" } }),
      blendReference(3, { section: null, reason: null }),
    ];
    render(
      <BlendTrackList
        items={items}
        label="Playlist"
        blendId={BLEND}
        proposed={(item) => item.key === "t:theirs"}
        feedback={(item) => (item.key === "t:t1" ? <span>Counts with the next update</span> : null)}
        trailing={() => <span>2 likes</span>}
      />,
    );
    const rows = screen.getAllByRole("listitem");
    expect(rows[0]).toHaveAccessibleDescription("Added Added by Ana");
    expect(rows[1]).toHaveAccessibleDescription("Pinned New Ben plays Artist t1 a lot");
    expect(rows[2]).toHaveAccessibleDescription(/^Proposed Ben plays Artist t2 a lot Another version of this song/);
    expect(within(rows[2]).getByTestId("blend-substitute")).toBeInTheDocument();
    expect(rows[3]).not.toHaveAttribute("aria-describedby");
    expect(within(rows[1]).getByTestId("blend-item-feedback")).toHaveTextContent("Counts with the next update");
    expect(screen.getAllByTestId("blend-item-feedback")).toHaveLength(1);
    expect(within(rows[3]).getByText("2 likes")).toBeInTheDocument();
    expect(itemBadges(items[1], { markNew: false })).toEqual(["Pinned"]);
  });

  it("counts what the person's restrictions hide, and shows long lists in pages", async () => {
    const items = Array.from({ length: 5 }, (_, i) => blendItem(i));
    render(<BlendTrackList items={items} label="Playlist" blendId={BLEND} limit={2} hidden={3} skipped={1} />);
    expect(screen.getAllByRole("listitem")).toHaveLength(2);
    await userEvent.setup().click(screen.getByTestId("blend-track-list-more"));
    expect(screen.getAllByRole("listitem")).toHaveLength(4);
    expect(screen.getByTestId("blend-track-list-left-out")).toHaveTextContent(
      "3 tracks are hidden by your library restrictions. 1 track you can’t play is left out, as this Blend’s rules ask.",
    );
  });

  it("gives rows that can and can't be played the same extra attributes, keeping a reference row's own", () => {
    const keys: string[] = [];
    render(
      <BlendTrackList
        items={[blendItem(0), blendReference(1)]}
        label="Playlist"
        blendId={BLEND}
        rowProps={(item, index) => {
          keys.push(item.key);
          return { "aria-keyshortcuts": "Alt+ArrowUp Alt+ArrowDown", className: `row-${index}` } as const;
        }}
      />,
    );
    const rows = within(screen.getByRole("list", { name: "Playlist" })).getAllByRole("listitem");
    expect(keys).toEqual(["t:t0", blendReference(1).key]);
    for (const row of rows) expect(row).toHaveAttribute("aria-keyshortcuts", "Alt+ArrowUp Alt+ArrowDown");
    expect(rows[1]).toHaveClass("row-1");
    expect(rows[1]).toHaveAttribute("aria-label", "Gone 1 by Someone 1, you can’t play it: Not in your library");
    expect(rows[1]).toHaveAttribute("data-testid", "blend-reference-row");
  });

  it("shows the empty state and the hidden count when nothing is left to show", () => {
    render(<BlendTrackList items={[]} label="Playlist" blendId={BLEND} hidden={1} empty={<p>No playlist yet.</p>} />);
    expect(screen.getByText("No playlist yet.")).toBeInTheDocument();
    expect(screen.queryByRole("list")).toBeNull();
    expect(screen.getByTestId("blend-track-list-left-out")).toHaveTextContent("1 track is hidden by your library restrictions.");
  });
});
