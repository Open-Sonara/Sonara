import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { MenuKit } from "@/components/library/menu-kit";
import { NO_USAGE } from "@/lib/offline/stream-cache";
import { useStreamCacheStore } from "@/stores/stream-cache-store";
import { StreamCacheMenuItem } from "./stream-cache";
import { StreamCacheSettings } from "./stream-cache-settings";

/** Phase 34: the streaming cache's settings section and the track menu's "Keep in streaming cache". */

const ACCOUNT = "0193b0c2-0000-7000-8000-00000000000a";
const PLAYLIST = "0193b0c2-0000-7000-8000-0000000000f1";
const TRACK = "01a21e5e-def3-7021-9082-06f69c010001";

const auth = vi.hoisted(() => ({ offline: true }));
vi.mock("@/lib/auth/auth-provider", () => ({
  useAuth: () => ({ user: { id: "0193b0c2-0000-7000-8000-00000000000a", permissions: ["library.stream"] }, features: { offline_downloads: auth.offline } }),
}));
vi.mock("@/lib/library/use-playlists", () => ({
  usePlaylistsIndex: () => ({ isPending: false, data: { playlists: [{ id: "0193b0c2-0000-7000-8000-0000000000f1", name: "Road trip" }] } }),
}));

function renderWithQuery(node: ReactNode) {
  return render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>{node}</QueryClientProvider>);
}

beforeEach(() => {
  auth.offline = true;
  window.localStorage.clear();
  // What the streaming cache needs: a secure context, a service worker controlling the page, Cache Storage, IndexedDB.
  Object.defineProperty(window, "isSecureContext", { configurable: true, value: true });
  Object.defineProperty(window, "caches", { configurable: true, value: { has: async () => false, keys: async () => [] } });
  Object.defineProperty(window, "indexedDB", { configurable: true, value: {} });
  Object.defineProperty(navigator, "serviceWorker", {
    configurable: true,
    value: { controller: { postMessage: vi.fn() }, addEventListener: () => undefined, removeEventListener: () => undefined, getRegistration: async () => undefined },
  });
  useStreamCacheStore.getState().load(ACCOUNT);
  useStreamCacheStore.getState().set({ supported: true, allowed: true, usage: NO_USAGE });
});

afterEach(() => {
  Reflect.deleteProperty(navigator, "serviceWorker");
  Reflect.deleteProperty(window, "caches");
  Reflect.deleteProperty(window, "indexedDB");
  Reflect.deleteProperty(window, "isSecureContext");
});

describe("streaming cache settings", () => {
  it("is off by default; turning it on shows the settings and saves them on this device", async () => {
    const user = userEvent.setup();
    renderWithQuery(<StreamCacheSettings />);
    const toggle = screen.getByRole("switch", { name: "Keep music you play" });
    expect(toggle).not.toBeChecked();
    expect(screen.queryByRole("combobox", { name: "Maximum size" })).not.toBeInTheDocument();

    await user.click(toggle);
    expect(toggle).toBeChecked();
    expect(screen.getByRole("combobox", { name: "Maximum size" })).toHaveTextContent("1 GB");
    expect(screen.getByTestId("stream-cache-usage")).toHaveTextContent("The streaming cache holds 0 tracks · 0 B of 1 GB.");
    expect(JSON.parse(window.localStorage.getItem("sonara.streamCache.v1")!)).toMatchObject({ account: ACCOUNT, config: { enabled: true } });

    // A chosen playlist's tracks are protected.
    await user.click(screen.getByRole("checkbox", { name: "Road trip" }));
    expect(useStreamCacheStore.getState().config.playlists).toEqual([PLAYLIST]);
    expect(screen.getByRole("switch", { name: "Liked Songs" })).toBeChecked();
    // Honest about what the browser reports: jsdom has no navigator.connection.
    expect(screen.getByTestId("stream-cache-connection")).toHaveTextContent("doesn’t report the connection type");
    expect(screen.getByText(/Tracks the server streams straight from a storage location aren’t/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Clear streaming cache" })).toBeDisabled();
  });

  it("says so when the server doesn't allow keeping music on devices", () => {
    auth.offline = false;
    renderWithQuery(<StreamCacheSettings />);
    expect(screen.getByText("Offline listening is turned off on this server, and with it the streaming cache.")).toBeInTheDocument();
    expect(screen.queryByRole("switch", { name: "Keep music you play" })).not.toBeInTheDocument();
  });

  it("says why when the browser can't run it", () => {
    Object.defineProperty(window, "isSecureContext", { configurable: true, value: false });
    renderWithQuery(<StreamCacheSettings />);
    expect(screen.getByText("The streaming cache needs Sonara to be opened over HTTPS (or on localhost).")).toBeInTheDocument();
  });
});

describe("Keep in streaming cache", () => {
  const kit = {
    Item: ({ children, onSelect }: { children: ReactNode; onSelect?: (e: Event) => void }) => (
      <button type="button" onClick={() => onSelect?.(new Event("select"))}>
        {children}
      </button>
    ),
  } as unknown as MenuKit;
  const track = { id: TRACK, title: "Night Drive", segment: null };

  it("is offered only while the streaming cache is on, and pins the track", async () => {
    const user = userEvent.setup();
    const { rerender } = renderWithQuery(<StreamCacheMenuItem kit={kit} track={track} />);
    expect(screen.queryByRole("button")).not.toBeInTheDocument();

    act(() => useStreamCacheStore.getState().update({ enabled: true }));
    rerender(
      <QueryClientProvider client={new QueryClient()}>
        <StreamCacheMenuItem kit={kit} track={track} />
      </QueryClientProvider>,
    );
    await user.click(screen.getByRole("button", { name: "Keep in streaming cache" }));
    expect(useStreamCacheStore.getState().pinned).toEqual([TRACK]);
    expect(JSON.parse(window.localStorage.getItem("sonara.streamCache.v1")!).pinned).toEqual([TRACK]);
    await user.click(screen.getByRole("button", { name: "Stop keeping in streaming cache" }));
    expect(useStreamCacheStore.getState().pinned).toEqual([]);
  });
});
