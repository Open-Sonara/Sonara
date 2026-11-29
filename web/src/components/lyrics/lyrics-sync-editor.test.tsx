import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, fireEvent, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { tracksApi } from "@/lib/api/endpoints";
import type { Lyrics } from "@/lib/api/types";
import { setPositionReader } from "@/lib/player/position";
import { usePlaybackSettings } from "@/stores/playback-settings-store";
import { usePlayerStore } from "@/stores/player-store";
import { LyricsSyncEditor, keyLabel } from "./lyrics-sync-editor";

const lyrics = {
  track_id: "t1",
  status: "found",
  source: "lrclib",
  synced: false,
  word_synced: false,
  lines: [],
  plain: "Hello world\nGoodbye",
  lrc: null,
  language: "en",
  offset_ms: 0,
  locked: false,
  lookup: "later",
  fetched_at: null,
  next_retry_at: null,
  error: null,
  share: "disabled",
  share_reason: null,
  can_report: false,
} as Lyrics;

let position = 0;

function renderEditor(onOpenChange = vi.fn()) {
  return render(
    <QueryClientProvider client={new QueryClient()}>
      <LyricsSyncEditor trackId="t1" trackTitle="Song · Someone" lyrics={lyrics} open onOpenChange={onOpenChange} />
    </QueryClientProvider>,
  );
}

const key = (type: "keyDown" | "keyUp", code = "Space") => act(() => void fireEvent[type](window, { code, key: code === "Space" ? " " : code }));

beforeEach(() => {
  window.localStorage.clear();
  Element.prototype.scrollIntoView = vi.fn();
  position = 0;
  setPositionReader(() => position);
  usePlayerStore.setState({
    queue: [{ uid: "u1", track: { id: "t1", title: "Song", artists: [] } } as never],
    index: 0,
    isPlaying: true,
    currentTime: 0,
    duration: 200,
    play: vi.fn(),
    pause: vi.fn(),
    seek: vi.fn(),
  });
});

afterEach(() => setPositionReader(null));

describe("LyricsSyncEditor", () => {
  it("holds a key for each word and saves enhanced LRC", async () => {
    const save = vi.spyOn(tracksApi, "saveLyrics").mockImplementation(async () => ({ ...lyrics, word_synced: true }) as Lyrics);
    const onOpenChange = vi.fn();
    renderEditor(onOpenChange);
    const user = userEvent.setup();
    expect(screen.getByRole("textbox")).toHaveValue("Hello world\nGoodbye");
    await user.click(screen.getByRole("button", { name: "Start syncing" }));
    expect(screen.getByTestId("lyrics-sync-editor")).toHaveAttribute("data-step", "sync");
    for (const [down, up] of [[1.0, 1.4], [1.6, 2.2], [5.0, 5.8]]) {
      position = down;
      key("keyDown");
      position = up;
      key("keyUp");
    }
    expect(screen.getByText("3 of 3 words marked")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Review" }));
    await user.click(screen.getByRole("button", { name: /Save/ }));
    expect(save).toHaveBeenCalledWith("t1", {
      lrc: "[00:01.00]<00:01.00>Hello <00:01.40><00:01.60>world<00:02.20>\n[00:05.00]<00:05.00>Goodbye<00:05.80>",
      language: "en",
    });
    expect(onOpenChange).toHaveBeenCalledWith(false);
  });

  it("undoes with Backspace, takes the measured delay off, and slows the song only while open", async () => {
    window.localStorage.setItem("sonara.lyrics-sync", JSON.stringify({ mode: "lines", style: "tap", key: "KeyJ", latency: 200 }));
    const { unmount } = renderEditor();
    const user = userEvent.setup();
    await user.click(screen.getByRole("button", { name: "Start syncing" }));
    position = 3;
    key("keyDown", "KeyJ");
    key("keyUp", "KeyJ");
    expect(screen.getByText("1 of 2 lines marked")).toBeInTheDocument();
    expect(screen.getAllByText("00:02.80").length).toBeGreaterThan(0); // 3 s minus the 200 ms delay
    key("keyDown", "Backspace");
    expect(screen.getByText("0 of 2 lines marked")).toBeInTheDocument();
    key("keyDown"); // Space isn't the chosen key: nothing marked
    expect(screen.getByText("0 of 2 lines marked")).toBeInTheDocument();
    act(() => usePlaybackSettings.getState().setSpeedOverride(0.5));
    unmount();
    expect(usePlaybackSettings.getState().speedOverride).toBeNull();
  });

  it("asks for the song to play here when another one is playing", async () => {
    usePlayerStore.setState({ queue: [{ uid: "u2", track: { id: "other", title: "Other", artists: [] } } as never], index: 0 });
    renderEditor();
    await userEvent.setup().click(screen.getByRole("button", { name: "Start syncing" }));
    expect(screen.getByRole("alert")).toHaveTextContent("isn’t playing in this browser");
    expect(screen.getByTestId("sync-mark")).toBeDisabled();
  });

  it("names keys readably", () => {
    expect(keyLabel("Space")).toBe("Space");
    expect(keyLabel("KeyJ")).toBe("J");
    expect(keyLabel("Digit4")).toBe("4");
    expect(keyLabel("ShiftLeft")).toBe("Shift Left");
  });
});
