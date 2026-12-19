import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, it, vi } from "vitest";
import { keptOffline, serve, show } from "@/components/insights/sharing/test-server";
import RecentlyPlayedPage from "./page";

vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));
vi.mock("@/lib/auth/auth-provider", () => {
  const user = { id: "me", history_enabled: true, permissions: ["library.stream"] };
  return { useCurrentUser: () => user, useAuth: () => ({ user, features: {}, preferences: {} }) };
});
vi.mock("@/components/library/track-list", () => ({ TrackRow: ({ track }: { track: { title: string } }) => <div role="listitem">{track.title}</div> })); // its own tests

it("clearing the history also takes what this browser kept for reading without a connection", async () => {
  const { made, now } = serve({ "GET /me/history": { items: [{ played_at: "2026-12-18T10:00:00Z", track: { id: "t1", title: "Glass" } }], next_cursor: null } });
  const { client } = show(<RecentlyPlayedPage />);
  const offline = await keptOffline(client);
  await userEvent.click(await screen.findByRole("button", { name: "Clear history" }));
  expect(offline()).toBe(true);
  now({ "DELETE /me/history": () => undefined, "GET /me/history": { items: [], next_cursor: null } });
  await userEvent.click(screen.getByRole("button", { name: "Clear history" }));
  await waitFor(() => expect(offline()).toBe(false));
  expect(made("DELETE", "/me/history")).toHaveLength(1);
  expect(await screen.findByText("Nothing played yet")).toBeInTheDocument();
});
