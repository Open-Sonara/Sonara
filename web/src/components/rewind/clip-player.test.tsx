import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { Track } from "@/lib/player/types";
import { initialPlayerData, usePlayerStore } from "@/stores/player-store";

const { toast } = vi.hoisted(() => ({ toast: { error: vi.fn(), success: vi.fn(), info: vi.fn() } }));
vi.mock("sonner", () => ({ toast }));
vi.mock("next/navigation", () => ({ useRouter: () => ({ push: vi.fn(), replace: vi.fn() }), useSearchParams: () => new URLSearchParams() }));

import { ClipPlayer } from "./quiz";

const track = (id: string): Track => ({
  id,
  title: `Song ${id}`,
  artists: [{ id: "a1", name: "Kaito" }],
  album: null,
  duration_ms: 200_000,
  artwork_url: null,
  stream_url: `/api/v1/tracks/${id}/stream`,
});

const clip = { url: "/api/v1/blends/b/challenges/c/questions/0/clip", duration_s: 10 };
let play: ReturnType<typeof vi.fn>;
let pause: ReturnType<typeof vi.fn>;

/** What normal playback is: the queue, where in it, how far into the track, and whether it plays. */
function playback() {
  const s = usePlayerStore.getState();
  return { queue: s.queue.map((e) => e.track.id), index: s.index, at: s.currentTime, context: s.context, playing: s.isPlaying };
}

beforeEach(() => {
  toast.error.mockReset();
  usePlayerStore.setState({ ...initialPlayerData });
  usePlayerStore.getState().restoreQueue([track("a"), track("b"), track("c")], 1, { positionSeconds: 42, shuffle: false, repeat: "off", context: { type: "blend", id: "b" } });
  play = vi.fn(async () => undefined);
  pause = vi.fn(function (this: HTMLMediaElement) {
    this.dispatchEvent(new Event("pause"));
  });
  vi.spyOn(HTMLMediaElement.prototype, "play").mockImplementation(play as never);
  vi.spyOn(HTMLMediaElement.prototype, "pause").mockImplementation(pause as never);
  vi.spyOn(HTMLMediaElement.prototype, "load").mockImplementation(() => undefined);
  vi.spyOn(HTMLMediaElement.prototype, "readyState", "get").mockReturnValue(4);
});

afterEach(() => {
  cleanup(); // while the media element is still mocked
  vi.restoreAllMocks();
});

describe("a quiz clip and normal playback", () => {
  it("pauses what plays while the clip runs, and goes on where it was when the clip is stopped", async () => {
    act(() => usePlayerStore.getState().play());
    const before = playback();
    expect(before).toMatchObject({ queue: ["a", "b", "c"], index: 1, at: 42, playing: true });
    const user = userEvent.setup();
    render(<ClipPlayer clip={clip} label="Play the clip" />);
    await user.click(screen.getByRole("button", { name: "Play the clip" }));
    expect(play).toHaveBeenCalledTimes(1);
    expect(playback()).toEqual({ ...before, playing: false });
    await user.click(screen.getByRole("button", { name: "Stop the clip" }));
    expect(playback()).toEqual(before); // the same queue, track, position and context, playing again
    expect(screen.getByRole("button", { name: "Play the clip" })).toBeInTheDocument();
  });

  it("goes on when the clip ends, and when the question or the quiz closes", async () => {
    act(() => usePlayerStore.getState().play());
    const user = userEvent.setup();
    const view = render(<ClipPlayer clip={clip} label="Play the clip" />);
    const audio = view.container.querySelector("audio")!;
    await user.click(screen.getByRole("button", { name: "Play the clip" }));
    expect(usePlayerStore.getState().isPlaying).toBe(false);
    act(() => void fireEvent.ended(audio));
    expect(usePlayerStore.getState().isPlaying).toBe(true);

    await user.click(screen.getByRole("button", { name: "Play the clip" }));
    expect(usePlayerStore.getState().isPlaying).toBe(false);
    view.unmount();
    expect(playback()).toMatchObject({ queue: ["a", "b", "c"], index: 1, at: 42, playing: true });
  });

  it("starts nothing that wasn't playing, and leaves the player to whoever starts it during the clip", async () => {
    const user = userEvent.setup();
    const view = render(<ClipPlayer clip={clip} label="Play the clip" />);
    await user.click(screen.getByRole("button", { name: "Play the clip" }));
    await user.click(screen.getByRole("button", { name: "Stop the clip" }));
    expect(usePlayerStore.getState().isPlaying).toBe(false); // it was paused before

    act(() => usePlayerStore.getState().play());
    await user.click(screen.getByRole("button", { name: "Play the clip" }));
    expect(usePlayerStore.getState().isPlaying).toBe(false);
    pause.mockClear();
    act(() => usePlayerStore.getState().play()); // they start the music themselves: the clip stops
    expect(pause).toHaveBeenCalled();
    expect(screen.getByRole("button", { name: "Play the clip" })).toBeInTheDocument();
    act(() => usePlayerStore.getState().pause()); // and pause it again
    view.unmount();
    expect(usePlayerStore.getState().isPlaying).toBe(false); // closing the question doesn't start it once more
  });

  it("gives playback back when the clip can't be played", async () => {
    act(() => usePlayerStore.getState().play());
    play.mockRejectedValueOnce(new Error("NotAllowedError"));
    const user = userEvent.setup();
    render(<ClipPlayer clip={clip} label="Play the clip" />);
    await user.click(screen.getByRole("button", { name: "Play the clip" }));
    expect(toast.error).toHaveBeenCalledWith("Couldn’t play the clip.");
    expect(playback()).toMatchObject({ index: 1, at: 42, playing: true });
  });
});
