import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { ComponentCapability } from "@/lib/api/types";
import { nothingToAnalyse, type AnalysisPost } from "@/lib/modules/analysis-feed";
import { usePlayerStore } from "@/stores/player-store";
import { ComponentFrame } from "./component-frame";
import type { ComponentEntry } from "./use-components";

const feeds: { post: AnalysisPost; wake: ReturnType<typeof vi.fn>; stop: ReturnType<typeof vi.fn> }[] = [];
vi.mock("@/lib/modules/analysis-feed", async (original) => ({
  ...(await original<typeof import("@/lib/modules/analysis-feed")>()),
  startAnalysisFeed: (post: AnalysisPost) => {
    const feed = { post, wake: vi.fn(), stop: vi.fn() };
    feeds.push(feed);
    return feed;
  },
}));
vi.mock("next/navigation", () => ({ useRouter: () => ({ push: vi.fn() }) }));
vi.mock("@/lib/auth/auth-provider", () => ({ useAuth: () => ({ user: { id: "u1" } }) }));
const look = { mode: "dark", tokens: {}, radius: "0", font: "", components: { effects: { motion: "full" } } };
vi.mock("@/components/layout/theme-bridge", () => ({ useAppearance: () => look }));

let seen: ((visible: boolean) => void) | null = null;

function show(capabilities: ComponentCapability[]) {
  const component = { id: "ring", title: "Ring", target: "visualizer", url: "/api/v1/modules/org.example/components/ring", height: 200, capabilities };
  const entry = { module: { id: "org.example", name: "Example" }, component } as unknown as ComponentEntry;
  render(
    <QueryClientProvider client={new QueryClient()}>
      <ComponentFrame entry={entry} />
    </QueryClientProvider>,
  );
  const frame = screen.getByTestId<HTMLIFrameElement>("component-frame");
  const posted = vi.spyOn(frame.contentWindow!, "postMessage").mockImplementation(() => {});
  const ready = () => fireEvent(window, new MessageEvent("message", { data: { sonara: 1, type: "ready" }, source: frame.contentWindow }));
  return { frame, posted, ready };
}

beforeEach(() => {
  feeds.length = 0;
  vi.stubGlobal(
    "IntersectionObserver",
    class {
      constructor(callback: (entries: { isIntersecting: boolean }[]) => void) {
        seen = (visible) => act(() => callback([{ isIntersecting: visible }]));
      }
      observe() {}
      disconnect() {}
    },
  );
  usePlayerStore.setState({ queue: [], index: -1, isPlaying: false });
});
afterEach(() => {
  vi.unstubAllGlobals();
  seen = null;
});

describe("a component with audio.analysis", () => {
  it("gets it once its page is ready, handed over instead of copied", () => {
    const { posted, ready } = show(["audio.analysis"]);
    expect(feeds).toHaveLength(0);
    ready();
    expect(feeds).toHaveLength(1);
    const buffer = new ArrayBuffer(8);
    feeds[0].post(nothingToAnalyse("Nothing."), [buffer]);
    expect(posted).toHaveBeenLastCalledWith(expect.objectContaining({ sonara: 1, type: "analysis", basis: "none", reason: "Nothing." }), "*", [buffer]);
  });

  it("only while its frame can be seen", () => {
    const { ready } = show(["audio.analysis"]);
    ready();
    seen!(false);
    expect(feeds[0].stop).toHaveBeenCalled();
    seen!(true);
    expect(feeds).toHaveLength(2);
    expect(feeds[1].stop).not.toHaveBeenCalled();
  });

  it("again when something starts to play", () => {
    const { ready } = show(["audio.analysis"]);
    ready();
    feeds[0].wake.mockClear();
    act(() => usePlayerStore.setState({ queue: [{ uid: "1", track: { id: "t1", title: "Song", artists: [], album: null, duration_ms: 1000 } }] as never, index: 0, isPlaying: true }));
    expect(feeds).toHaveLength(1);
    expect(feeds[0].wake).toHaveBeenCalled();
  });

  it("never without the capability", () => {
    const { ready } = show(["playback.state", "audio.spectrum"]);
    ready();
    expect(feeds).toHaveLength(0);
  });
});
