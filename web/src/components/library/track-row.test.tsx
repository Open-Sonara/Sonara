import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, fireEvent, render as rtlRender, screen, within } from "@testing-library/react";
import type { ReactElement } from "react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { ApiTrack } from "@/lib/api/types";
import type { Track } from "@/lib/player/types";
import { initialPlayerData, selectCurrentEntry, usePlayerStore } from "@/stores/player-store";
import { useOfflineStore } from "@/stores/offline-store";
import { TooltipProvider } from "@/components/ui/tooltip";
import { TrackList, TrackRow } from "./track-list";

vi.mock("@/components/metadata/use-metadata-actions", () => ({ useCanEditMetadata: () => false }));
vi.mock("./like-button", () => ({
  LikeButton: ({ title }: { title?: string }) => (
    <button type="button" aria-label={`Add to Liked Songs: ${title}`} onClick={(e) => e.stopPropagation()} />
  ),
}));
vi.mock("./track-menu", () => ({ TrackMenuItems: () => null }));

const api = { id: "t1", title: "Smells Like Teen Spirit", artists: [{ id: "a", name: "Malia J" }], album: null, duration_ms: 200_000, version_types: [], format: { codec: "mp3", container: "mp3" } } as unknown as ApiTrack;
const queued: Track = { id: "t1", title: api.title, artists: [{ id: "a", name: "Malia J" }], album: null, duration_ms: 200_000, artwork_url: null, stream_url: "/s/t1" };

const render = (ui: ReactElement) =>
  rtlRender(
    <QueryClientProvider client={new QueryClient()}>
      <TooltipProvider>{ui}</TooltipProvider>
    </QueryClientProvider>,
  );

beforeEach(() => usePlayerStore.setState({ ...initialPlayerData }));

describe("TrackRow", () => {
  it("shows moving bars on the playing track, and its button pauses and resumes instead of starting over", async () => {
    usePlayerStore.getState().setQueue([queued], 0);
    usePlayerStore.getState().play();
    const onPlay = vi.fn();
    render(<TrackRow track={api} number={1} onPlay={onPlay} />);
    expect(screen.getByTestId("now-playing-bars")).toHaveAttribute("data-playing");
    const button = screen.getByRole("button", { name: "Pause Smells Like Teen Spirit" });
    await userEvent.setup().click(button);
    expect(usePlayerStore.getState().isPlaying).toBe(false);
    expect(screen.getByTestId("now-playing-bars")).not.toHaveAttribute("data-playing");
    await userEvent.setup().click(screen.getByRole("button", { name: "Play Smells Like Teen Spirit" }));
    expect(usePlayerStore.getState().isPlaying).toBe(true);
    expect(onPlay).not.toHaveBeenCalled();
  });

  it("marks explicit tracks with an E named Explicit", () => {
    render(<TrackRow track={{ ...api, explicit: true }} number={1} onPlay={vi.fn()} />);
    expect(screen.getByRole("img", { name: "Explicit" })).toHaveTextContent("E");
  });

  it("starts another track with onPlay, and reveals its button on hover or keyboard focus only", async () => {
    render(<TrackRow track={api} number={3} onPlay={vi.fn()} />);
    expect(screen.queryByTestId("now-playing-bars")).toBeNull();
    const button = screen.getByRole("button", { name: "Play Smells Like Teen Spirit" });
    expect(button.className).toContain("group-hover:grid");
    expect(button.className).toContain("group-has-[:focus-visible]:grid");
    expect(button.className).not.toContain("focus-within");
  });

  it("dims a track stored on an unavailable location and says so, without hiding it (Phase 31)", () => {
    render(<TrackRow track={{ ...api, availability: "unavailable" }} number={1} onPlay={vi.fn()} />);
    const row = screen.getByRole("listitem", { name: "Smells Like Teen Spirit by Malia J, unavailable right now" });
    expect(row).toHaveAttribute("data-availability", "unavailable");
    expect(row.className).toContain("text-muted-foreground");
    expect(screen.getByTestId("availability-mark")).toHaveTextContent("Unavailable");
    expect(screen.getByRole("button", { name: "Play Smells Like Teen Spirit" })).toBeInTheDocument();
  });

  it("marks archived tracks, and nothing for cached ones or servers that store everything locally", () => {
    const { unmount } = render(<TrackRow track={{ ...api, availability: "archived" }} number={1} onPlay={vi.fn()} />);
    expect(screen.getByTestId("availability-mark")).toHaveTextContent("Archived");
    unmount();
    render(<TrackRow track={{ ...api, availability: "cached" }} number={2} onPlay={vi.fn()} />);
    expect(screen.queryByTestId("availability-mark")).toBeNull();
    expect(screen.getByRole("listitem", { name: "Smells Like Teen Spirit by Malia J" })).not.toHaveAttribute("data-availability");
  });
});

/** Phones (the layout below 768px) answer the phone media query; everything else doesn't. */
function setPhone(phone: boolean) {
  window.matchMedia = ((query: string) => ({
    matches: phone && query === "(max-width: 767px)",
    media: query,
    onchange: null,
    addEventListener() {},
    removeEventListener() {},
    addListener() {},
    removeListener() {},
    dispatchEvent: () => false,
  })) as unknown as typeof window.matchMedia;
}

/** A tap: what a finger sends (a short press, then the click the browser makes of it). */
function tap(element: Element, pointerType: "touch" | "pen" | "mouse" = "touch") {
  fireEvent.pointerDown(element, { pointerType });
  fireEvent.pointerUp(element, { pointerType });
  fireEvent.click(element);
}

const original = window.matchMedia;
afterEach(() => {
  window.matchMedia = original;
  vi.useRealTimers();
});

describe("TrackRow with touch and on phones", () => {
  const row = () => screen.getByRole("listitem", { name: "Smells Like Teen Spirit by Malia J" });

  it("plays the track on one tap with touch or a pen, on any screen (a tablet has the wide layout)", () => {
    setPhone(false);
    const onPlay = vi.fn();
    render(<TrackRow track={api} number={3} onPlay={onPlay} />);
    tap(row());
    expect(onPlay).toHaveBeenCalledTimes(1);
    tap(row(), "pen");
    expect(onPlay).toHaveBeenCalledTimes(2);
  });

  it("leaves a mouse on a wide screen to double-click (one click only selects the row)", () => {
    setPhone(false);
    const onPlay = vi.fn();
    render(<TrackRow track={api} number={3} onPlay={onPlay} />);
    tap(row(), "mouse");
    expect(onPlay).not.toHaveBeenCalled();
    fireEvent.doubleClick(row());
    expect(onPlay).toHaveBeenCalledTimes(1);
  });

  it("plays on one click in the phone layout, and a double click there doesn't start it twice", () => {
    setPhone(true);
    const onPlay = vi.fn();
    render(<TrackRow track={api} number={3} onPlay={onPlay} />);
    tap(row(), "mouse");
    fireEvent.doubleClick(row());
    expect(onPlay).toHaveBeenCalledTimes(1);
  });

  it("doesn't play after a touch and hold, which opens the track's menu on a phone", () => {
    setPhone(true);
    vi.useFakeTimers();
    const onPlay = vi.fn();
    render(<TrackRow track={api} number={3} onPlay={onPlay} />);
    // The open sheet hides the rest of the page from assistive technology: keep hold of the row.
    const held = row();
    fireEvent.pointerDown(held, { pointerType: "touch", clientX: 5, clientY: 5 });
    act(() => vi.advanceTimersByTime(600));
    fireEvent.pointerUp(held, { pointerType: "touch" });
    fireEvent.click(held);
    expect(onPlay).not.toHaveBeenCalled();
    expect(screen.getByTestId("track-sheet")).toBeInTheDocument();
  });

  it("doesn't play after a touch and hold on a tablet either (it opens the row's context menu there)", () => {
    setPhone(false);
    vi.useFakeTimers();
    const onPlay = vi.fn();
    render(<TrackRow track={api} number={3} onPlay={onPlay} />);
    const held = row();
    fireEvent.pointerDown(held, { pointerType: "touch" });
    act(() => vi.advanceTimersByTime(800));
    fireEvent.pointerUp(held, { pointerType: "touch" });
    fireEvent.click(held);
    expect(onPlay).not.toHaveBeenCalled();
  });

  it("leaves taps on the row's own controls to them: the heart and More (and the artist link, where there is one)", () => {
    setPhone(false);
    const onPlay = vi.fn();
    const { unmount } = render(<TrackRow track={api} number={3} onPlay={onPlay} />);
    const link = within(row()).getByRole("link", { name: "Malia J" });
    link.addEventListener("click", (e) => e.preventDefault());
    tap(link);
    expect(onPlay).not.toHaveBeenCalled();
    unmount();

    setPhone(true);
    render(<TrackRow track={api} number={3} onPlay={onPlay} />);
    tap(within(row()).getByRole("button", { name: "Add to Liked Songs: Smells Like Teen Spirit" }));
    tap(within(row()).getByRole("button", { name: "More actions for Smells Like Teen Spirit" }));
    expect(onPlay).not.toHaveBeenCalled();
    expect(screen.getByTestId("track-sheet")).toBeInTheDocument();
  });

  it("keeps the playing track playing on a tap instead of starting it over; a paused one plays this list from it", () => {
    setPhone(true);
    usePlayerStore.getState().setQueue([queued], 0);
    usePlayerStore.getState().play();
    const onPlay = vi.fn();
    render(<TrackRow track={api} number={1} onPlay={onPlay} />);
    tap(row());
    expect(usePlayerStore.getState().isPlaying).toBe(true);
    expect(onPlay).not.toHaveBeenCalled();
    // Paused (for example a queue from another list restored when Sonara opened): the tap plays this list from here.
    act(() => usePlayerStore.getState().pause());
    tap(row());
    expect(onPlay).toHaveBeenCalledTimes(1);
  });

  it("doesn't play a track that isn't saved on this device while offline", () => {
    setPhone(true);
    const before = useOfflineStore.getState();
    useOfflineStore.setState({ online: false, sizes: new Map() });
    try {
      const onPlay = vi.fn();
      render(<TrackRow track={api} number={1} onPlay={onPlay} />);
      tap(screen.getByRole("listitem"));
      expect(onPlay).not.toHaveBeenCalled();
    } finally {
      useOfflineStore.setState({ online: before.online, sizes: before.sizes });
    }
  });

  it("isn't draggable on a phone, even in a playlist that can be reordered (touch and hold opens the menu)", () => {
    setPhone(true);
    const { unmount } = render(<TrackRow track={api} number={1} onPlay={vi.fn()} rowProps={{ draggable: true }} />);
    expect(row()).toHaveAttribute("draggable", "false");
    unmount();
    setPhone(false);
    render(<TrackRow track={api} number={1} onPlay={vi.fn()} rowProps={{ draggable: true }} />);
    expect(row()).toHaveAttribute("draggable", "true");
  });
});

describe("TrackRow artists on a phone", () => {
  it("shows the artists as text, so a tap on them plays the row instead of leaving the page", () => {
    setPhone(true);
    const onPlay = vi.fn();
    render(<TrackRow track={api} number={3} onPlay={onPlay} />);
    const row = screen.getByRole("listitem", { name: "Smells Like Teen Spirit by Malia J" });
    expect(within(row).queryByRole("link")).toBeNull();
    tap(within(row).getByText("Malia J"));
    expect(onPlay).toHaveBeenCalledTimes(1);
  });
});

describe("TrackList on a phone", () => {
  const tracks = ["One", "Two", "Three"].map((title, i) => ({ ...api, id: `t${i + 1}`, title, track_number: i + 1 }) as ApiTrack);

  it("plays the tapped track, with the rest of the list after it as the queue", () => {
    setPhone(true);
    render(<TrackList tracks={tracks} context={{ type: "playlist", id: "p1" }} label="Playlist tracks" />);
    tap(screen.getByRole("listitem", { name: "Two by Malia J" }));
    const state = usePlayerStore.getState();
    expect(state.queue.map((e) => e.track.title)).toEqual(["One", "Two", "Three"]);
    expect(selectCurrentEntry(state)?.track.title).toBe("Two");
    expect(state.isPlaying).toBe(true);
    expect(state.context).toEqual({ type: "playlist", id: "p1" });
  });
});
