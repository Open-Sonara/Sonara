import { act, render } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { Track } from "@/lib/player/types";
import { initialPlayerData, usePlayerStore } from "@/stores/player-store";

vi.mock("@/lib/api/endpoints", () => ({ radioApi: { track: vi.fn(), artist: vi.fn() }, recommendationsApi: { hide: vi.fn() } }));

import { radioApi } from "@/lib/api/endpoints";
import { RadioContinuation } from "./radio";

const track = (id: string): Track => ({
  id,
  title: `Song ${id}`,
  artists: [{ id: "a1", name: "Kaito" }],
  album: null,
  duration_ms: 200_000,
  artwork_url: null,
  stream_url: `/api/v1/tracks/${id}/stream`,
});

beforeEach(() => {
  vi.mocked(radioApi.track).mockResolvedValue({ tracks: [] } as never);
  usePlayerStore.setState({ ...initialPlayerData });
});

describe("radio continuation", () => {
  it("extends a station only on the device that plays it, not one that just opened Sonara", async () => {
    // A station near its end, as a device that opens Sonara takes it from the server (paused).
    usePlayerStore.getState().restoreQueue([track("a"), track("b")], 1, { positionSeconds: 0, shuffle: false, repeat: "off", context: { type: "radio", id: "track:a" } });
    render(<RadioContinuation />);
    // Extending the queue here would save it over the queue of the device that plays.
    expect(radioApi.track).not.toHaveBeenCalled();

    await act(async () => usePlayerStore.getState().play());
    expect(radioApi.track).toHaveBeenCalledTimes(1);
  });
});
