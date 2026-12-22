import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { ModuleExtensions } from "@/lib/api/types";
import { expectAccessible } from "@/lib/insights/w4/testing";
import { provideStarter } from "@/lib/viz-app/center/start";
import { type VizModuleStage, vizModulesApi } from "@/lib/viz-app/modules";
import { ModuleShelf } from "./module-shelf";

const state = vi.hoisted(() => ({ items: [] as unknown[], prefs: {} as Record<string, unknown>, visualizers: [] as unknown[] }));
vi.mock("@/components/modules/use-extensions", () => ({ useModuleExtensions: () => ({ data: { items: state.items }, isError: false }) }));
vi.mock("@/lib/auth/auth-provider", () => ({ useAuth: () => ({ user: { id: "u1" }, preferences: { preferences: state.prefs } }) }));
vi.mock("@/lib/viz-app/modules", async (original) => {
  const real = await original<typeof import("@/lib/viz-app/modules")>();
  return { ...real, vizModulesApi: { ...real.vizModulesApi, list: vi.fn(async () => ({ importers: [], visualizers: state.visualizers })) } };
});

const stage = (component: string, title: string, hears: VizModuleStage["hears"], module = "io.example.waves", name = "Waves"): VizModuleStage => ({
  ref: `${module}:${component}`,
  module_id: module,
  module_name: name,
  component_id: component,
  title,
  description: null,
  hears,
  url: `/api/v1/modules/${module}/components/${component}`,
  capabilities: hears ? [`audio.${hears}`] : [],
});
const extension = (id: string, name: string, health: string, components: VizModuleStage[]) =>
  ({
    module: { id, name, version: "1.0.0", health },
    components: components.map((c) => ({ id: c.component_id, title: c.title, target: "visualizer", url: c.url, height: 200, capabilities: c.capabilities })),
  }) as unknown as ModuleExtensions;

function show() {
  return render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <ModuleShelf />
    </QueryClientProvider>,
  );
}

const field = stage("field", "Wave field", "analysis");
const bars = stage("bars", "Bars", "spectrum", "io.example.bars", "Bar maker");
let stop: (() => void) | null = null;

beforeEach(() => {
  state.visualizers = [field, bars];
  state.items = [extension("io.example.waves", "Waves", "healthy", [field]), extension("io.example.bars", "Bar maker", "unhealthy", [bars])];
  state.prefs = {};
  vi.mocked(vizModulesApi.list).mockClear();
});
afterEach(() => {
  stop?.();
  stop = null;
});

describe("Module visualizers in the gallery", () => {
  it("lists those this page can show, with their module and what they hear, and says when a module is unhealthy", async () => {
    // One the server lists whose files aren't here (or whose module is off) isn't offered.
    state.visualizers = [field, bars, stage("gone", "Gone", null, "io.example.gone", "Gone")];
    const view = show();
    const row = await screen.findByRole("region", { name: "Module visualizers" });
    // nothing of Sonara's safety reaches into a module's frame, and the row says so
    expect(row).toHaveTextContent("Sonara’s limits on flashing and motion don’t reach into them");
    const cards = screen.getAllByTestId("viz-module-visualizer");
    expect(cards.map((c) => c.dataset.ref)).toEqual(["io.example.waves:field", "io.example.bars:bars"]);
    expect(cards[0]).toHaveTextContent("Wave field");
    expect(cards[0]).toHaveTextContent("By the module Waves");
    expect(cards[0]).toHaveTextContent("Hears the music: its loudness, spectrum and beats.");
    expect(cards[1]).toHaveTextContent("Hears the music’s spectrum: 64 bands.");
    expect(cards[0].querySelector("[data-testid=viz-module-health]")).toBeNull();
    expect(cards[1].querySelector("[data-testid=viz-module-health]")).toHaveTextContent("Unhealthy");
    expect(cards[1]).toHaveTextContent("Its module didn’t answer the last check");
    // No preview: a module's frame draws only in the player.
    expect(row.querySelector("iframe")).toBeNull();
    await expectAccessible(view.container);
  });

  it("starts one in the player's picture through the player's starter, and offers nothing to press without one", async () => {
    show();
    await screen.findByRole("region", { name: "Module visualizers" });
    expect(screen.queryByRole("button", { name: "Start Wave field" })).toBeNull();
    const started = vi.fn();
    stop = provideStarter(vi.fn(), vi.fn(), started);
    fireEvent.click(await screen.findByRole("button", { name: "Start Wave field" }));
    await waitFor(() => expect(started).toHaveBeenCalledWith(field));
  });

  it("isn't there, and isn't asked for, while custom components are switched off or there are none", async () => {
    state.prefs = { appearance: { custom_components: false } };
    const off = show();
    await new Promise((done) => setTimeout(done, 20));
    expect(screen.queryByTestId("viz-module-visualizers")).toBeNull();
    off.unmount();
    state.prefs = {};
    state.items = [];
    show();
    await new Promise((done) => setTimeout(done, 20));
    expect(screen.queryByTestId("viz-module-visualizers")).toBeNull();
    expect(vizModulesApi.list).not.toHaveBeenCalled();
  });
});
