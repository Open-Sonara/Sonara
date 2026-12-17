import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "@/lib/api/errors";
import type { BlendArtwork } from "@/lib/blend/artwork";
import { BLEND_ID, blendAccess, blendDetail, blendItem } from "@/lib/blend/fixtures";
import type { PreviewPlaylist } from "@/lib/blend/playlist";
import type { BlendJob } from "@/lib/blend/types";
import { ArtworkSettings } from "./artwork";
import { changesOf, draftOf, TryRules } from "./try-rules";

const { art, playlist, blends, toast } = vi.hoisted(() => ({
  art: { get: vi.fn(), choose: vi.fn(), upload: vi.fn(), reset: vi.fn(), redraw: vi.fn(), designs: vi.fn() },
  playlist: { preview: vi.fn(), readPreview: vi.fn() },
  blends: { options: vi.fn() },
  toast: { success: vi.fn(), error: vi.fn() },
}));
vi.mock("sonner", () => ({ toast }));
vi.mock("next/navigation", () => ({ useRouter: () => ({ push: vi.fn() }), usePathname: () => `/blends/${BLEND_ID}/settings` }));
vi.mock("@/lib/auth/auth-provider", () => ({ useAuth: () => ({ user: { id: "me", permissions: ["library.stream"] } }), useCurrentUser: () => ({ id: "me", permissions: ["library.stream"] }) }));
vi.mock("@/components/library/like-button", () => ({ LikeButton: () => null }));
vi.mock("@/components/library/track-menu", () => ({ TrackMenuItems: () => null, AddToPlaylistSub: () => null, AddToPlaylistItems: () => null }));
vi.mock("@/lib/blend/artwork", async (original) => ({ ...(await original<typeof import("@/lib/blend/artwork")>()), artworkApi: art }));
vi.mock("@/lib/blend/playlist", async (original) => ({ ...(await original<typeof import("@/lib/blend/playlist")>()), playlistApi: playlist }));
vi.mock("@/lib/blend/api", async (original) => {
  const actual = await original<typeof import("@/lib/blend/api")>();
  return { ...actual, blendsApi: { ...actual.blendsApi, ...blends } };
});

const layouts: BlendArtwork["layouts"] = [
  { id: "mosaic", label: "Album covers", description: "Four covers from the playlist." },
  { id: "initials", label: "Initials", description: "Everyone’s initials in their colors." },
  { id: "artists", label: "Artists", description: "The artists most played here." },
  { id: "gradient", label: "Colors", description: "Everyone’s colors." },
];
const artwork = (over: Partial<BlendArtwork> = {}): BlendArtwork => ({
  mode: "auto",
  layout: "mosaic",
  show_title: true,
  design: null,
  state: "ready",
  title_drawn: true,
  layouts,
  artwork_url: null,
  cover_urls: [],
  can_change: true,
  ...over,
});

function wrap(ui: ReactNode) {
  return render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>{ui}</QueryClientProvider>);
}

beforeEach(() => {
  for (const fn of [...Object.values(art), ...Object.values(playlist), ...Object.values(blends), ...Object.values(toast)]) fn.mockReset();
  art.get.mockResolvedValue(artwork());
  art.designs.mockResolvedValue({ items: [] });
  blends.options.mockResolvedValue({
    modes: [
      { id: "balanced", label: "Balanced", description: "" },
      { id: "discovery", label: "Discovery", description: "" },
    ],
    weightings: [{ id: "equal", label: "Equal", description: "" }],
    limits: { max_tracks: 300 },
  });
});

describe("the cover", () => {
  it("previews what Sonara would draw, with the server's words for each layout, before saving", async () => {
    art.choose.mockResolvedValue(artwork({ mode: "generated", layout: "initials", state: "drawing" }));
    wrap(<ArtworkSettings blend={blendDetail()} />);
    const section = await screen.findByTestId("blend-artwork");
    expect(section).toHaveTextContent("A mosaic of album covers from the playlist");
    expect(screen.queryByTestId("blend-artwork-preview")).toBeNull();
    await userEvent.click(within(section).getByRole("radio", { name: "Drawn by Sonara" }));
    expect(within(section).getByRole("radio", { name: "Initials" })).toHaveAccessibleDescription("Everyone’s initials in their colors.");
    expect(section).not.toHaveTextContent(/avatar/i);
    expect(screen.getByTestId("blend-artwork-preview")).toHaveAttribute("src", `/api/v1/blends/${BLEND_ID}/artwork/preview?layout=mosaic&show_title=true`);
    await userEvent.click(within(section).getByRole("radio", { name: "Initials" }));
    await userEvent.click(within(section).getByRole("switch", { name: "Write the Blend’s name on it" }));
    expect(screen.getByTestId("blend-artwork-preview")).toHaveAttribute("src", `/api/v1/blends/${BLEND_ID}/artwork/preview?layout=initials&show_title=false`);
    await userEvent.click(screen.getByTestId("blend-artwork-save"));
    await waitFor(() => expect(art.choose).toHaveBeenCalledWith(BLEND_ID, { mode: "generated", layout: "initials", show_title: false }));
    expect(toast.success).toHaveBeenCalledWith("Saved. The cover is being drawn.");
  });

  it("uploads a picture and refuses one it can't take", async () => {
    art.upload.mockResolvedValue(artwork({ mode: "uploaded", artwork_url: "/api/v1/blends/x/artwork.webp" }));
    const user = userEvent.setup({ applyAccept: false });
    wrap(<ArtworkSettings blend={blendDetail()} />);
    const section = await screen.findByTestId("blend-artwork");
    await user.click(within(section).getByRole("radio", { name: "A picture" }));
    await user.click(screen.getByTestId("blend-artwork-save"));
    expect(await within(section).findByRole("alert")).toHaveTextContent("Choose a picture.");
    await user.upload(screen.getByTestId("blend-artwork-file"), new File(["text"], "notes.txt", { type: "text/plain" }));
    expect(within(section).getByRole("alert")).toHaveTextContent("Choose a JPEG, PNG, WebP or GIF picture.");
    const picture = new File([new Uint8Array([137, 80, 78, 71])], "cover.png", { type: "image/png" });
    await user.upload(screen.getByTestId("blend-artwork-file"), picture);
    expect(within(section).queryByRole("alert")).toBeNull();
    await user.click(within(section).getByRole("button", { name: "Upload" }));
    await waitFor(() => expect(art.upload).toHaveBeenCalledWith(BLEND_ID, picture));
  });

  it("says an uploaded picture is deleted when going back to album covers", async () => {
    art.get.mockResolvedValue(artwork({ mode: "uploaded", artwork_url: "/api/v1/blends/x/artwork.webp" }));
    art.reset.mockResolvedValue(artwork());
    wrap(<ArtworkSettings blend={blendDetail()} />);
    await userEvent.click(await screen.findByRole("button", { name: "Back to album covers" }));
    const dialog = await screen.findByRole("alertdialog");
    expect(dialog).toHaveTextContent("The uploaded picture is deleted.");
    await userEvent.click(within(dialog).getByRole("button", { name: "Back to album covers" }));
    await waitFor(() => expect(art.reset).toHaveBeenCalledWith(BLEND_ID));
  });

  it("says who chooses the cover, and that it can't change while archived", async () => {
    art.get.mockResolvedValue(artwork({ can_change: false }));
    const { unmount } = wrap(<ArtworkSettings blend={blendDetail({ role: "participant", access: blendAccess(["view", "vote"]) })} />);
    expect(await screen.findByText("People who may change this Blend’s settings choose its cover.")).toBeInTheDocument();
    expect(screen.queryByRole("radiogroup")).toBeNull();
    unmount();
    art.get.mockResolvedValue(artwork({ mode: "generated" }));
    wrap(<ArtworkSettings blend={blendDetail({ status: "archived", archived_at: "2026-12-10T00:00:00Z", access: blendAccess(["view", "transfer", "delete"]) })} />);
    expect(await screen.findByText("The cover can’t change while the Blend is archived or ended.")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Draw it again" })).toBeNull();
  });
});

const job = (status: BlendJob["status"]): BlendJob => ({
  id: "70000000-0000-4000-8000-000000000001",
  blend_id: BLEND_ID,
  kind: "preview",
  label: "Making a preview",
  status,
  trigger: "manual",
  origin: "user",
  yours: true,
  step: null,
  waiting_for: null,
  progress: {},
  result: {},
  error: null,
  cancel_requested: false,
  can_cancel: false,
  next_attempt_at: null,
  created_at: "2026-12-16T10:00:00Z",
  started_at: null,
  finished_at: null,
});
const preview = (over: Partial<PreviewPlaylist> = {}): PreviewPlaylist => ({
  made_at: "2026-12-16T10:00:00Z",
  mode: "discovery",
  weighting: "equal",
  rules: {},
  tracks: 40,
  new: 2,
  left: 3,
  duration_ms: 9_000_000,
  shares: { people: [{ member_id: "b1e4d000-0000-4000-8000-0000000000b2", name: "Ben", color: 1, you: false, share: 55, weight: 50 }], hidden: 1 },
  made_warnings: [],
  items: [blendItem(1, { new: true }), blendItem(2, { new: true }), blendItem(3)],
  leaving: [blendItem(4)],
  hidden: 0,
  skipped: 0,
  warnings: [],
  ...over,
});

describe("trying other rules", () => {
  it("sends only what differs from the Blend's rules", () => {
    const blend = blendDetail();
    const draft = draftOf(blend);
    expect(changesOf(blend, draft)).toEqual({});
    expect(changesOf(blend, { ...draft, mode: "discovery", length: 30, cleanOnly: true, onePerWork: false })).toEqual({
      mode: "discovery",
      rules: { length: { unit: "tracks", value: 30 }, content: { explicit: "clean_only" }, versions: { one_per_work: false } },
    });
  });

  it("shows what would come, leave and stay beside the current playlist", async () => {
    playlist.preview.mockResolvedValue({ job: job("queued") });
    playlist.readPreview.mockResolvedValue({ job: job("completed"), playlist: preview() });
    wrap(<TryRules blend={blendDetail({ has_playlist: true })} />);
    const tracks = await screen.findByRole("spinbutton", { name: "Number of tracks" });
    await userEvent.clear(tracks);
    await userEvent.type(tracks, "40");
    await userEvent.click(screen.getByTestId("blend-try-rules-start"));
    expect(playlist.preview).toHaveBeenCalledWith(BLEND_ID, { rules: { length: { unit: "tracks", value: 40 } } });
    const result = await screen.findByTestId("blend-preview-result");
    expect(within(result).getByRole("status")).toHaveTextContent("40 tracks: 2 would come, 3 would leave and 38 would stay.");
    expect(within(result).getByTestId("blend-preview-coming")).toHaveTextContent("Song t1");
    expect(within(result).getByTestId("blend-preview-coming")).not.toHaveTextContent("Song t3");
    expect(within(result).getByTestId("blend-preview-leaving")).toHaveTextContent("Song t4");
    expect(result).toHaveTextContent("1 person doesn’t show their part.");
    expect(result.innerHTML).not.toContain("b1e4d000-0000-4000-8000-0000000000b2");
  });

  it("previews with the Blend's own rules for someone who may only ask for playlists, and says when a preview is gone", async () => {
    playlist.preview.mockResolvedValue({ job: job("queued") });
    playlist.readPreview.mockRejectedValue(new ApiError({ status: 409, code: "conflict", message: "Gone." }));
    wrap(<TryRules blend={blendDetail({ role: "curator", access: blendAccess(["view", "vote", "suggest", "curate", "generate"]) })} />);
    expect(screen.queryByRole("spinbutton")).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: "Preview a new playlist" }));
    expect(playlist.preview).toHaveBeenCalledWith(BLEND_ID, {});
    expect(await screen.findByText(/This preview is gone/)).toBeInTheDocument();
  });
});
