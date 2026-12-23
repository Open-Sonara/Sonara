import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { TooltipProvider } from "@/components/ui/tooltip";
import type { Device } from "@/lib/api/types";
import type { Track } from "@/lib/player/types";
import { setConnectSender, useConnectStore } from "@/stores/connect-store";
import { initialPlayerData, selectCurrentEntry, usePlayerStore } from "@/stores/player-store";
import { useUiStore } from "@/stores/ui-store";
import { MiniPlayer } from "./mini-player";

vi.mock("@/lib/auth/auth-provider", () => ({
  useAuth: () => ({ user: null, features: null, preferences: null, applyPreferences: () => undefined }),
}));
let vizAvailable = false;
vi.mock("@/components/visualizer/player/use-viz", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/components/visualizer/player/use-viz")>()),
  useVizAvailable: () => vizAvailable,
}));

const track = (n: number): Track => ({
  id: `t${n}`,
  title: `Song ${n}`,
  artists: [{ id: "a1", name: "Kaito" }],
  album: null,
  duration_ms: 200_000,
  artwork_url: null,
  stream_url: `/api/v1/tracks/t${n}/stream`,
});

const desktop: Device = {
  id: "desk",
  name: "Studio desktop",
  device_type: "desktop",
  client_name: "Sonara Desktop",
  client_version: "0.9.0",
  quality_override: null,
  last_active_at: null,
  created_at: "2026-12-01T00:00:00Z",
  online: true,
  active: true,
};

function renderMini() {
  return render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <TooltipProvider>
        <MiniPlayer />
      </TooltipProvider>
    </QueryClientProvider>,
  );
}

const connectBefore = useConnectStore.getState();

beforeEach(() => {
  usePlayerStore.setState({ ...initialPlayerData });
  useUiStore.setState({ fullScreenPlayerOpen: false });
  vizAvailable = false;
});

afterEach(() => {
  setConnectSender(null);
  useConnectStore.setState({ ...connectBefore });
});

describe("MiniPlayer (phones)", () => {
  it("has previous, play/pause and next, which control this device's queue", async () => {
    usePlayerStore.getState().setQueue([track(1), track(2), track(3)], 0, { autoplay: false });
    renderMini();
    const controls = screen.getByRole("group", { name: "Playback" });
    const user = userEvent.setup();

    await user.click(within(controls).getByRole("button", { name: "Play" }));
    expect(usePlayerStore.getState().isPlaying).toBe(true);
    await user.click(within(controls).getByRole("button", { name: "Next" }));
    expect(selectCurrentEntry(usePlayerStore.getState())?.track.title).toBe("Song 2");
    expect(screen.getByTestId("mini-player")).toHaveTextContent("Song 2");
    await user.click(within(controls).getByRole("button", { name: "Previous" }));
    expect(selectCurrentEntry(usePlayerStore.getState())?.track.title).toBe("Song 1");
    await user.click(within(controls).getByRole("button", { name: "Pause" }));
    expect(usePlayerStore.getState().isPlaying).toBe(false);
  });

  it("says why Next does nothing on the last track", () => {
    usePlayerStore.getState().setQueue([track(1)], 0, { autoplay: false });
    renderMini();
    const next = screen.getByRole("button", { name: "Next" });
    expect(next).toHaveAttribute("aria-disabled", "true");
    expect(next).toHaveAccessibleDescription("This is the last track in the queue.");
    expect(screen.getByRole("button", { name: "Previous" })).not.toHaveAttribute("aria-disabled");
  });

  it("opens the full-screen player (seek bar, queue, lyrics, devices and sound) from the track", async () => {
    usePlayerStore.getState().setQueue([track(1), track(2)], 0, { autoplay: false });
    renderMini();
    await userEvent.setup().click(screen.getByRole("button", { name: /^Open full-screen player/ }));
    expect(useUiStore.getState().fullScreenPlayerOpen).toBe(true);
  });

  it("explains the disabled controls when nothing is playing", () => {
    renderMini();
    expect(screen.getByText("Nothing playing")).toBeInTheDocument();
    for (const name of ["Previous", "Play", "Next"]) {
      const button = screen.getByRole("button", { name });
      expect(button).toHaveAttribute("aria-disabled", "true");
      expect(button).toHaveAccessibleDescription(/Nothing is playing/);
    }
  });

  it("sends previous, play/pause and next to the device that's playing (Connect)", async () => {
    usePlayerStore.getState().setQueue([track(1), track(2), track(3)], 1, { autoplay: false });
    const sent = vi.fn((message: unknown) => Boolean(message));
    setConnectSender(sent);
    act(() =>
      useConnectStore.setState({
        status: "connected",
        deviceId: "phone",
        activeDeviceId: "desk",
        devices: [desktop],
        state: { device_id: "desk", track_id: "t2", playing: true, duration_ms: 200_000, position_ms: 10_000 },
        stateAt: Date.now(),
      }),
    );
    renderMini();
    expect(screen.getByTestId("connect-remote-banner")).toHaveTextContent("Playing on Studio desktop");
    const controls = screen.getByRole("group", { name: "Playback" });
    const user = userEvent.setup();
    await user.click(within(controls).getByRole("button", { name: "Next" }));
    await user.click(within(controls).getByRole("button", { name: "Previous" }));
    await user.click(within(controls).getByRole("button", { name: "Pause" }));
    expect(sent.mock.calls.map(([message]) => (message as { action: string }).action)).toEqual(["next", "previous", "toggle"]);
    expect(sent).toHaveBeenCalledWith(expect.objectContaining({ type: "command", target: "desk" }));
    // This device's own queue stays where it was.
    expect(usePlayerStore.getState().index).toBe(1);
    expect(usePlayerStore.getState().isPlaying).toBe(false);
  });

  it("has the Visualizer's button while the Visualizer is there (hidden below 400 px), and none when it isn't", () => {
    usePlayerStore.getState().setQueue([track(1)], 0, { autoplay: false });
    const { unmount } = renderMini();
    expect(screen.queryByTestId("mini-visualizer-toggle")).toBeNull();
    unmount();
    vizAvailable = true;
    renderMini();
    const button = screen.getByRole("button", { name: "Visualizer" });
    expect(button).toHaveAttribute("data-testid", "mini-visualizer-toggle");
    expect(button).toHaveClass("hidden", "min-[400px]:grid");
    expect(button).toHaveAttribute("aria-pressed", "false");
  });
});
