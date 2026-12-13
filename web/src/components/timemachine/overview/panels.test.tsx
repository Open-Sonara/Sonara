import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import type { ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { Overview } from "@/lib/timemachine/types";
import { OVERVIEW_PANELS, TimeMachineOverview } from "../overview";
import { block, panel, type OverviewPanel } from "./types";
import { PANELS as W1 } from "./w1";
import { PANELS as W2 } from "./w2";
import { PANELS as W3 } from "./w3";

const { tm } = vi.hoisted(() => ({ tm: { overview: vi.fn() } }));
vi.mock("next/navigation", () => ({ useRouter: () => ({ push: vi.fn(), replace: vi.fn() }), usePathname: () => "/time-machine" }));
vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));
vi.mock("@/lib/auth/auth-provider", () => ({ useCurrentUser: () => ({ id: "me", permissions: ["library.stream"] }), useAuth: () => ({ user: { id: "me", permissions: ["library.stream"] } }) }));
vi.mock("@/lib/timemachine/api", async (original) => {
  const actual = await original<typeof import("@/lib/timemachine/api")>();
  return { ...actual, timeMachineApi: { ...actual.timeMachineApi, ...tm } };
});

function wrap(node: ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={client}>{node}</QueryClientProvider>);
}

const view = (blocks: Overview["blocks"]): Overview => ({ today: "2026-12-13", tz: "UTC", data_version: 1, status: "ready", pinned: false, blocks });

function Named({ data, overview }: { data: { n: number }; overview: Overview }) {
  return (
    <p data-testid="panel">
      {overview.blocks.find((b) => b.data === data)?.name} {data.n}
    </p>
  );
}

function Broken(): ReactNode {
  throw new Error("broken panel");
}

beforeEach(() => tm.overview.mockReset());

describe("Overview panel maps", () => {
  it("merges the three areas' maps, W1 holding the foundation's blocks", () => {
    expect(Object.keys(W1)).toEqual(["coverage", "periods", "jobs", "on_this_day", "suggested_soundtracks"]);
    expect(OVERVIEW_PANELS).toEqual({ ...W1, ...W2, ...W3 });
    const overview = view([{ name: "on_this_day", data: { years: [2019] } }]);
    expect(block<{ years: number[] }>(overview, "on_this_day")?.years).toEqual([2019]);
    expect(block(overview, "memories")).toBeNull();
  });

  it("renders blocks in the server's order, leaves out blocks without a panel and panels that fail", async () => {
    vi.spyOn(console, "error").mockImplementation(() => undefined);
    const panels: Record<string, OverviewPanel> = { second: panel(Named), first: panel(Named), broken: Broken as OverviewPanel };
    tm.overview.mockResolvedValue(
      view([
        { name: "first", data: { n: 1 } },
        { name: "unknown_block", data: { n: 9 } },
        { name: "broken", data: {} },
        { name: "second", data: { n: 2 } },
        { name: "toString", data: { n: 3 } },
      ]),
    );
    wrap(<TimeMachineOverview panels={panels} />);
    await screen.findByTestId("timemachine-overview");
    expect(screen.getAllByTestId("panel").map((p) => p.textContent)).toEqual(["first 1", "second 2"]);
    expect(screen.queryByText(/unknown_block/)).toBeNull();
  });
});
