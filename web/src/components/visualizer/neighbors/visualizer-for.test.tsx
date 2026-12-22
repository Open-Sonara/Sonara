import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "@/lib/api/errors";
import { queryKeys } from "@/lib/api/query-keys";
import type { BlendShared, VizNeighbor } from "@/lib/viz-app/neighbors";
import { VisualizerForButton } from "./visualizer-for";

let features: { visualizer?: boolean } | null = { visualizer: true };
const { neighbors, center, toasts } = vi.hoisted(() => ({
  neighbors: { get: vi.fn(), put: vi.fn(), clear: vi.fn(), share: vi.fn(), unshare: vi.fn(), sharedOff: vi.fn() },
  center: { allPresets: vi.fn(), collections: vi.fn() },
  toasts: { success: vi.fn(), error: vi.fn() },
}));

vi.mock("sonner", () => ({ toast: toasts }));
vi.mock("@/lib/auth/auth-provider", () => ({ useCurrentUser: () => ({ id: "me", permissions: ["library.stream", "visualizer.use"] }) }));
vi.mock("@/lib/viz-app/neighbors", async (original) => {
  const actual = await original<typeof import("@/lib/viz-app/neighbors")>();
  return { ...actual, neighborsApi: neighbors };
});
vi.mock("@/lib/viz-app/center/api", async (original) => {
  const actual = await original<typeof import("@/lib/viz-app/center/api")>();
  return { ...actual, centerApi: { ...actual.centerApi, ...center } };
});

const ID = "01a2b3c4-0000-4000-8000-000000000001";
function neighbor(over: Partial<VizNeighbor> = {}): VizNeighbor {
  return { kind: "chapter", id: ID, name: "Berlin years", rules_available: true, rule: null, other_rules: 0, colors: { basis: "artwork", primary: "#1f7a6d", vivid: "#59c9a5", palette: ["#59c9a5", "#1f7a6d", "#071324"] }, ...over };
}

function wrap(node: ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
  client.setQueryData(queryKeys.me, { user: { id: "me" }, features });
  return render(<QueryClientProvider client={client}>{node}</QueryClientProvider>);
}

beforeAll(() => {
  // Radix Select uses pointer capture and scrolling, which jsdom lacks.
  Element.prototype.hasPointerCapture ??= () => false;
  Element.prototype.releasePointerCapture ??= () => undefined;
  Element.prototype.scrollIntoView ??= () => undefined;
});

beforeEach(() => {
  features = { visualizer: true };
  for (const fn of [...Object.values(neighbors), ...Object.values(center), ...Object.values(toasts)]) fn.mockReset();
  center.allPresets.mockResolvedValue({ items: [] });
  center.collections.mockResolvedValue({ items: [], next_cursor: null });
});

describe("Visualizer for this …", () => {
  it("isn't offered, and nothing is asked, while the Visualizer is off for the person", () => {
    features = { visualizer: false };
    wrap(<VisualizerForButton kind="chapter" id={ID} name="Berlin years" />);
    expect(screen.queryByTestId("viz-for")).toBeNull();
    expect(neighbors.get).not.toHaveBeenCalled();
  });

  it("isn't offered when the server keeps no rules", async () => {
    neighbors.get.mockResolvedValue(neighbor({ rules_available: false }));
    wrap(<VisualizerForButton kind="chapter" id={ID} name="Berlin years" />);
    await waitFor(() => expect(neighbors.get).toHaveBeenCalledWith("chapter", ID));
    expect(screen.queryByTestId("viz-for")).toBeNull();
  });

  it("offers the chapter's own colors and saves them as its rule", async () => {
    neighbors.get.mockResolvedValue(neighbor());
    neighbors.put.mockResolvedValue(neighbor({ rule: { id: "r1", name: "Berlin years", enabled: true, action: { palette: "custom", colors: ["#59c9a5", "#1f7a6d", "#071324"] }, then: "its colors", preset: null, preset_preview_url: null, collection: null, problem: null } }));
    wrap(<VisualizerForButton kind="chapter" id={ID} name="Berlin years" />);
    await userEvent.click(await screen.findByTestId("viz-for"));
    expect(screen.getByRole("heading", { name: "Visualizer for Berlin years" })).toBeInTheDocument();
    expect(screen.getByRole("list", { name: "The colors of its picture" })).toHaveTextContent("#59c9a5");
    await userEvent.click(screen.getByTestId("viz-for-save"));
    expect(await screen.findByRole("alert")).toHaveTextContent(/Say what it changes/); // nothing chosen yet
    expect(neighbors.put).not.toHaveBeenCalled();
    await userEvent.click(screen.getByRole("button", { name: "Use these colors" }));
    expect(screen.getByRole("button", { name: "It uses these colors" })).toBeDisabled();
    await userEvent.click(screen.getByTestId("viz-for-save"));
    await waitFor(() => expect(neighbors.put).toHaveBeenCalledWith("chapter", ID, { palette: "custom", colors: ["#59c9a5", "#1f7a6d", "#071324"] }, true));
    await waitFor(() => expect(screen.queryByTestId("viz-for-dialog")).toBeNull());
  });

  it("says what's wrong with a rule that's passed over, and takes it away", async () => {
    neighbors.get.mockResolvedValue(neighbor({ kind: "playlist", other_rules: 2, rule: { id: "r1", name: "Late nights", enabled: true, action: { preset: "preset:gone" }, then: "a preset that's gone", preset: null, preset_preview_url: null, collection: null, problem: "missing" } }));
    neighbors.clear.mockResolvedValue(undefined);
    wrap(<VisualizerForButton kind="playlist" id={ID} name="Late nights" />);
    await userEvent.click(await screen.findByTestId("viz-for"));
    expect(screen.getByRole("status")).toHaveTextContent(/isn’t there any more/);
    expect(screen.getByText(/2 more of your rules name this playlist/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Take it away" }));
    await waitFor(() => expect(neighbors.clear).toHaveBeenCalledWith("playlist", ID));
  });

  it("says Time Machine is off for an era or chapter", async () => {
    neighbors.get.mockResolvedValue(neighbor());
    neighbors.put.mockRejectedValue(new ApiError({ status: 409, code: "timemachine_disabled", message: "Time Machine is off." }));
    wrap(<VisualizerForButton kind="chapter" id={ID} name="Berlin years" />);
    await userEvent.click(await screen.findByTestId("viz-for"));
    await userEvent.click(screen.getByRole("button", { name: "Use these colors" }));
    await userEvent.click(screen.getByTestId("viz-for-save"));
    await waitFor(() => expect(toasts.error).toHaveBeenCalledWith(expect.stringMatching(/Time Machine is off/)));
  });
});

describe("The look a Blend shares", () => {
  const nothing: BlendShared = { action: null, then: null, preset: null, preset_preview_url: null, collection: null, problem: null, set_by: null, updated_at: null, off: false, can_change: false };
  const sharing: BlendShared = { ...nothing, action: { preset: "builtin:spectrum" }, then: "Spectrum", preset: "Spectrum", set_by: { name: "Ana", you: false }, updated_at: "2026-12-21T10:00:00Z" };
  const blend = (shared: BlendShared) => neighbor({ kind: "blend", name: "Kitchen", colors: null, shared });

  it("shows a member what it is and who chose it, and turns it off for them alone", async () => {
    neighbors.get.mockResolvedValue(blend(sharing));
    neighbors.sharedOff.mockResolvedValue(blend({ ...sharing, off: true }));
    wrap(<VisualizerForButton kind="blend" id={ID} name="Kitchen" />);
    await userEvent.click(await screen.findByTestId("viz-for"));
    const section = screen.getByRole("region", { name: "Shared with everybody in Kitchen" });
    expect(section).toHaveTextContent("Spectrum");
    expect(section).toHaveTextContent("Chosen by Ana");
    expect(screen.queryByTestId("viz-blend-share")).toBeNull(); // only who may change the Blend's settings
    expect(screen.getByRole("form", { name: "Just for you" })).toBeInTheDocument();
    await userEvent.click(screen.getByRole("switch", { name: "Show the Blend’s look to me" }));
    await waitFor(() => expect(neighbors.sharedOff).toHaveBeenCalledWith(ID, true));
    await waitFor(() => expect(screen.getByRole("switch", { name: "Show the Blend’s look to me" })).not.toBeChecked());
  });

  it("lets who may change the Blend's settings share colors, without strength or the music video", async () => {
    neighbors.get.mockResolvedValue(blend({ ...nothing, can_change: true }));
    neighbors.share.mockResolvedValue(blend({ ...nothing, can_change: true, action: { palette: "artwork" }, then: "colors of the cover", set_by: { name: "You", you: true } }));
    center.collections.mockResolvedValue({ items: [{ id: "c1", name: "Mine only", visibility: "private" }, { id: "c2", name: "Ours", visibility: "server" }], next_cursor: null });
    wrap(<VisualizerForButton kind="blend" id={ID} name="Kitchen" />);
    await userEvent.click(await screen.findByTestId("viz-for"));
    await userEvent.click(screen.getByTestId("viz-blend-share"));
    const form = screen.getByRole("form", { name: "What the Blend shares" });
    expect(form).not.toHaveTextContent("Music video");
    expect(form).not.toHaveTextContent("Change the strength");
    await userEvent.click(screen.getByTestId("viz-blend-share-save"));
    expect(await screen.findByText("Choose a preset, a collection or colors.")).toBeInTheDocument();
    expect(neighbors.share).not.toHaveBeenCalled();
    const [colors] = screen.getAllByRole("combobox").filter((c) => form.contains(c));
    await userEvent.click(colors);
    await userEvent.click(screen.getByRole("option", { name: "Colors of the cover" }));
    await userEvent.click(screen.getByTestId("viz-blend-share-save"));
    await waitFor(() => expect(neighbors.share).toHaveBeenCalledWith(ID, { palette: "artwork" }));
    expect(await screen.findByText("Chosen by you")).toBeInTheDocument();
  });

  it("says when an archived or ended Blend's look isn't used", async () => {
    neighbors.get.mockResolvedValue(blend({ ...sharing, problem: "ended" }));
    wrap(<VisualizerForButton kind="blend" id={ID} name="Kitchen" />);
    await userEvent.click(await screen.findByTestId("viz-for"));
    const section = screen.getByRole("region", { name: "Shared with everybody in Kitchen" });
    expect(section).toHaveTextContent("This Blend is archived or has ended, so its look isn’t used now");
  });

  it("says why a preset can't be shared, in the server's words", async () => {
    neighbors.get.mockResolvedValue(blend({ ...sharing, can_change: true, set_by: { name: "You", you: true } }));
    neighbors.share.mockRejectedValue(new ApiError({ status: 422, code: "validation_error", message: "Check the fields.", details: { fields: { "action.preset": ["is only yours: share it with the server first, so everybody in the Blend can see it"] } } }));
    wrap(<VisualizerForButton kind="blend" id={ID} name="Kitchen" />);
    await userEvent.click(await screen.findByTestId("viz-for"));
    await userEvent.click(screen.getByTestId("viz-blend-share"));
    await userEvent.click(screen.getByTestId("viz-blend-share-save"));
    await waitFor(() => expect(toasts.error).toHaveBeenCalledWith("The preset is only yours: share it with the server first, so everybody in the Blend can see it."));
  });
});
