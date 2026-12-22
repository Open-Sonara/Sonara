import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import type { ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { queryKeys } from "@/lib/api/query-keys";
import { vizCapabilities, vizSettingsAnswer } from "@/lib/viz-app/fixtures";
import { FollowingNow } from "./following-now";
import { VisualizerNotificationsNote } from "./notifications-note";
import { VisualizerPrivacySummary } from "./privacy-summary";

let permissions = ["library.stream", "visualizer.use"];
let visualizer = true;
const { viz, displays } = vi.hoisted(() => ({
  viz: { settings: vi.fn(), capabilities: vi.fn() },
  displays: { sessions: vi.fn(), overlays: vi.fn() },
}));

vi.mock("@/lib/auth/auth-provider", () => ({ useCurrentUser: () => ({ id: "me", permissions }) }));
vi.mock("@/lib/viz-app/api", async (original) => {
  const actual = await original<typeof import("@/lib/viz-app/api")>();
  return { ...actual, vizApi: { ...actual.vizApi, ...viz } };
});
vi.mock("@/lib/viz-app/displays/api", async (original) => {
  const actual = await original<typeof import("@/lib/viz-app/displays/api")>();
  return { ...actual, displaysApi: { ...actual.displaysApi, ...displays } };
});

function wrap(node: ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  client.setQueryData(queryKeys.me, { user: { id: "me", permissions }, features: { visualizer } });
  return render(<QueryClientProvider client={client}>{node}</QueryClientProvider>);
}

const companion = (role: "display" | "overlay" | "reader") => ({ id: `c-${role}`, role, name: role, session: null, automatic: true, same_browser: false, since: "2026-12-21T10:00:00Z", preset_ref: null, basis: null });

beforeEach(() => {
  permissions = ["library.stream", "visualizer.use"];
  visualizer = true;
  for (const fn of [...Object.values(viz), ...Object.values(displays)]) fn.mockReset();
  viz.settings.mockResolvedValue(vizSettingsAnswer());
  viz.capabilities.mockResolvedValue(vizCapabilities({ displays: true, overlays: true, external_streams: true, usage: true }));
  displays.overlays.mockResolvedValue({ items: [{ id: "o1" }, { id: "o2" }], limit: 10 });
  displays.sessions.mockResolvedValue({ players: [], companions: [companion("display"), companion("overlay")], limits: { display: 5, overlay: 5, reader: 5 }, server_time: "2026-12-21T10:00:00Z" });
});

describe("what can be seen from outside", () => {
  it("is summed up on the privacy page, with the ways to change it", async () => {
    wrap(<VisualizerPrivacySummary />);
    const list = await screen.findByTestId("privacy-visualizer");
    expect(list).toHaveTextContent("Screens where you’re signed in may show the picture");
    expect(await screen.findByText(/2 overlay addresses show what you chose/)).toBeInTheDocument();
    expect(list).toHaveTextContent("levels, bands and beats, never the music itself");
    expect(list).toHaveTextContent("isn’t counted");
    expect(screen.getByRole("link", { name: "Displays and overlays" })).toHaveAttribute("href", "/visualizer/displays#who");
  });

  it("isn't on the privacy page while the Visualizer is off for the person", () => {
    visualizer = false;
    wrap(<VisualizerPrivacySummary />);
    expect(screen.queryByTestId("privacy-visualizer")).toBeNull();
    expect(viz.settings).not.toHaveBeenCalled();
  });

  it("is named in the list of devices while something follows", async () => {
    wrap(<FollowingNow />);
    expect(await screen.findByTestId("following-now")).toHaveTextContent("A screen and an overlay in a stream follow your music now.");
  });

  it("says on the notifications page that following doesn't notify", () => {
    wrap(<VisualizerNotificationsNote />);
    expect(screen.getByText(/No notification comes when a screen/)).toBeInTheDocument();
    expect(screen.queryByText(/light that follows the music/)).toBeNull(); // administrators only
  });
});
