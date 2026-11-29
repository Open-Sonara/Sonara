import { render, screen, waitFor, within } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import type { ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "@/lib/api/errors";
import { ModuleBlocks, ModuleSource } from "./blocks";

const byIds = vi.fn();
const ui = vi.fn();
const action = vi.fn();
const albumsByIds = vi.fn();
const artistsByIds = vi.fn();

vi.mock("@/lib/api/endpoints", () => ({
  tracksApi: { byIds: (...a: unknown[]) => byIds(...a) },
  albumsApi: { byIds: (...a: unknown[]) => albumsByIds(...a) },
  artistsApi: { byIds: (...a: unknown[]) => artistsByIds(...a) },
  modulesApi: { ui: (...a: unknown[]) => ui(...a), action: (...a: unknown[]) => action(...a) },
}));
vi.mock("@/components/library/cards", () => ({
  AlbumCard: ({ album }: { album: { id: string; title: string } }) => <article data-testid="album-card">{album.title}</article>,
  ArtistCard: ({ artist }: { artist: { id: string; name: string } }) => <article data-testid="artist-card">{artist.name}</article>,
}));
vi.mock("next/link", () => ({ default: ({ href, children, ...rest }: { href: string; children: ReactNode }) => <a href={href} data-internal="true" {...rest}>{children}</a> }));
vi.mock("@/components/library/track-list", () => ({
  TrackList: ({ tracks, label }: { tracks: { id: string; title: string }[]; label: string }) => (
    <ul aria-label={label}>
      {tracks.map((t) => (
        <li key={t.id}>{t.title}</li>
      ))}
    </ul>
  ),
}));
vi.mock("@/lib/library/play", () => ({ playTracks: vi.fn() }));
const requestModuleAction = vi.fn();
vi.mock("./action-store", () => ({ requestModuleAction: (...a: unknown[]) => requestModuleAction(...a) }));
vi.mock("./use-extensions", () => ({
  useModuleItems: (group: string) =>
    group === "page_actions"
      ? [
          { module: { id: "community.x", name: "X", version: "1.0.0", health: "healthy" }, item: { id: "rescan", title: "Rescan", action: "rescan", confirm: "Rescan now?" } },
          { module: { id: "community.x", name: "X", version: "1.0.0", health: "healthy" }, item: { id: "note", title: "Note", action: "note" } },
        ]
      : [],
}));

function wrap(node: ReactNode) {
  return render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>{node}</QueryClientProvider>);
}

beforeEach(() => {
  byIds.mockReset();
  ui.mockReset();
  action.mockReset();
  albumsByIds.mockReset();
  artistsByIds.mockReset();
});

describe("the module block renderer", () => {
  it("draws every block type as text, never HTML, and skips unknown ones", () => {
    wrap(
      <ModuleBlocks
        moduleId="community.x"
        moduleName="X"
        blocks={[
          { type: "heading", text: "Today" },
          { type: "text", text: "<b>not bold</b>" },
          { type: "stats", items: [{ label: "Files", value: "42", hint: "since noon" }] },
          { type: "list", items: [{ title: "Last scan", subtitle: "a minute ago", href: "/manage", badge: "ok" }] },
          { type: "table", columns: ["Folder", "Files"], rows: [["/nas", "42"]] },
          { type: "badge", text: "Healthy", tone: "good" },
          { type: "link", text: "Docs", href: "https://example.org/docs" },
          { type: "button", text: "Rescan", action: "rescan" },
          { type: "divider" },
          { type: "script", code: "alert(1)" },
        ]}
      />,
    );
    expect(screen.getByRole("heading", { name: "Today" })).toBeInTheDocument();
    expect(screen.getByText("<b>not bold</b>")).toBeInTheDocument();
    expect(document.querySelector("b")).toBeNull();
    expect(screen.getByText("42", { selector: "dd" })).toBeInTheDocument();
    expect(screen.getByText("since noon")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Last scan" })).toHaveAttribute("data-internal", "true");
    expect(screen.getByRole("columnheader", { name: "Folder" })).toBeInTheDocument();
    expect(screen.getByRole("cell", { name: "/nas" })).toBeInTheDocument();
    expect(screen.getByText("Healthy")).toBeInTheDocument();
    const docs = screen.getByRole("link", { name: /Docs/ });
    expect(docs).toHaveAttribute("target", "_blank");
    expect(docs).toHaveAttribute("rel", "noopener noreferrer");
    expect(screen.getByRole("button", { name: "Rescan" })).toBeEnabled();
    expect(document.querySelector("hr")).not.toBeNull();
    expect(screen.queryByText("alert(1)")).toBeNull();
  });

  it("shows links that are neither https nor a Sonara path as plain text", () => {
    wrap(<ModuleBlocks moduleId="m" moduleName="M" blocks={[{ type: "list", items: [{ title: "Sneaky", href: "javascript:alert(1)" }] }]} />);
    expect(screen.getByText("Sneaky")).toBeInTheDocument();
    expect(screen.queryByRole("link", { name: "Sneaky" })).toBeNull();
  });

  it("fetches the tracks of a tracks block by id and lists them", async () => {
    byIds.mockResolvedValue({ items: [{ id: "t2", title: "Low Tide" }, { id: "t1", title: "Afterglow" }], next_cursor: null });
    wrap(<ModuleBlocks moduleId="m" moduleName="Scanner" blocks={[{ type: "tracks", track_ids: ["t2", "t1"] }]} />);
    const list = await screen.findByRole("list", { name: "Tracks from Scanner" });
    expect(within(list).getAllByRole("listitem").map((li) => li.textContent)).toEqual(["Low Tide", "Afterglow"]);
    expect(byIds).toHaveBeenCalledWith(["t2", "t1"]);
  });
});

describe("buttons", () => {
  it("run a declared page action with its confirmation, and show undeclared ones disabled with a hint", async () => {
    const user = (await import("@testing-library/user-event")).default.setup();
    wrap(<ModuleBlocks moduleId="community.x" moduleName="X" blocks={[{ type: "button", text: "Rescan", action: "rescan" }, { type: "button", text: "Mystery", action: "nope" }]} />);
    await user.click(screen.getByRole("button", { name: "Rescan" }));
    expect(requestModuleAction).toHaveBeenCalledWith(expect.objectContaining({ moduleId: "community.x", action: "rescan", confirm: "Rescan now?" }));
    expect(screen.getByRole("button", { name: "Mystery" })).toBeDisabled();
    expect(screen.getByText("X doesn’t declare this action.")).toBeInTheDocument();
  });
});

describe("Phase 26 blocks", () => {
  it("chips link to Sonara paths or https, and stay text otherwise", () => {
    wrap(<ModuleBlocks moduleId="m" moduleName="M" blocks={[{ type: "chips", items: [{ text: "FLAC" }, { text: "Jazz", href: "/genres/jazz" }, { text: "Label", href: "https://example.org/label" }, { text: "Odd", href: "ftp://x" }] }]} />);
    const chips = screen.getByTestId("module-chips");
    expect(within(chips).getAllByRole("listitem")).toHaveLength(4);
    expect(within(chips).getByRole("link", { name: "Jazz" })).toHaveAttribute("href", "/genres/jazz");
    expect(within(chips).getByRole("link", { name: /Label/ })).toHaveAttribute("target", "_blank");
    expect(within(chips).queryByRole("link", { name: "FLAC" })).toBeNull();
    expect(within(chips).queryByRole("link", { name: "Odd" })).toBeNull();
  });

  it("properties are a description list, with links where given", () => {
    wrap(<ModuleBlocks moduleId="m" moduleName="M" blocks={[{ type: "properties", items: [{ label: "Pressing", value: "1959, Columbia" }, { label: "Discogs", value: "Release 123", href: "https://www.discogs.com/release/123" }] }]} />);
    const list = screen.getByTestId("module-properties");
    expect(list.tagName).toBe("DL");
    expect(within(list).getByText("Pressing").tagName).toBe("DT");
    expect(within(list).getByText("1959, Columbia").tagName).toBe("DD");
    expect(within(list).getByRole("link", { name: /Release 123/ })).toHaveAttribute("href", "https://www.discogs.com/release/123");
  });

  it("progress is an accessible progress bar with its label, percentage and hint", () => {
    wrap(<ModuleBlocks moduleId="m" moduleName="M" blocks={[{ type: "progress", label: "Scanned", value: 42, max: 100, hint: "42 of 100 folders" }, { type: "progress", label: "Over", value: 9, max: 4 }]} />);
    const bars = screen.getAllByRole("progressbar");
    expect(bars[0]).toHaveAccessibleName("Scanned");
    expect(bars[0]).toHaveAttribute("aria-valuenow", "42");
    expect(bars[0]).toHaveAttribute("aria-valuetext", "42%: 42 of 100 folders");
    expect(screen.getByText("42 of 100 folders")).toBeInTheDocument();
    // Values over the maximum are capped.
    expect(bars[1]).toHaveAttribute("aria-valuenow", "100");
    expect(bars[1]).toHaveAttribute("aria-valuetext", "100%: 9 of 4");
  });

  it("callouts are notes in their tone, named by their title or the tone", () => {
    wrap(
      <ModuleBlocks
        moduleId="m"
        moduleName="M"
        blocks={[
          { type: "callout", tone: "warning", title: "Heads up", text: "Two folders couldn’t be read." },
          { type: "callout", text: "Plain note." },
        ]}
      />,
    );
    const notes = screen.getAllByRole("note");
    expect(notes[0]).toHaveAccessibleName("Heads up");
    expect(notes[0]).toHaveAttribute("data-tone", "warning");
    expect(notes[0]).toHaveTextContent("Two folders couldn’t be read.");
    expect(notes[1]).toHaveAccessibleName("Note");
    expect(notes[1]).toHaveAttribute("data-tone", "neutral");
  });

  it("albums and artists load in one request each and show Sonara's cards, skipping ones that are gone", async () => {
    // The batch lookups leave unknown ids out.
    albumsByIds.mockImplementation((ids: string[]) => Promise.resolve({ items: ids.filter((id) => id !== "gone").map((id) => ({ id, title: `Album ${id}` })), next_cursor: null }));
    artistsByIds.mockImplementation((ids: string[]) => Promise.resolve({ items: ids.map((id) => ({ id, name: `Artist ${id}` })), next_cursor: null }));
    wrap(<ModuleBlocks moduleId="m" moduleName="M" blocks={[{ type: "albums", album_ids: ["a1", "gone", "a2"] }, { type: "artists", artist_ids: ["r1"] }]} />);
    await waitFor(() => expect(screen.getAllByTestId("album-card")).toHaveLength(2));
    expect(screen.getAllByTestId("album-card").map((c) => c.textContent)).toEqual(["Album a1", "Album a2"]);
    expect(await screen.findByTestId("artist-card")).toHaveTextContent("Artist r1");
    expect(albumsByIds).toHaveBeenCalledTimes(1);
    expect(albumsByIds).toHaveBeenCalledWith(["a1", "gone", "a2"]);
    expect(artistsByIds).toHaveBeenCalledWith(["r1"]);
  });

  it("input runs the declared page action with what was typed and shows the answer", async () => {
    const user = (await import("@testing-library/user-event")).default.setup();
    action.mockResolvedValue({ message: "Saved your note.", blocks: [{ type: "text", text: "Notes: 3" }] });
    wrap(<ModuleBlocks moduleId="community.x" moduleName="X" blocks={[{ type: "input", action: "note", placeholder: "Add a note", button: "Save", value: "draft" }]} />);
    const field = screen.getByRole("textbox", { name: "Add a note" });
    expect(field).toHaveValue("draft");
    await user.clear(field);
    expect(screen.getByRole("button", { name: "Save" })).toBeDisabled();
    await user.type(field, "Great take");
    await user.click(screen.getByRole("button", { name: "Save" }));
    expect(action).toHaveBeenCalledWith("community.x", "note", { value: "Great take" });
    expect(await screen.findByRole("status")).toHaveTextContent("Saved your note.");
    expect(screen.getByTestId("module-input-result")).toHaveTextContent("Notes: 3");
  });

  it("input asks first when the action wants confirmation, and is disabled for undeclared actions", async () => {
    const user = (await import("@testing-library/user-event")).default.setup();
    action.mockResolvedValue({ message: "Rescanning.", blocks: [] });
    wrap(
      <ModuleBlocks
        moduleId="community.x"
        moduleName="X"
        blocks={[
          { type: "input", action: "rescan", placeholder: "Folder", button: "Rescan folder" },
          { type: "input", action: "nope", placeholder: "Nothing", button: "Send" },
        ]}
      />,
    );
    expect(screen.getByRole("button", { name: "Send" })).toBeDisabled();
    expect(screen.getByText("X doesn’t declare this action.")).toBeInTheDocument();
    await user.type(screen.getByRole("textbox", { name: "Folder" }), "/nas");
    await user.click(screen.getByRole("button", { name: "Rescan folder" }));
    expect(action).not.toHaveBeenCalled();
    expect(screen.getByText("Rescan now?")).toBeInTheDocument();
    await user.click(within(screen.getByRole("alertdialog")).getByRole("button", { name: "Rescan folder" }));
    await waitFor(() => expect(action).toHaveBeenCalledWith("community.x", "rescan", { value: "/nas" }));
  });

  it("input shows why an action failed", async () => {
    const user = (await import("@testing-library/user-event")).default.setup();
    action.mockRejectedValue(new ApiError({ status: 502, code: "module_unavailable", message: "Down." }));
    wrap(<ModuleBlocks moduleId="community.x" moduleName="X" blocks={[{ type: "input", action: "note", button: "Save" }]} />);
    await user.type(screen.getByRole("textbox", { name: "Save" }), "hi");
    await user.click(screen.getByRole("button", { name: "Save" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("X is unavailable.");
  });

  it("columns hold two or three lists of blocks; nested columns and other shapes are skipped", () => {
    wrap(
      <ModuleBlocks
        moduleId="m"
        moduleName="M"
        blocks={[
          { type: "columns", columns: [[{ type: "heading", text: "Left" }], [{ type: "text", text: "Right" }, { type: "columns", columns: [[], []] }, { type: "script" }]] },
          { type: "columns", columns: [[{ type: "text", text: "Lonely" }]] },
          { type: "columns", columns: "nope" },
        ]}
      />,
    );
    const columns = screen.getAllByTestId("module-columns");
    expect(columns).toHaveLength(1);
    const cells = within(columns[0]).getAllByTestId("module-column");
    expect(cells).toHaveLength(2);
    expect(within(cells[0]).getByRole("heading", { name: "Left" })).toBeInTheDocument();
    expect(cells[1]).toHaveTextContent("Right");
    expect(within(cells[1]).queryByTestId("module-columns")).toBeNull();
    expect(screen.queryByText("Lonely")).toBeNull();
  });

  it("tracks inside columns are fetched too", async () => {
    byIds.mockResolvedValue({ items: [{ id: "t9", title: "Inside" }], next_cursor: null });
    wrap(<ModuleBlocks moduleId="m" moduleName="Scanner" blocks={[{ type: "columns", columns: [[{ type: "tracks", track_ids: ["t9"] }], [{ type: "text", text: "Side" }]] }]} />);
    expect(await screen.findByRole("list", { name: "Tracks from Scanner" })).toHaveTextContent("Inside");
    expect(byIds).toHaveBeenCalledWith(["t9"]);
  });

  it("`only` draws just the given block types (the player bar's slot)", () => {
    wrap(
      <ModuleBlocks
        moduleId="community.x"
        moduleName="X"
        only={["badge", "link", "button"]}
        blocks={[
          { type: "heading", text: "Too big" },
          { type: "badge", text: "Live", tone: "good" },
          { type: "link", text: "Lyrics", href: "/lyrics" },
          { type: "button", text: "Rescan", action: "rescan" },
          { type: "columns", columns: [[{ type: "badge", text: "Inner" }], []] },
        ]}
      />,
    );
    expect(screen.queryByRole("heading", { name: "Too big" })).toBeNull();
    expect(screen.queryByText("Inner")).toBeNull();
    expect(screen.getByText("Live")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Lyrics" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Rescan" })).toBeInTheDocument();
  });
});

describe("module content", () => {
  it("says the module is unavailable instead of breaking", async () => {
    ui.mockRejectedValue(new ApiError({ status: 502, code: "module_unavailable", message: "It failed." }));
    wrap(<ModuleSource moduleId="m" moduleName="Scanner" source="/cards/status" />);
    await waitFor(() => expect(screen.getByTestId("module-unavailable")).toHaveTextContent("Scanner is unavailable."));
  });

  it("draws the page it gets", async () => {
    ui.mockResolvedValue({ title: "Status", blocks: [{ type: "heading", text: "All good" }], refresh_s: null });
    wrap(<ModuleSource moduleId="m" moduleName="Scanner" source="/cards/status" />);
    expect(await screen.findByRole("heading", { name: "All good" })).toBeInTheDocument();
    expect(ui).toHaveBeenCalledWith("m", "/cards/status", expect.anything());
  });
});
