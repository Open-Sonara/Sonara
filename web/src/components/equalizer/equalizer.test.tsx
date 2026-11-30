import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState, type ReactNode } from "react";
import { beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import type { EqChain, TrackEq } from "@/lib/api/types";
import { graphicBands } from "@/lib/player/eq";
import { DEFAULT_PLAYBACK } from "@/lib/player/sound";
import { resetTrackEqs, setTrackEqEnabled, useTrackEqStore } from "@/lib/player/track-eq";
import type { Track } from "@/lib/player/types";
import { initialPlayerData, usePlayerStore } from "@/stores/player-store";
import { usePlaybackSettings } from "@/stores/playback-settings-store";

const api = vi.hoisted(() => ({
  eq: {
    presets: vi.fn(),
    createPreset: vi.fn(),
    updatePreset: vi.fn(),
    removePreset: vi.fn(),
    trackEqs: vi.fn(),
    lookupTrackEqs: vi.fn(),
    putTrackEq: vi.fn(),
    removeTrackEq: vi.fn(),
  },
  me: { updatePreferences: vi.fn() },
}));
vi.mock("@/lib/api/endpoints", () => ({ eqApi: api.eq, meApi: api.me, tracksApi: { streamInfo: vi.fn(() => new Promise(() => undefined)) } }));
vi.mock("next/navigation", () => ({ usePathname: () => "/", useRouter: () => ({ push: vi.fn() }) }));
const PREFERENCES = { theme: "dark", accent_color: null, streaming_quality: "original", custom_bitrate_kbps: null, preferences: {} };
vi.mock("@/lib/auth/auth-provider", () => ({
  useAuth: () => ({ user: { id: "u1", permissions: ["library.stream"] }, preferences: PREFERENCES, applyPreferences: () => undefined }),
}));

import { ChainEditor } from "./chain-editor";
import { ImportEqDialog } from "./eq-presets-bar";
import { DefaultEqEditor, SongEqEditor } from "./equalizer-editors";
import { SoundSettings, songEqStatus, useSoundActive } from "@/components/player/sound-controls";

beforeAll(() => {
  // Radix Select uses pointer capture and scrolling, which jsdom lacks.
  Element.prototype.hasPointerCapture ??= () => false;
  Element.prototype.releasePointerCapture ??= () => undefined;
  Element.prototype.scrollIntoView ??= () => undefined;
});

function wrap(children: ReactNode) {
  return render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>{children}</QueryClientProvider>);
}

/** A ChainEditor holding its own chain, reporting each change. */
function Editor({ initial, onChain, autoGain = false, under = null }: { initial: EqChain; onChain: (c: EqChain) => void; autoGain?: boolean; under?: EqChain | null }) {
  const [chain, setChain] = useState(initial);
  return (
    <ChainEditor
      chain={chain}
      onChange={(c) => {
        setChain(c);
        onChain(c);
      }}
      under={under}
      autoGain={autoGain}
      presetKey="custom"
      onApplyPreset={() => undefined}
      name="Default EQ"
    />
  );
}

const track: Track = { id: "t1", title: "Night Drive", artists: [{ id: "a1", name: "Kaito" }], album: null, duration_ms: 200_000, artwork_url: null, stream_url: "/api/v1/tracks/t1/stream" };
const songEq = (mode: TrackEq["mode"]): TrackEq => ({ track_id: "t1", mode, bands: [{ type: "peaking", freq: 3000, gain: 4, q: 2, enabled: true }], preamp_db: 0, updated_at: "2026-11-30T12:00:00Z" });

beforeEach(() => {
  for (const fn of [...Object.values(api.eq), api.me.updatePreferences]) fn.mockReset();
  api.eq.presets.mockResolvedValue({ items: [] });
  api.me.updatePreferences.mockImplementation(async (body: unknown) => body);
  resetTrackEqs();
  setTrackEqEnabled(true);
  usePlaybackSettings.setState({ prefs: DEFAULT_PLAYBACK, dirty: false, loaded: true });
  usePlayerStore.setState({ ...initialPlayerData });
});

describe("the curve and the graphic view", () => {
  it("moves a band with the keyboard and with the sliders, frequencies fixed", () => {
    const onChain = vi.fn();
    wrap(<Editor initial={{ bands: graphicBands([]), preamp_db: 0 }} onChain={onChain} />);
    expect(screen.getByTestId("eq-bands")).toBeInTheDocument();
    const nodes = screen.getAllByTestId("eq-node");
    expect(nodes).toHaveLength(10);
    expect(nodes[2]).toHaveAccessibleName("Band 3: Peak, 125 Hz, 0 dB, Q 1.1");
    fireEvent.keyDown(nodes[2], { key: "ArrowUp" });
    expect(onChain).toHaveBeenLastCalledWith({ bands: graphicBands([0, 0, 1]), preamp_db: 0 });
    fireEvent.keyDown(nodes[2], { key: "ArrowUp", shiftKey: true });
    expect(onChain.mock.lastCall![0].bands[2].gain).toBe(4);
    // The graphic view keeps the frequencies.
    onChain.mockClear();
    fireEvent.keyDown(nodes[2], { key: "ArrowRight" });
    expect(onChain).not.toHaveBeenCalled();
    fireEvent.keyDown(screen.getByRole("slider", { name: "1k Hz" }), { key: "ArrowDown" });
    expect(onChain.mock.lastCall![0].bands[5].gain).toBe(-1);
  });

  it("offers to start over when the bands aren't the graphic layout", async () => {
    const user = userEvent.setup();
    const onChain = vi.fn();
    wrap(<Editor initial={{ bands: [{ type: "notch", freq: 60, gain: 0, q: 10, enabled: true }], preamp_db: -2 }} onChain={onChain} />);
    // Opens on the parametric view.
    expect(screen.getByRole("tab", { name: "Parametric" })).toHaveAttribute("aria-selected", "true");
    await user.click(screen.getByRole("tab", { name: "Graphic" }));
    await user.click(screen.getByRole("button", { name: "Replace them with the 10 graphic bands" }));
    expect(onChain).toHaveBeenLastCalledWith({ bands: graphicBands([]), preamp_db: -2 });
    expect(screen.getByTestId("eq-bands")).toBeInTheDocument();
  });
});

describe("the view", () => {
  it("follows the bands until the person picks one (the saved EQ can arrive after the editor opens)", async () => {
    const parametric = { bands: [{ type: "notch" as const, freq: 60, gain: 0, q: 10, enabled: true }], preamp_db: 0 };
    const props = { onChange: vi.fn(), autoGain: false, presetKey: "custom", onApplyPreset: vi.fn(), name: "Default EQ" };
    const client = new QueryClient();
    const { rerender } = render(
      <QueryClientProvider client={client}>
        <ChainEditor chain={{ bands: graphicBands([]), preamp_db: 0 }} {...props} />
      </QueryClientProvider>,
    );
    expect(screen.getByRole("tab", { name: "Graphic" })).toHaveAttribute("aria-selected", "true");
    rerender(
      <QueryClientProvider client={client}>
        <ChainEditor chain={parametric} {...props} />
      </QueryClientProvider>,
    );
    expect(screen.getByRole("tab", { name: "Parametric" })).toHaveAttribute("aria-selected", "true");
    await userEvent.setup().click(screen.getByRole("tab", { name: "Graphic" }));
    expect(screen.getByRole("button", { name: "Replace them with the 10 graphic bands" })).toBeInTheDocument();
  });
});

describe("the parametric view", () => {
  it("adds, edits with exact values, reorders, switches off and removes bands", async () => {
    const user = userEvent.setup();
    const onChain = vi.fn();
    wrap(<Editor initial={{ bands: [{ type: "peaking", freq: 1000, gain: 2, q: 1, enabled: true }], preamp_db: 0 }} onChain={onChain} />);
    await user.click(screen.getByRole("button", { name: "Add band" }));
    expect(onChain.mock.lastCall![0].bands).toHaveLength(2);
    expect(screen.getAllByTestId("eq-band")).toHaveLength(2);

    const freq = screen.getByRole("textbox", { name: "Band 1 frequency in hertz" });
    await user.clear(freq);
    await user.type(freq, "250{Enter}");
    expect(onChain.mock.lastCall![0].bands[0].freq).toBe(250);
    const gain = screen.getByRole("textbox", { name: "Band 1 gain in decibels" });
    await user.clear(gain);
    await user.type(gain, "−3,5");
    await user.tab();
    expect(onChain.mock.lastCall![0].bands[0].gain).toBe(-3.5);
    // Out of range is kept in range; nonsense puts the last value back.
    const q = screen.getByRole("textbox", { name: "Band 1 Q" });
    await user.clear(q);
    await user.type(q, "99{Enter}");
    expect(onChain.mock.lastCall![0].bands[0].q).toBe(20);
    await user.clear(q);
    await user.type(q, "abc{Enter}");
    expect(q).toHaveValue("20");

    await user.click(screen.getByRole("button", { name: "Move band 1 down" }));
    expect(onChain.mock.lastCall![0].bands[1].freq).toBe(250);
    await user.click(screen.getByRole("switch", { name: "Band 2 on" }));
    expect(onChain.mock.lastCall![0].bands[1].enabled).toBe(false);
    await user.click(screen.getByRole("button", { name: "Remove band 1" }));
    expect(onChain.mock.lastCall![0].bands).toEqual([{ type: "peaking", freq: 250, gain: -3.5, q: 20, enabled: false }]);

    // The type decides which values there are.
    await user.click(screen.getByRole("combobox", { name: "Band 1 type" }));
    await user.click(screen.getByRole("option", { name: "Low shelf" }));
    expect(onChain.mock.lastCall![0].bands[0]).toMatchObject({ type: "lowshelf", gain: -3.5 });
    expect(screen.getByText("Fixed slope (0.71)")).toBeInTheDocument();
    expect(screen.queryByRole("textbox", { name: "Band 1 Q" })).not.toBeInTheDocument();
  });

  it("changes Q with Page Up and the frequency with the arrow keys on a node", () => {
    const onChain = vi.fn();
    wrap(<Editor initial={{ bands: [{ type: "peaking", freq: 1000, gain: 0, q: 1, enabled: true }], preamp_db: 0 }} onChain={onChain} />);
    const node = screen.getByTestId("eq-node");
    fireEvent.keyDown(node, { key: "PageUp" });
    expect(onChain.mock.lastCall![0].bands[0].q).toBe(1.1);
    fireEvent.keyDown(node, { key: "ArrowRight", shiftKey: true });
    expect(onChain.mock.lastCall![0].bands[0].freq).toBe(1260); // up a major third, rounded to 10 Hz
  });

  it("warns about clipping and lowers the preamp, or explains auto gain", async () => {
    const user = userEvent.setup();
    const onChain = vi.fn();
    const loud = { bands: [{ type: "peaking" as const, freq: 2000, gain: 6, q: 2, enabled: true }], preamp_db: 0 };
    const { unmount } = wrap(<Editor initial={loud} onChain={onChain} />);
    expect(screen.getByTestId("eq-level")).toHaveTextContent("raises some frequencies by up to 6 dB");
    await user.click(screen.getByRole("button", { name: "Lower the preamp by 6 dB" }));
    expect(onChain.mock.lastCall![0].preamp_db).toBe(-6);
    expect(screen.getByTestId("eq-level")).toHaveTextContent("Nothing goes over 0 dB.");
    unmount();
    wrap(<Editor initial={loud} onChain={onChain} autoGain />);
    expect(screen.getByTestId("eq-level")).toHaveTextContent("Auto gain lowers the level by 6 dB");
  });

  it("draws the combined curve when a song's EQ is added on top of the default", () => {
    wrap(<Editor initial={{ bands: [], preamp_db: 0 }} onChain={vi.fn()} under={{ bands: graphicBands([3]), preamp_db: 0 }} />);
    expect(screen.getAllByTestId("eq-curve-total").length).toBeGreaterThan(0);
  });
});

describe("importing", () => {
  it("reads Equalizer APO text, lists the lines it can't read, and imports the rest", async () => {
    const user = userEvent.setup();
    const onImport = vi.fn();
    wrap(<ImportEqDialog onClose={vi.fn()} onImport={onImport} />);
    expect(screen.getByRole("button", { name: "Import" })).toBeDisabled();
    await user.click(screen.getByRole("textbox", { name: "Text" }));
    await user.paste("Preamp: -6.2 dB\nFilter 1: ON PK Fc 105 Hz Gain 3.1 dB Q 0.70\nFilter 2: ON BP Fc 900 Hz Q 2");
    expect(screen.getByText(/Reads 1 filter and a preamp of −6.2 dB/)).toBeInTheDocument();
    expect(within(screen.getByTestId("eq-import-problems")).getByText(/Line 3: band-pass filters \(BP\) aren’t supported/)).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Import" }));
    expect(onImport).toHaveBeenCalledWith(expect.objectContaining({ chain: { bands: [{ type: "peaking", freq: 105, gain: 3.1, q: 0.7, enabled: true }], preamp_db: -6.2 } }));
    expect(api.eq.createPreset).not.toHaveBeenCalled();
  });

  it("can keep the import as a preset", async () => {
    const user = userEvent.setup();
    api.eq.createPreset.mockResolvedValue({ id: "p1", name: "Headphones", bands: [], preamp_db: 0, created_at: "", updated_at: "" });
    wrap(<ImportEqDialog onClose={vi.fn()} onImport={vi.fn()} />);
    await user.click(screen.getByRole("textbox", { name: "Text" }));
    await user.paste("Filter: ON HSC Fc 8000 Hz Gain -2 dB Q 0.7");
    await user.type(screen.getByRole("textbox", { name: /Save as a preset named/ }), "Headphones");
    await user.click(screen.getByRole("button", { name: "Import" }));
    await waitFor(() => expect(api.eq.createPreset).toHaveBeenCalledWith({ name: "Headphones", bands: [{ type: "highshelf", freq: 8000, gain: -2, q: 0.707, enabled: true }], preamp_db: 0 }));
  });
});

describe("the default EQ", () => {
  it("turns off (bypass) and on, heard at once and saved with the playback settings", async () => {
    const user = userEvent.setup();
    wrap(<DefaultEqEditor />);
    await user.click(screen.getByRole("switch", { name: "Equalizer" }));
    expect(usePlaybackSettings.getState().prefs.eq.enabled).toBe(false);
    expect(screen.getByText(/The equalizer is off/)).toBeInTheDocument();
    await waitFor(() => expect(api.me.updatePreferences).toHaveBeenCalled(), { timeout: 2000 });
    const saved = api.me.updatePreferences.mock.lastCall![0] as { preferences: { playback: { eq: { enabled: boolean } } } };
    expect(saved.preferences.playback.eq.enabled).toBe(false);
    await user.click(screen.getByRole("switch", { name: "Auto gain" }));
    expect(usePlaybackSettings.getState().prefs.eq.auto_gain).toBe(true);
  });
});

describe("a song's own EQ", () => {
  it("gives a song its own EQ instead of the default, changes how it's used and goes back to the default", async () => {
    const user = userEvent.setup();
    api.eq.lookupTrackEqs.mockResolvedValue({ items: [] });
    api.eq.putTrackEq.mockImplementation(async (trackId: string, body: object) => ({ track_id: trackId, updated_at: "2026-11-30T12:00:00Z", ...body }));
    api.eq.removeTrackEq.mockResolvedValue(undefined);
    usePlaybackSettings.getState().patch({ eq: { ...DEFAULT_PLAYBACK.eq, bands: graphicBands([2]), preamp_db: -1 } });
    wrap(<SongEqEditor trackId="t1" title="Night Drive" />);
    expect(await screen.findByText(/“Night Drive” uses your default EQ/)).toBeInTheDocument();
    expect(screen.getByText("Play this song to hear your changes.")).toBeInTheDocument();
    await user.click(screen.getByRole("radio", { name: /Instead of the default EQ/ }));
    await user.click(screen.getByRole("button", { name: "Give this song its own EQ" }));
    // Instead of the default, it starts as a copy of it, so nothing changes until it's edited.
    expect(api.eq.putTrackEq).toHaveBeenCalledWith("t1", { mode: "replace", bands: graphicBands([2]), preamp_db: -1 });
    expect(await screen.findByRole("radio", { name: /Instead of the default EQ/ })).toBeChecked();

    await user.click(screen.getByRole("radio", { name: /On top of the default EQ/ }));
    expect(useTrackEqStore.getState().byTrack.t1?.mode).toBe("layer"); // heard at once
    await waitFor(() => expect(api.eq.putTrackEq).toHaveBeenLastCalledWith("t1", expect.objectContaining({ mode: "layer" })), { timeout: 2000 });

    await user.click(screen.getByRole("button", { name: "Use the default for this song" }));
    expect(api.eq.removeTrackEq).toHaveBeenCalledWith("t1");
    expect(await screen.findByRole("button", { name: "Give this song its own EQ" })).toBeInTheDocument();
  });

  it("says when it couldn't check and offers to try again", async () => {
    const user = userEvent.setup();
    api.eq.lookupTrackEqs.mockRejectedValue(new Error("offline"));
    wrap(<SongEqEditor trackId="t1" title="Night Drive" />);
    expect(await screen.findByText(/Couldn’t check this song’s EQ/)).toBeInTheDocument();
    api.eq.lookupTrackEqs.mockResolvedValue({ items: [songEq("layer")] });
    await user.click(screen.getByRole("button", { name: "Try again" }));
    expect(await screen.findByRole("radio", { name: /On top of the default EQ/ })).toBeChecked();
  });
});

describe("the sound menu", () => {
  function Active() {
    return <span data-testid="active">{String(useSoundActive().active)}</span>;
  }

  it("says what the playing song uses and opens the editor for it", async () => {
    api.eq.lookupTrackEqs.mockResolvedValue({ items: [songEq("replace")] });
    act(() => usePlayerStore.getState().setQueue([track], 0, { autoplay: false }));
    wrap(
      <>
        <SoundSettings />
        <Active />
      </>,
    );
    expect(await screen.findByText("This song uses its own EQ instead of the default.")).toBeInTheDocument();
    expect(screen.getByTestId("active")).toHaveTextContent("true");
    expect(screen.getByRole("button", { name: "Edit this song’s EQ" })).toBeInTheDocument();
    await userEvent.setup().click(screen.getByRole("switch", { name: "Equalizer on" }));
    expect(screen.getByText(/It isn’t heard while the equalizer is off/)).toBeInTheDocument();
    expect(screen.getByTestId("active")).toHaveTextContent("false");
  });

  it("words every state", () => {
    expect(songEqStatus(undefined)).toBe("Checking this song’s EQ…");
    expect(songEqStatus(undefined, true)).toMatch(/default EQ \(its own couldn’t be checked\)/);
    expect(songEqStatus(null)).toBe("This song uses the default EQ.");
    expect(songEqStatus(songEq("layer"))).toBe("This song uses its own EQ on top of the default.");
  });
});
