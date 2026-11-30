import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { VideoLink } from "@/lib/api/types";
import type { Track } from "@/lib/player/types";
import { setVideoEngine, type VideoEngine, type VideoOutput } from "@/lib/player/video-bridge";
import { closeVideo, openVideo, setVideoHandoff } from "@/lib/videos/switch";
import { initialPlayerData, usePlayerStore } from "@/stores/player-store";
import { useVideoStore } from "@/stores/video-store";
import { canHandOff, handoffStatus, VideoStage } from "./video-stage";

vi.mock("@/lib/auth/auth-provider", () => ({
  useAuth: () => ({ user: null, preferences: null, applyPreferences: () => undefined }),
}));

const track = (id: string): Track => ({ id, title: `Song ${id}`, artists: [], album: null, duration_ms: 200_000, artwork_url: null, stream_url: `/api/v1/tracks/${id}/stream` });

function link(playback: VideoLink["video"]["playback"], over: Partial<VideoLink> = {}): VideoLink {
  return {
    video: {
      id: "v1",
      title: "The video",
      artist: "Artist",
      kind: "official",
      source: "local",
      official: true,
      channel: null,
      duration_ms: 200_000,
      thumbnail_artwork_id: null,
      thumbnail_url: null,
      local_copy: true,
      playback,
      captions: [],
    },
    status: "confirmed",
    confidence: 1,
    same_recording: true,
    sync_offset_ms: 0,
    is_default: true,
    decided_at: null,
    ...over,
  } as VideoLink;
}

const file = () => link({ type: "file", stream_url: "/api/v1/videos/v1/stream", direct: true, qualities: [], width: 1280, height: 720 } as VideoLink["video"]["playback"]);
const dailymotion = () =>
  link({ type: "dailymotion", embed_url: "https://www.dailymotion.com/embed/video/x8abc12", watch_url: "https://www.dailymotion.com/video/x8abc12" } as VideoLink["video"]["playback"]);

function stubEngine() {
  const outputs: VideoOutput[] = [];
  const engine: VideoEngine = {
    song: () => ({ position: 12, paused: false, ready: true, rate: 1 }),
    fadeSong: vi.fn(),
    playSong: vi.fn(),
    pauseSong: vi.fn(),
    seekSong: vi.fn(),
    nudgeSong: vi.fn(),
    setOwner: vi.fn(),
    connectVideo: (out) => {
      outputs.push(out);
      out.setMuted(true);
      return { fade: vi.fn(), hold: vi.fn(), disconnect: vi.fn() };
    },
    preloadNext: vi.fn(),
    nextFromVideo: vi.fn(() => true),
    reportProgress: vi.fn(),
  };
  return { engine, outputs };
}

beforeEach(() => {
  localStorage.clear();
  usePlayerStore.setState({ ...initialPlayerData });
  usePlayerStore.getState().setQueue([track("t1"), track("t2")], 0, { autoplay: true });
  useVideoStore.setState({ active: null, phase: null, theater: false });
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => new Response("0", { status: 206, headers: { "Content-Range": "bytes 0-0/1000" } })),
  );
});

afterEach(() => {
  setVideoEngine(null);
  setVideoHandoff(null);
  vi.unstubAllGlobals();
});

describe("the song hands over to its video (Phase 32)", () => {
  it("hands over to a file video or YouTube when the engine is there, not to Vimeo or Dailymotion", () => {
    expect(canHandOff(file())).toBe(false);
    setVideoEngine(stubEngine().engine);
    expect(canHandOff(file())).toBe(true);
    expect(canHandOff(link({ type: "youtube", embed_url: "https://www.youtube.com/embed/abcdefghijk", watch_url: "" } as VideoLink["video"]["playback"]))).toBe(true);
    expect(canHandOff(dailymotion())).toBe(false);
  });

  it("keeps the song playing while a file video loads muted, and goes back without stopping it", async () => {
    const { engine, outputs } = stubEngine();
    setVideoEngine(engine);
    render(<VideoStage />);
    act(() => openVideo("t1", file()));
    expect(usePlayerStore.getState().isPlaying).toBe(true);
    const stage = await screen.findByTestId("video-stage");
    expect(stage).toHaveAttribute("data-handoff", "loading");
    expect(screen.getByTestId("video-handoff-status")).toBeEmptyDOMElement();
    const video = (await screen.findByTestId("video-file")) as HTMLVideoElement;
    expect(video.muted).toBe(true);
    expect(video).toHaveAttribute("crossorigin", "anonymous");
    await waitFor(() => expect(outputs.at(-1)?.element).toBe(video));
    await userEvent.click(screen.getByRole("button", { name: "Back to audio (Esc)" }));
    expect(screen.queryByTestId("video-stage")).not.toBeInTheDocument();
    expect(usePlayerStore.getState().isPlaying).toBe(true);
    expect(engine.setOwner).not.toHaveBeenCalledWith(expect.objectContaining({ position: expect.any(Function) }));
    expect(engine.pauseSong).not.toHaveBeenCalled();
  });

  it("says what's happening while the song and the video hand over", async () => {
    expect(handoffStatus("loading", true)).toBeNull();
    expect(handoffStatus("syncing", true)).toBe("Syncing with the song…");
    expect(handoffStatus("syncing", false)).toBe("Switching to the video…");
    expect(handoffStatus("video", true)).toBeNull();
    expect(handoffStatus("returning", false)).toBe("Back to the song…");
    setVideoEngine(stubEngine().engine);
    render(<VideoStage />);
    act(() => openVideo("t1", { ...file(), same_recording: false }));
    await screen.findByTestId("video-stage");
    act(() => useVideoStore.getState().setPhase("syncing"));
    expect(screen.getByTestId("video-handoff-status")).toHaveTextContent("Switching to the video…");
    expect(usePlayerStore.getState().isPlaying).toBe(true);
  });

  it("pauses the song for videos it can't hand over to (Dailymotion), as before", async () => {
    setVideoEngine(stubEngine().engine);
    render(<VideoStage />);
    act(() => openVideo("t1", dailymotion()));
    expect(usePlayerStore.getState().isPlaying).toBe(false);
    expect(await screen.findByTestId("video-stage")).toHaveAttribute("data-handoff", "off");
    // Playing the song again puts the video aside.
    act(() => usePlayerStore.getState().play());
    expect(screen.queryByTestId("video-stage")).not.toBeInTheDocument();
  });

  it("pauses the song for another track's video", async () => {
    setVideoEngine(stubEngine().engine);
    render(<VideoStage />);
    act(() => openVideo("t2", file()));
    expect(usePlayerStore.getState().isPlaying).toBe(false);
    expect(await screen.findByTestId("video-stage")).toHaveAttribute("data-handoff", "off");
  });

  it("pauses the song without a stage that hands over (the desktop app's own stage)", () => {
    setVideoEngine(stubEngine().engine);
    openVideo("t1", file());
    expect(usePlayerStore.getState().isPlaying).toBe(false);
    expect(useVideoStore.getState().active?.handoff).toBe(false);
    closeVideo(null, { resume: true });
    expect(usePlayerStore.getState().isPlaying).toBe(true);
    expect(useVideoStore.getState().active).toBeNull();
  });
});
