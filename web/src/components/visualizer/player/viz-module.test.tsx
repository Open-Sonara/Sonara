import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, screen, within } from "@testing-library/react";
import type { ReactNode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { ModuleExtensions } from "@/lib/api/types";
import { resetVizStatus, useVizPlayer, type VizModuleShown } from "@/lib/viz-app/player";
import { VizChip } from "./viz-chip";
import { VizInfo } from "./viz-info";
import { VizSurface } from "./viz-surface";

const state = vi.hoisted(() => ({ items: [] as unknown[], placed: [] as string[] }));
vi.mock("@/components/modules/use-extensions", () => ({ useModuleExtensions: () => ({ data: { items: state.items }, isError: false }) }));
vi.mock("@/lib/auth/auth-provider", () => ({ useAuth: () => ({ user: { id: "u1", permissions: [] }, preferences: { preferences: {} } }) }));
// The frame's own workings (the sandbox, the analysis it's fed, the waveform only when allowed) are component-frame.test's.
vi.mock("@/components/modules/component-frame", () => ({
  ComponentFrame: ({ entry, title }: { entry: { module: { id: string }; component: { id: string } }; title?: string }) => (
    <iframe data-testid="component-frame" data-component={`${entry.module.id}:${entry.component.id}`} title={title} />
  ),
}));
// The stage: only where it was given a place.
vi.mock("@/lib/viz-app/session", () => ({
  vizSession: () => ({
    place: (_element: HTMLElement, place: string) => {
      state.placed.push(place);
      return () => undefined;
    },
    setInsets: () => undefined,
    stats: () => null,
  }),
}));
vi.mock("next/navigation", () => ({ useRouter: () => ({ push: vi.fn() }), usePathname: () => "/" }));

const waves: VizModuleShown = { ref: "module:io.example.waves:field", moduleId: "io.example.waves", componentId: "field", title: null, moduleName: null };
const extension = {
  module: { id: "io.example.waves", name: "Waves", version: "1.0.0", health: "healthy" },
  components: [{ id: "field", title: "Wave field", target: "visualizer", url: "/api/v1/modules/io.example.waves/components/field", height: 200, capabilities: ["audio.analysis"] }],
} as unknown as ModuleExtensions;

function wrap(node: ReactNode) {
  return render(<QueryClientProvider client={new QueryClient()}>{node}</QueryClientProvider>);
}

beforeEach(() => {
  state.items = [extension];
  state.placed = [];
  resetVizStatus();
  useVizPlayer.setState({
    shown: { ref: "builtin:halo", name: "Halo", author: "Sonara", category: "spectrum", flashing: "none", motion: "low", cause: "rule" },
    basis: { kind: "live", why: null, reason: null, playing: true, silent: false, delayMs: 0, delayClamped: false, beats: "estimated", device: null },
    stage: { state: "running", backend: "webgl2", reason: null },
  });
});
afterEach(() => resetVizStatus());

describe("a module's visualizer in the player", () => {
  it("shows the module's frame over the resting stage where the picture is drawn, and the stage again without it", async () => {
    act(() => useVizPlayer.setState({ module: waves, top: "view", why: "You chose it." }));
    wrap(
      <>
        <VizSurface place="view" />
        <VizSurface place="test" />
      </>,
    );
    const view = screen.getByTestId("viz-surface-view");
    const frame = within(view).getByTestId("viz-module-frame");
    expect(frame).toHaveAttribute("data-module", "module:io.example.waves:field");
    // Named as this page has it: the component's title and its module's name.
    expect(within(frame).getByTestId("component-frame")).toHaveAttribute("title", "Wave field, a visualizer of Waves");
    expect(within(view).getByRole("img")).toHaveAccessibleName("Wave field, a visualizer of Waves");
    // Only where the picture is on top; never in the settings' test.
    expect(within(screen.getByTestId("viz-surface-test")).queryByTestId("viz-module-frame")).toBeNull();
    // The stage keeps its place under it.
    await vi.waitFor(() => expect(state.placed).toContain("view"));
    act(() => useVizPlayer.setState({ top: "immersive" }));
    expect(within(view).queryByTestId("viz-module-frame")).toBeNull();
    act(() => useVizPlayer.setState({ top: "view", module: null }));
    expect(screen.queryByTestId("viz-module-frame")).toBeNull();
    expect(within(view).getByRole("img")).toHaveAccessibleName("Visualizer preset Halo");
  });

  it("says in “About this picture” which module draws, what it hears, and that it stays until the person chooses otherwise", () => {
    act(() => useVizPlayer.setState({ module: waves, top: "view", why: "You chose it." }));
    wrap(<VizInfo />);
    const about = screen.getByRole("region", { name: "Module visualizer" });
    expect(about).toHaveTextContent("Wave field");
    expect(about).toHaveTextContent("By the module Waves");
    expect(about).toHaveTextContent("Hears the music: its loudness, spectrum and beats.");
    expect(about).toHaveTextContent("You chose it. It stays until you choose a preset or a timeline.");
    // The resting stage's preset and its basis aren't the picture's now.
    expect(screen.queryByRole("region", { name: "Preset" })).toBeNull();
    expect(screen.queryByRole("region", { name: "What it rests on" })).toBeNull();
    expect(screen.queryByText("Halo")).toBeNull();
  });

  it("doesn't claim to react for one that doesn't hear the music", () => {
    state.items = [{ ...extension, components: [{ ...extension.components![0], capabilities: [] }] }];
    act(() => useVizPlayer.setState({ module: waves, top: "view" }));
    const view = wrap(<VizChip />);
    expect(screen.getByTestId("viz-chip")).toHaveAccessibleName("Module visualizer. What the picture rests on");
    view.unmount();
    // One that hears the analysis gets the page's, with its basis.
    state.items = [extension];
    wrap(<VizChip />);
    expect(screen.getByTestId("viz-chip")).toHaveAccessibleName("Live. What the picture rests on");
  });
});
