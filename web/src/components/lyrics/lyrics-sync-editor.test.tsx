import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, fireEvent, render, screen, within } from "@testing-library/react";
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

function renderEditor(onOpenChange = vi.fn(), save?: (lrc: string) => Promise<Lyrics>) {
  return render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <LyricsSyncEditor trackId="t1" trackTitle="Song · Someone" lyrics={lyrics} open onOpenChange={onOpenChange} save={save} />
    </QueryClientProvider>,
  );
}

const key = (type: "keyDown" | "keyUp", code = "Space") => act(() => void fireEvent[type](window, { code, key: code === "Space" ? " " : code }));

beforeEach(() => {
  vi.spyOn(tracksApi, "waveform").mockRejectedValue(new Error("no waveform yet"));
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
    seekBy: vi.fn(),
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

  it("shows that holding marks the word: it fills up and grows on the timeline", async () => {
    renderEditor();
    await userEvent.setup().click(screen.getByRole("button", { name: "Start syncing" }));
    expect(screen.getByTestId("sync-timeline")).toHaveAttribute("data-waveform", "false"); // no waveform: a time ruler
    position = 1.0;
    key("keyDown");
    const lines = within(screen.getByTestId("sync-lines"));
    expect(lines.getByText("Hello").closest("[data-recording]")).toHaveAttribute("data-recording", "true");
    expect(screen.getByTestId("sync-hold-fill")).toBeInTheDocument();
    expect(screen.getByTestId("sync-live-segment")).toHaveTextContent("Hello");
    expect(screen.getByTestId("sync-recording")).toHaveTextContent("Marking “Hello”");
    expect(screen.getByTestId("sync-mark")).toHaveAttribute("data-held", "true");
    expect(screen.getByTestId("sync-mark")).toHaveTextContent("Marking “Hello”: let go when it ends");
    position = 1.4;
    key("keyUp");
    expect(screen.queryByTestId("sync-live-segment")).toBeNull();
    expect(screen.queryByTestId("sync-hold-fill")).toBeNull();
    const marked = screen.getAllByTestId("sync-segment");
    expect(marked).toHaveLength(1);
    expect(marked[0]).toHaveAccessibleName(/^Hello, 1\.00 s to 1\.40 s/);
  });

  it("selects a mark on the timeline and fixes it with buttons, edge keys and undo", async () => {
    renderEditor();
    const user = userEvent.setup();
    await user.click(screen.getByRole("button", { name: "Start syncing" }));
    for (const [down, up] of [[1.0, 1.4], [1.6, 2.2]]) {
      position = down;
      key("keyDown");
      position = up;
      key("keyUp");
    }
    await user.click(screen.getAllByTestId("sync-segment")[1]);
    expect(screen.getByTestId("sync-selection")).toHaveTextContent("Selected: “world” 1.60–2.20 s");
    await user.click(screen.getByRole("button", { name: "Start of “world”: 10 ms later" }));
    expect(screen.getByTestId("sync-selection")).toHaveTextContent("“world” 1.61–2.20 s");
    // The edges are sliders: the arrow keys move them (Shift: 100 ms) instead of seeking the song.
    const end = screen.getByRole("slider", { name: "End of “world”" });
    end.focus();
    await user.keyboard("{Shift>}{ArrowRight}{/Shift}");
    expect(screen.getByTestId("sync-selection")).toHaveTextContent("“world” 1.61–2.30 s");
    expect(usePlayerStore.getState().seekBy).not.toHaveBeenCalled();
    expect(screen.getByTestId("sync-announcer")).toHaveTextContent("“world” 1.61–2.30 s");
    // The whole word moves with the arrow keys on it.
    screen.getAllByTestId("sync-segment")[1].focus();
    await user.keyboard("{ArrowLeft}");
    expect(screen.getByTestId("sync-selection")).toHaveTextContent("“world” 1.60–2.29 s");
    key("keyDown", "Backspace");
    expect(screen.getByTestId("sync-selection")).toHaveTextContent("“world” 1.61–2.30 s");
    // Replaying the line plays it from a second before.
    await user.click(screen.getByRole("button", { name: "Play this line" }));
    expect(usePlayerStore.getState().seek).toHaveBeenCalledWith(0);
    expect(usePlayerStore.getState().play).toHaveBeenCalled();
  });

  it("drags the selected mark's edge on the timeline", async () => {
    renderEditor();
    const user = userEvent.setup();
    await user.click(screen.getByRole("button", { name: "Start syncing" }));
    for (const [down, up] of [[1.0, 1.4], [1.6, 2.2]]) {
      position = down;
      key("keyDown");
      position = up;
      key("keyUp");
    }
    await user.click(screen.getAllByTestId("sync-segment")[1]);
    // Let the strip settle: at 2.2 s the playhead is 30% across a 5 s window, which starts at 0.7 s.
    await act(() => new Promise((resolve) => setTimeout(resolve, 60)));
    const strip = screen.getByTestId("sync-timeline");
    fireEvent.pointerDown(screen.getByTestId("sync-handle-end"), { button: 0, clientX: 180, pointerId: 1 });
    fireEvent.pointerMove(strip, { clientX: (2500 - 700) * 0.12, pointerId: 1 });
    expect(screen.getByRole("slider", { name: "End of “world”" })).toHaveAttribute("aria-valuetext", "2.50 s"); // drawn as it's dragged
    expect(screen.getByTestId("sync-selection")).toHaveTextContent("“world” 1.60–2.20 s"); // kept when let go
    fireEvent.pointerUp(strip, { clientX: (2500 - 700) * 0.12, pointerId: 1 });
    expect(screen.getByTestId("sync-selection")).toHaveTextContent("“world” 1.60–2.50 s");
    key("keyDown", "Backspace");
    expect(screen.getByTestId("sync-selection")).toHaveTextContent("“world” 1.60–2.20 s");
  });

  it("saves through the preview's choice when it was opened from there", async () => {
    window.localStorage.setItem("sonara.lyrics-sync", JSON.stringify({ mode: "lines", style: "tap", key: "Space", latency: 0 }));
    const saveSpy = vi.spyOn(tracksApi, "saveLyrics");
    const choose = vi.fn(async () => ({ ...lyrics, source: "user" }) as Lyrics);
    renderEditor(vi.fn(), choose);
    const user = userEvent.setup();
    await user.click(screen.getByRole("button", { name: "Start syncing" }));
    for (const t of [1, 5]) {
      position = t;
      key("keyDown");
      key("keyUp");
    }
    expect(screen.getAllByTestId("sync-marker")).toHaveLength(2); // syncing by line shows start markers
    expect(screen.getByTestId("sync-announcer")).toHaveTextContent("Line 2 marked.");
    await user.click(screen.getByRole("button", { name: "Review" }));
    await user.click(screen.getByRole("button", { name: /Save/ }));
    expect(choose).toHaveBeenCalledWith("[00:01.00]Hello world\n[00:05.00]Goodbye");
    expect(saveSpy).not.toHaveBeenCalled();
  });

  it("names keys readably", () => {
    expect(keyLabel("Space")).toBe("Space");
    expect(keyLabel("KeyJ")).toBe("J");
    expect(keyLabel("Digit4")).toBe("4");
    expect(keyLabel("ShiftLeft")).toBe("Shift Left");
  });
});
