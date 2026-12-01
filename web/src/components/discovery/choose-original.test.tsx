import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "@/lib/api/errors";
import type { ExternalRecording } from "@/lib/api/types";
import { ChooseOriginalDialog } from "./choose-original";

const choose = vi.fn();
const lookup = vi.fn();
const search = vi.fn();

vi.mock("@/lib/api/endpoints", () => ({
  discoveryApi: {
    chooseOriginal: (trackId: string, choice: unknown) => choose(trackId, choice),
    lookupOriginal: (trackId: string, q: string) => lookup(trackId, q),
  },
  searchApi: { search: (q: string) => search(q) },
}));

const recording = (id: string, title: string, artist: string): ExternalRecording => ({
  id,
  title,
  artists: [artist],
  album: `${artist} LP`,
  duration_ms: 195_000,
  release_year: 2001,
  explicit: false,
  artwork_url: null,
  preview_url: null,
  genres: [],
  links: [{ provider: "deezer", name: "Deezer", url: `https://www.deezer.com/track/${id}` }],
  local_track_id: null,
});

const track = (id: string, title: string, artist: string) => ({ id, title, artists: [{ id: `a-${id}`, name: artist }], album: { id: "al", title: "Somewhere" }, duration_ms: 200_000 });

beforeEach(() => {
  choose.mockReset().mockResolvedValue({ status: "missing", candidates: [] });
  lookup.mockReset().mockResolvedValue({ items: [recording("801", "Midnight Sun", "Sol"), recording("802", "Midnight Sun", "Luna")] });
  search.mockReset().mockResolvedValue({ tracks: [track("version", "Midnight Sun (Sped Up)", "Speedy"), track("road", "Midnight Sun", "Sol")] });
});

function renderDialog(onChosen = vi.fn(), onClose = vi.fn()) {
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <ChooseOriginalDialog trackId="version" versionTitle="Midnight Sun (Sped Up)" title="Midnight Sun" artist={null} onChosen={onChosen} onClose={onClose} />
    </QueryClientProvider>,
  );
  return { onChosen, onClose };
}

describe("ChooseOriginalDialog", () => {
  it("chooses a track in the library (never the version itself)", async () => {
    const { onChosen, onClose } = renderDialog();
    expect(screen.getByRole("textbox", { name: "Search your library" })).toHaveValue("Midnight Sun");
    const pick = await screen.findByRole("button", { name: "This is the original: Midnight Sun by Sol" });
    expect(screen.queryByRole("button", { name: /Midnight Sun \(Sped Up\)/ })).toBeNull();
    await userEvent.click(pick);
    await waitFor(() => expect(choose).toHaveBeenCalledWith("version", { track_id: "road" }));
    expect(onChosen).toHaveBeenCalled();
    expect(onClose).toHaveBeenCalled();
  });

  it("searches the services with your own words and chooses any result", async () => {
    renderDialog();
    await userEvent.click(screen.getByRole("tab", { name: "On your services" }));
    const words = screen.getByRole("textbox", { name: "Search your services" });
    expect(words).toHaveValue("Midnight Sun");
    await userEvent.clear(words);
    await userEvent.type(words, "Luna Midnight Sun");
    await userEvent.click(screen.getByRole("button", { name: "Search" }));
    expect(lookup).toHaveBeenCalledWith("version", "Luna Midnight Sun");
    await userEvent.click(await screen.findByRole("button", { name: "This is the original: Midnight Sun by Luna" }));
    await waitFor(() => expect(choose).toHaveBeenCalledWith("version", { recording_id: "802" }));
  });

  it("uses a pasted link and shows why the server refused one", async () => {
    choose.mockRejectedValueOnce(new ApiError({ status: 422, code: "validation_error", message: "url: paste a link", details: { fields: { url: ["paste a link to a track on one of your services"] } } }));
    const { onClose } = renderDialog();
    await userEvent.click(screen.getByRole("tab", { name: "On your services" }));
    await userEvent.type(screen.getByLabelText("Or paste a link to the track"), "https://example.com/song");
    await userEvent.click(screen.getByRole("button", { name: "Use this link" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("paste a link to a track on one of your services");
    expect(onClose).not.toHaveBeenCalled();
    expect(choose).toHaveBeenCalledWith("version", { url: "https://example.com/song" });
  });
});
