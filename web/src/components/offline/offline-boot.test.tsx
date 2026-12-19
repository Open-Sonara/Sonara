import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ThemeProvider } from "@/components/layout/theme-provider";
import { TooltipProvider } from "@/components/ui/tooltip";
import { insightsStatus } from "@/lib/insights/fixtures";
import { insightsKeys } from "@/lib/insights/keys";
import { listeningKeys } from "@/lib/insights/w1/api";
import { answer } from "@/lib/insights/w1/fixtures";
import type { SavedAnswer } from "@/lib/insights/w1/offline";
import { OfflineBoot } from "./offline-boot";

/** Opening Sonara without a connection: nobody is known to be signed in, so nothing here may need the person. */
const { offline, answers } = vi.hoisted(() => ({ offline: { offlineSupport: vi.fn(), offlineUser: vi.fn(), loadOffline: vi.fn() }, answers: { readAnswers: vi.fn() } }));
vi.mock("next/navigation", () => ({ useRouter: () => ({ push: vi.fn(), replace: vi.fn() }), usePathname: () => "/insights", useSearchParams: () => new URLSearchParams() }));
vi.mock("@/lib/auth/auth-provider", () => ({
  useAuth: () => ({ user: undefined, preferences: null, features: null, applyPreferences: () => undefined }),
  useMeQuery: () => ({ data: undefined }),
  useCurrentUser: () => {
    throw new Error("useCurrentUser called without a signed-in user");
  },
}));
vi.mock("@/lib/offline/offline", async (original) => ({ ...(await original<typeof import("@/lib/offline/offline")>()), ...offline }));
vi.mock("@/lib/insights/w1/offline", async (original) => ({ ...(await original<typeof import("@/lib/insights/w1/offline")>()), ...answers }));

const at = Date.parse("2026-12-17T10:00:00Z");
const kept = (owner: string): SavedAnswer[] => [
  { id: "1", owner, key: insightsKeys.status, at, data: insightsStatus() },
  { id: "2", owner, key: listeningKeys.overview({ period: { preset: "last_30" }, compare: null, filters: null }), at, data: answer("overview") },
];
const music = { collections: [{ key: "liked", kind: "liked", id: null, name: "Liked Songs", artworkUrl: null, trackIds: [], savedAt: at, quality: "standard" }], tracks: new Map() };
const boot = () =>
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <ThemeProvider>
        <TooltipProvider>
          <OfflineBoot fallback={<p>Server unavailable</p>} onRetry={() => undefined} />
        </TooltipProvider>
      </ThemeProvider>
    </QueryClientProvider>,
  );

beforeEach(() => {
  offline.offlineSupport.mockReturnValue({ supported: true, reason: null });
  offline.offlineUser.mockResolvedValue({ id: "me", username: "me", display_name: "Me" });
  offline.loadOffline.mockResolvedValue({ collections: [], tracks: new Map() });
  answers.readAnswers.mockResolvedValue([]);
});

describe("opening Sonara without a connection", () => {
  it("has the saved music and the last numbers of Insights", async () => {
    offline.loadOffline.mockResolvedValue(music);
    answers.readAnswers.mockResolvedValue(kept("me"));
    boot();
    expect(await screen.findByRole("heading", { level: 1, name: "Offline music" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Play Liked Songs" })).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Your listening, as last seen" })).toBeInTheDocument();
  });

  it("opens for the numbers alone, but not for somebody else's", async () => {
    answers.readAnswers.mockResolvedValue(kept("me"));
    const { unmount } = boot();
    expect(await screen.findByTestId("last-numbers")).toBeInTheDocument();
    expect(screen.getByRole("heading", { level: 1, name: "Offline" })).toBeInTheDocument();
    unmount();
    answers.readAnswers.mockResolvedValue(kept("somebody"));
    boot();
    expect(await screen.findByText("Server unavailable")).toBeInTheDocument();
  });

  it("says that the server can't be reached when nothing was saved", async () => {
    boot();
    expect(await screen.findByText("Server unavailable")).toBeInTheDocument();
  });
});
