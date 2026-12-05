import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { Engine } from "./engine";

const { calls, group, permissions } = vi.hoisted(() => ({
  calls: [] as { method: string; path: string; body?: unknown }[],
  group: { current: {} as Record<string, unknown> },
  permissions: { current: [] as string[] },
}));

vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));
vi.mock("@/lib/auth/auth-provider", () => ({ useCurrentUser: () => ({ id: "me", permissions: permissions.current }) }));
vi.mock("@/lib/api/client", () => ({
  api: {
    get: (path: string) => {
      calls.push({ method: "get", path });
      if (path === "/settings/watch") return Promise.resolve(group.current);
      if (path === "/watch/providers")
        return Promise.resolve({
          items: [
            { provider: "musicbrainz", name: "MusicBrainz" },
            { provider: "deezer", name: "Deezer" },
            { provider: "listenbrainz", name: "ListenBrainz" },
          ],
        });
      return Promise.reject(new Error(`unexpected ${path}`));
    },
    put: (path: string, body: unknown) => {
      calls.push({ method: "put", path, body });
      return Promise.resolve(body);
    },
  },
}));

function wrap(ui: ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
  return render(<QueryClientProvider client={client}>{ui}</QueryClientProvider>);
}

beforeEach(() => {
  calls.length = 0;
  permissions.current = ["acquisition.manage"];
  group.current = { batch_detection: true, batch_detection_days: 30, provider_requests_per_day: { musicbrainz: 2000, listenbrainz: 24 }, interval_due_hours: 4, interval_near_hours: 24, interval_far_hours: 168, interval_inactive_hours: 336, radar_size: 50 };
});

describe("Watch settings: the monitoring engine for managers", () => {
  it("edits the engine's keys and saves them into the group as it is on the server then", async () => {
    const user = userEvent.setup();
    const Part = Engine.Component;
    wrap(<Part canManageServer />);
    const form = await screen.findByTestId("watch-engine-server");
    // Every provider the server knows has a row; one without a cap of its own is empty.
    expect(within(form).getByRole("textbox", { name: /MusicBrainz/ })).toHaveValue("2000");
    expect(within(form).getByRole("textbox", { name: /Deezer/ })).toHaveValue("");
    const save = within(form).getByRole("button", { name: "Save engine settings" });
    expect(save).toBeDisabled();

    // The intervals stay in order.
    const near = within(form).getByRole("textbox", { name: "With a release coming soon" });
    await user.clear(near);
    await user.type(near, "2");
    await user.click(save);
    expect(within(form).getByText("Can’t be shorter than the interval around a release date.")).toBeInTheDocument();
    expect(calls.some((c) => c.method === "put")).toBe(false);
    await user.clear(near);
    await user.type(near, "12");

    await user.click(within(form).getByRole("switch", { name: "Look for new releases in one daily request" }));
    await user.type(within(form).getByRole("textbox", { name: /Deezer/ }), "500");
    await user.clear(within(form).getByRole("textbox", { name: /MusicBrainz/ }));
    const follows = within(form).getByRole("textbox", { name: "Followed artists per person" });
    await user.clear(follows);
    await user.type(follows, "40");
    // Another section saved meanwhile: the engine's save keeps it.
    group.current = { ...group.current, radar_size: 80 };
    await user.click(save);
    await waitFor(() => expect(calls.filter((c) => c.method === "put")).toHaveLength(1));
    const put = calls.find((c) => c.method === "put");
    expect(put?.path).toBe("/settings/watch");
    expect(put?.body).toMatchObject({
      radar_size: 80,
      batch_detection: false,
      interval_near_hours: 12,
      max_followed_artists_per_user: 40,
      provider_requests_per_day: { deezer: 500, listenbrainz: 24 },
    });
  });

  it("isn't shown to people who don't manage the server", async () => {
    permissions.current = ["collections.use"];
    const Part = Engine.Component;
    wrap(<Part canManageServer={false} />);
    await waitFor(() => expect(screen.queryByTestId("watch-engine-server")).not.toBeInTheDocument());
    expect(calls.some((c) => c.path === "/settings/watch")).toBe(false);
  });
});
