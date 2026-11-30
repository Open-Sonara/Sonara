import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { tracksApi } from "@/lib/api/endpoints";
import type { ApiTrack, Lyrics, LyricsCandidate, LyricsCandidates } from "@/lib/api/types";
import { setPositionReader } from "@/lib/player/position";
import { useLyricsChangeStore } from "@/stores/lyrics-change-store";
import { usePlayerStore } from "@/stores/player-store";
import { useUiStore } from "@/stores/ui-store";
import { LyricsChangeHost, LyricsPreviewBar, useLyricsPreview } from "./lyrics-change";

const nav = vi.hoisted(() => ({ push: vi.fn(), pathname: "/albums/a1" }));
const shown = vi.hoisted(() => ({ id: "t1" }));
vi.mock("next/navigation", () => ({ useRouter: () => ({ push: nav.push, back: vi.fn() }), usePathname: () => nav.pathname }));
vi.mock("@/components/connect/use-remote", () => ({
  useDisplayedTrack: () => ({ track: shown.id ? { id: shown.id, title: "Song", artists: [] } : null, remote: null }),
  useRemoteDevice: () => null,
  useRemotePosition: () => 0,
  useRemoteState: () => null,
  sendRemoteCommand: vi.fn(),
}));

const lrclib: LyricsCandidate = {
  id: "lrclib:11",
  source: "lrclib",
  current: false,
  provider_id: "11",
  title: "Northern Lights",
  artist: "Aurora Band",
  album: "Sky",
  duration_ms: 200_000,
  duration_match: true,
  signature: true,
  kind: "synced",
  synced: true,
  word_synced: false,
  instrumental: false,
  lines: [
    { time_ms: 500, text: "Over the ridge", words: [] },
    { time_ms: 2000, text: "The sky turns green", words: [] },
  ],
  plain: "Over the ridge\nThe sky turns green",
  lrc: "[00:00.50]Over the ridge\n[00:02.00]The sky turns green",
  offset_ms: 0,
  locked: false,
};
const current: LyricsCandidate = { ...lrclib, id: "current", source: "user", current: true, provider_id: null, title: null, artist: null, album: null, duration_ms: null, duration_match: null, signature: false, locked: true, lines: [{ time_ms: 400, text: "Over the ridge", words: [] }] };
const far: LyricsCandidate = { ...lrclib, id: "lrclib:33", provider_id: "33", title: "Northern Lights (Extended)", duration_ms: 260_000, duration_match: false, signature: false, kind: "plain", synced: false, lines: [], lrc: null };
const listing: LyricsCandidates = { track_id: "t1", duration_ms: 200_000, items: [current, lrclib, far], lrclib: "ok", lrclib_error: null };
const stored = { track_id: "t1", status: "found", source: "user", synced: true, offset_ms: 0, lines: current.lines, locked: true } as Lyrics;

/** The lyrics view as the side panel and the full view show it during a preview. */
function PreviewView() {
  const previewing = useLyricsPreview("t1");
  if (!previewing) return <p>Official lyrics</p>;
  return (
    <div>
      <LyricsPreviewBar preview={previewing.preview} />
      <p data-testid="preview-offset">{previewing.lyrics.offset_ms}</p>
    </div>
  );
}

function renderHost() {
  return render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <LyricsChangeHost />
      <PreviewView />
    </QueryClientProvider>,
  );
}

let position = 1;

beforeEach(() => {
  shown.id = "t1";
  nav.pathname = "/albums/a1";
  nav.push.mockReset();
  position = 1;
  setPositionReader(() => position);
  vi.spyOn(tracksApi, "lyricsCandidates").mockResolvedValue(listing);
  vi.spyOn(tracksApi, "lyrics").mockResolvedValue(stored);
  useLyricsChangeStore.setState({ chooser: null, preview: null, step: "preview" });
  useUiStore.setState({ rightPanelOpen: false, fullScreenPlayerOpen: false });
  usePlayerStore.setState({ queue: [{ uid: "u1", track: { id: "t1", title: "Song", artists: [] } } as never], index: 0, isPlaying: true, currentTime: 1, duration: 200 });
});

afterEach(() => setPositionReader(null));

const open = () => act(() => useLyricsChangeStore.getState().openChooser({ trackId: "t1", title: "Song · Someone" }));

describe("changing lyrics", () => {
  it("lists the candidates, previews one, nudges and taps its timing, then confirms it", async () => {
    const choose = vi.spyOn(tracksApi, "chooseLyrics").mockResolvedValue({ ...stored, source: "lrclib", offset_ms: 350 } as Lyrics);
    renderHost();
    open();
    const user = userEvent.setup();
    const cards = await screen.findAllByTestId("lyrics-candidate");
    expect(cards.map((c) => c.getAttribute("data-candidate"))).toEqual(["current", "lrclib:11", "lrclib:33"]);
    expect(cards[0]).toHaveTextContent("In use now · Edited by hand");
    expect(cards[1]).toHaveTextContent("LRCLIB");
    expect(cards[1]).toHaveTextContent("Exact match");
    expect(cards[1]).toHaveTextContent("Matches the song’s length");
    expect(cards[1]).toHaveTextContent("Over the ridge / The sky turns green");
    expect(cards[2]).toHaveTextContent("Plain text");
    expect(cards[2]).toHaveTextContent("60 s longer than the song");
    expect(screen.getByText("Official lyrics")).toBeInTheDocument();

    await user.click(cards[1]);
    // The song is playing here: the preview starts, and the lyrics view opens to show it.
    expect(screen.queryByTestId("lyrics-chooser")).toBeNull();
    expect(nav.push).toHaveBeenCalledWith("/lyrics");
    const bar = screen.getByTestId("lyrics-preview");
    expect(bar).toHaveAttribute("data-candidate", "lrclib:11");
    expect(bar).toHaveTextContent("The song’s lyrics don’t change until you choose to use these.");
    expect(screen.getByTestId("lyrics-preview-offset")).toHaveTextContent("As timed");

    await user.click(screen.getByRole("button", { name: "Show lines 0.1 s later" }));
    expect(screen.getByTestId("lyrics-preview-offset")).toHaveTextContent("Lines 0.1 s later");
    expect(screen.getByTestId("preview-offset")).toHaveTextContent("100");
    await user.click(screen.getByRole("button", { name: "Show lines 10 ms earlier" }));
    expect(screen.getByTestId("lyrics-preview-offset")).toHaveTextContent("Lines 90 ms later");
    // Keys: Shift+] is a second later, 0 resets.
    act(() => void fireEvent.keyDown(window, { code: "BracketRight", key: "}", shiftKey: true }));
    expect(screen.getByTestId("lyrics-preview-offset")).toHaveTextContent("Lines 1.09 s later");
    act(() => void fireEvent.keyDown(window, { code: "Digit0", key: "0" }));
    expect(screen.getByTestId("lyrics-preview-offset")).toHaveTextContent("As timed");

    // Tap as the next line starts: it's sung at 2.35 s, timed at 2 s, so the lines show 0.35 s later.
    act(() => usePlayerStore.setState({ currentTime: 2.2 }));
    expect(screen.getByTestId("lyrics-preview-tap-line")).toHaveTextContent("The sky turns green");
    position = 2.35;
    await user.click(screen.getByTestId("lyrics-preview-tap"));
    expect(screen.getByTestId("lyrics-preview-offset")).toHaveTextContent("Lines 350 ms later");

    await user.click(screen.getByTestId("lyrics-preview-use"));
    const dialog = await screen.findByRole("alertdialog");
    expect(within(dialog).getByTestId("lyrics-confirm-details")).toHaveTextContent("Replaces the lyrics edited by hand.");
    expect(dialog).toHaveTextContent("Timing: lines 350 ms later.");
    expect(dialog).toHaveTextContent("can’t be shared back");
    expect(choose).not.toHaveBeenCalled();
    await user.click(within(dialog).getByRole("button", { name: "Use these lyrics" }));
    expect(choose).toHaveBeenCalledWith("t1", { candidate: "lrclib:11", offset_ms: 350 });
    await waitFor(() => expect(screen.getByText("Official lyrics")).toBeInTheDocument());
    expect(useLyricsChangeStore.getState().preview).toBeNull();
  });

  it("cancels without changing anything, and another song ends the preview", async () => {
    const choose = vi.spyOn(tracksApi, "chooseLyrics");
    nav.pathname = "/lyrics";
    const { rerender } = renderHost();
    open();
    const user = userEvent.setup();
    await user.click((await screen.findAllByTestId("lyrics-candidate"))[1]);
    expect(nav.push).not.toHaveBeenCalled(); // already on the lyrics view
    await user.click(screen.getByTestId("lyrics-preview-cancel"));
    expect(screen.getByText("Official lyrics")).toBeInTheDocument();
    open();
    await user.click((await screen.findAllByTestId("lyrics-candidate"))[1]);
    expect(screen.getByTestId("lyrics-preview")).toBeInTheDocument();
    shown.id = "t2";
    rerender(
      <QueryClientProvider client={new QueryClient()}>
        <LyricsChangeHost />
        <PreviewView />
      </QueryClientProvider>,
    );
    await waitFor(() => expect(useLyricsChangeStore.getState().preview).toBeNull());
    expect(choose).not.toHaveBeenCalled();
  });

  it("asks before playing a song that isn't playing, then previews against it", async () => {
    shown.id = "other";
    usePlayerStore.setState({ queue: [{ uid: "u0", track: { id: "other", title: "Other", artists: [] } } as never], index: 0, isPlaying: false });
    vi.spyOn(tracksApi, "get").mockResolvedValue({ id: "t1", title: "Song", artists: [], playability: "direct" } as unknown as ApiTrack);
    renderHost();
    open();
    const user = userEvent.setup();
    await user.click((await screen.findAllByTestId("lyrics-candidate"))[1]);
    expect(screen.getByRole("heading", { name: "Play the song to preview?" })).toBeInTheDocument();
    expect(useLyricsChangeStore.getState().preview).toBeNull();
    await user.click(screen.getByRole("button", { name: "Play and preview" }));
    await waitFor(() => expect(useLyricsChangeStore.getState().preview?.candidate.id).toBe("lrclib:11"));
    const player = usePlayerStore.getState();
    expect(player.queue.map((e) => e.track.id)).toEqual(["other", "t1"]); // the queue carries on after it
    expect(player.index).toBe(1);
    expect(player.isPlaying).toBe(true);
  });
});
