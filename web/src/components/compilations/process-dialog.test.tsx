import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { CompilationImport } from "@/lib/api/types";
import type { SourcePlaylist } from "@/lib/compilations/split";
import { ProcessDialog } from "./process-dialog";

const process = vi.fn();
const playlists = vi.fn();

vi.mock("@/lib/compilations/split", async (original) => {
  const actual = await original<typeof import("@/lib/compilations/split")>();
  return { ...actual, splitApi: { ...actual.splitApi, process: (id: string, body: unknown) => process(id, body), playlists: (id: string) => playlists(id) } };
});
vi.mock("@/lib/auth/auth-provider", () => ({ useCurrentUser: () => ({ id: "me", permissions: ["imports.create", "library.manage"] }) }));
vi.mock("./use-compilation-options", () => ({ useCompilationOptions: () => ({ data: { enabled: true, default_mode: "virtual", ffmpeg: true, min_segment_s: 10, tracklist_providers: [] } }) }));
vi.mock("@/lib/api/endpoints", () => ({ libraryApi: { roots: () => Promise.resolve({ items: [] }) } }));

const place = (id: string, name: string, extra: Partial<SourcePlaylist> = {}): SourcePlaylist => ({
  id,
  name,
  kind: "custom",
  owned: true,
  entries: 1,
  replaceable: true,
  reason: null,
  suggested: false,
  ...extra,
});

function compilation(options: Record<string, unknown> = {}): CompilationImport {
  return {
    id: "imp",
    name: "Night Album",
    album: "Night Album",
    album_artist: null,
    same_artist: false,
    chapter_origin: "description",
    mode: null,
    status: "draft",
    options,
    playlist_id: null,
    report: {},
    error: null,
    source: { kind: "url", track_id: "original", url: null, provider: "youtube", download_job_id: "job", title: "Night Album", duration_ms: 120_000, status: "ready", error: null, stream_url: null, has: { chapters: false, cue: false, description: true }, description: null, removable: true },
    chapters: [
      { id: "c1", position: 1, start_ms: 0, end_ms: 60_000, title: "Opening", artist: null, album: null, excluded: false, uncertain: false, status: "pending", track_id: null, error: null },
      { id: "c2", position: 2, start_ms: 60_000, end_ms: 120_000, title: "Closing", artist: null, album: null, excluded: false, uncertain: false, status: "pending", track_id: null, error: null },
    ],
    created_at: "2026-12-04T00:00:00Z",
    started_at: null,
    finished_at: null,
  } as CompilationImport;
}

function renderDialog(imp: CompilationImport) {
  const onStarted = vi.fn();
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <ProcessDialog imp={imp} onClose={vi.fn()} onStarted={onStarted} />
    </QueryClientProvider>,
  );
  return { onStarted };
}

beforeEach(() => {
  process.mockReset().mockResolvedValue(compilation());
  playlists.mockReset().mockResolvedValue({
    items: [
      place("road", "Road trip", { suggested: true }),
      place("chill", "Chill", { entries: 2 }),
      place("smart", "Recently added", { kind: "smart", replaceable: false, reason: "A smart playlist: its rules choose its tracks." }),
    ],
  });
});

describe("ProcessDialog: the tracks take the recording's place (Phase 35)", () => {
  it("lists the playlists holding it, ticks the download's playlist and sends the choice", async () => {
    const user = userEvent.setup();
    const { onStarted } = renderDialog(compilation({ download_job_id: "job", replace_in_playlists: ["road"], create_playlist: false, review: "Check it." }));
    const road = await screen.findByRole("checkbox", { name: /Road trip/ });
    expect(road).toBeChecked();
    expect(screen.getByRole("checkbox", { name: /Chill/ })).not.toBeChecked();
    expect(screen.getByRole("checkbox", { name: /Chill/ })).toHaveAccessibleName(/It’s in there 2 times/);
    const smart = screen.getByRole("checkbox", { name: /Recently added/ });
    expect(smart).toBeDisabled();
    expect(screen.getByTestId("replace-in-playlists")).toHaveTextContent("A smart playlist: its rules choose its tracks.");
    // The tracks go into the playlist, so no extra one by default.
    expect(screen.getByRole("switch", { name: "Make a playlist" })).not.toBeChecked();

    await user.click(screen.getByRole("checkbox", { name: /Chill/ }));
    await user.click(screen.getByRole("button", { name: "Make virtual tracks" }));
    await waitFor(() => expect(process).toHaveBeenCalledWith("imp", expect.objectContaining({ mode: "virtual", create_playlist: false, replace_in_playlists: ["road", "chill"] })));
    await waitFor(() => expect(onStarted).toHaveBeenCalled());
  });

  it("replaces nothing unless asked when the track was split from the library", async () => {
    playlists.mockResolvedValue({ items: [place("road", "Road trip")] });
    const user = userEvent.setup();
    renderDialog(compilation());
    const road = await screen.findByRole("checkbox", { name: /Road trip/ });
    expect(road).not.toBeChecked();
    expect(screen.getByRole("switch", { name: "Make a playlist" })).toBeChecked();
    await user.click(screen.getByRole("button", { name: "Make virtual tracks" }));
    await waitFor(() => expect(process).toHaveBeenCalledWith("imp", expect.objectContaining({ create_playlist: true, replace_in_playlists: [] })));
    // Ticked, the "Make a playlist" switch explains it's optional now.
    await user.click(road);
    expect(screen.getByRole("switch", { name: "Make a playlist" })).toHaveAccessibleDescription("Optional: the tracks already go into the playlists you chose.");
  });

  it("shows no playlist choice when no playlist holds the recording", async () => {
    playlists.mockResolvedValue({ items: [] });
    const user = userEvent.setup();
    renderDialog(compilation());
    await waitFor(() => expect(playlists).toHaveBeenCalledWith("imp"));
    expect(screen.queryByTestId("replace-in-playlists")).toBeNull();
    await user.click(screen.getByRole("button", { name: "Make virtual tracks" }));
    await waitFor(() => expect(process).toHaveBeenCalledWith("imp", expect.objectContaining({ replace_in_playlists: [] })));
  });
});
