import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { DesktopCommand } from "@/lib/desktop/bridge";
import type { Track } from "@/lib/player/types";
import { usePlayerStore } from "@/stores/player-store";
import { DesktopIntegration } from "./desktop-integration";

const track = (id: string): Track => ({
  id,
  title: `Track ${id}`,
  artists: [{ id: `a-${id}`, name: `Artist ${id}` }],
  album: null,
  duration_ms: 180_000,
  artwork_url: null,
  stream_url: `/api/v1/tracks/${id}/stream`,
});

function renderIntegration() {
  return render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <DesktopIntegration />
    </QueryClientProvider>,
  );
}

function fakeBridge() {
  let handler: ((command: DesktopCommand) => void) | null = null;
  const bridge = {
    version: 1,
    platform: "win32",
    appVersion: "0.1.0",
    deviceName: "ZOEY-PC",
    clientName: "Sonara Desktop",
    setPlayback: vi.fn(),
    onCommand: vi.fn((h: (command: DesktopCommand) => void) => {
      handler = h;
      return () => {
        handler = null;
      };
    }),
  };
  return { bridge, send: (command: DesktopCommand) => handler?.(command), listening: () => handler !== null };
}

beforeEach(() => {
  localStorage.clear();
  usePlayerStore.getState().reset();
});

afterEach(() => {
  delete window.sonaraDesktop;
});

describe("DesktopIntegration", () => {
  it("does nothing in a browser", () => {
    const { container } = renderIntegration();
    expect(container).toBeEmptyDOMElement();
  });

  it("reports playback to the desktop app and follows its commands", async () => {
    const { bridge, send, listening } = fakeBridge();
    window.sonaraDesktop = bridge;
    usePlayerStore.getState().setQueue([track("1"), track("2")], 0, { autoplay: false });

    const view = renderIntegration();
    await waitFor(() =>
      expect(bridge.setPlayback).toHaveBeenLastCalledWith({
        available: true,
        playing: false,
        canPrevious: true,
        canNext: true,
        title: "Track 1",
        artist: "Artist 1",
        device: null,
      }),
    );

    act(() => send("next"));
    await waitFor(() => expect(bridge.setPlayback).toHaveBeenLastCalledWith(expect.objectContaining({ title: "Track 2" })));
    act(() => send("toggle"));
    expect(usePlayerStore.getState().isPlaying).toBe(true);

    view.unmount();
    expect(listening()).toBe(false);
  });
});
