import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "@/lib/api/errors";
import { BLEND_ID, blendAccess, blendDetail } from "@/lib/blend/fixtures";
import type { BlendGuests as Guests } from "@/lib/blend/guests";
import type { BlendDetail } from "@/lib/blend/types";
import { BlendGuests, durations } from "./manage";

const { api, update, toast } = vi.hoisted(() => ({
  api: { list: vi.fn(), createLink: vi.fn(), revokeLink: vi.fn(), remove: vi.fn() },
  update: vi.fn(),
  toast: { success: vi.fn(), error: vi.fn() },
}));
vi.mock("sonner", () => ({ toast }));
vi.mock("@/lib/blend/guests", async (original) => ({ ...(await original<typeof import("@/lib/blend/guests")>()), guestsApi: api }));
vi.mock("@/lib/blend/api", async (original) => {
  const actual = await original<typeof import("@/lib/blend/api")>();
  return { ...actual, blendsApi: { ...actual.blendsApi, update } };
});

const link = { id: "l1", created_at: "2026-12-16T10:00:00Z", expires_at: "2026-12-23T10:00:00Z", max_uses: 5, uses: 1 };
const guest = { member_id: "m1", name: "Gwen (guest)", color: 3, anonymous: false, joined_at: "2026-12-16T11:00:00Z", expires_at: "2026-12-23T10:00:00Z", last_seen_on: "2026-12-17", added_music: false };
const answer = (over: Partial<Guests> = {}): Guests => ({
  available: true, allow_guests: true, can_create: true, limits: { max_guests: 10, max_days: 30, default_hours: 168, max_open_links: 10 }, links: [link], guests: [guest], ...over,
});

function show(over: Partial<BlendDetail> = {}) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <BlendGuests blend={blendDetail({ allow_guests: true, guests_available: true, version: 7, ...over })} />
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  for (const fn of [...Object.values(api), update, ...Object.values(toast)]) fn.mockReset();
  api.list.mockResolvedValue(answer());
});

describe("managing guests", () => {
  it("shows nothing, and asks nothing, for people who may not make guest links", () => {
    const { container } = show({ access: blendAccess(["view", "vote"]) });
    expect(container).toBeEmptyDOMElement();
    expect(api.list).not.toHaveBeenCalled();
  });

  it("makes a link and shows it once, as an address of this website", async () => {
    api.createLink.mockResolvedValue({ link, path: "/blend-guest#secret-token" });
    show();
    await userEvent.click(await screen.findByRole("button", { name: "Make a guest link" }));
    expect(api.createLink).toHaveBeenCalledWith(BLEND_ID, { expires_in_hours: 168, max_uses: 1 });
    expect(await screen.findByLabelText("The new link")).toHaveValue(`${window.location.origin}/blend-guest#secret-token`);
    expect(screen.getByText(/it isn’t shown again/)).toBeInTheDocument();
    await waitFor(() => expect(api.list).toHaveBeenCalledTimes(2));
  });

  it("says why no link can be made", async () => {
    api.createLink.mockRejectedValue(new ApiError({ status: 409, code: "guests_disabled", message: "Guests are turned off on this server." }));
    show();
    await userEvent.click(await screen.findByRole("button", { name: "Make a guest link" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Guests are turned off on this server.");
  });

  it("offers durations up to the server's limit", () => {
    expect(durations({ max_guests: 10, max_days: 30, default_hours: 168, max_open_links: 10 })).toEqual([1, 6, 24, 72, 168, 336, 720]);
    expect(durations({ max_guests: 10, max_days: 5, default_hours: 120, max_open_links: 10 })).toEqual([1, 6, 24, 72, 120]);
  });

  it("lists links and guests, and takes them back after asking", async () => {
    api.remove.mockResolvedValue(undefined);
    api.revokeLink.mockResolvedValue(undefined);
    show();
    const guests = await screen.findByRole("list", { name: "Guests" });
    expect(guests).toHaveTextContent("Gwen (guest)");
    expect(guests).toHaveTextContent("last here Dec 17, 2026");
    expect(guests).toHaveTextContent("hasn’t entered any music yet");
    expect(screen.getByRole("list", { name: "Open guest links" })).toHaveTextContent("1 of 5 guests joined");
    await userEvent.click(within(guests).getByRole("button", { name: "Remove Gwen (guest)" }));
    const dialog = await screen.findByRole("alertdialog", { name: "Remove Gwen (guest)?" });
    expect(api.remove).not.toHaveBeenCalled();
    await userEvent.click(within(dialog).getByRole("button", { name: "Remove" }));
    expect(api.remove).toHaveBeenCalledWith(BLEND_ID, "m1");
    await waitFor(() => expect(screen.queryByRole("alertdialog")).toBeNull());
    await userEvent.click(screen.getByRole("button", { name: /Take back the link/ }));
    await userEvent.click(within(await screen.findByRole("alertdialog")).getByRole("button", { name: "Take back" }));
    expect(api.revokeLink).toHaveBeenCalledWith(BLEND_ID, "l1");
  });

  it("says nothing about what an anonymous guest did", async () => {
    api.list.mockResolvedValue(answer({ guests: [{ ...guest, name: "Participant", color: null, anonymous: true, joined_at: null, last_seen_on: null, added_music: null }] }));
    show();
    const guests = await screen.findByRole("list", { name: "Guests" });
    expect(guests).toHaveTextContent("Participant");
    expect(guests).not.toHaveTextContent(/joined|last here|entered/i);
  });

  it("stops taking guests only after saying that they are removed", async () => {
    update.mockResolvedValue(blendDetail());
    show();
    await userEvent.click(await screen.findByRole("button", { name: "Stop taking guests" }));
    const dialog = await screen.findByRole("alertdialog");
    expect(dialog).toHaveTextContent("everyone who is here as a guest is removed");
    await userEvent.click(within(dialog).getByRole("button", { name: "Stop and remove guests" }));
    expect(update).toHaveBeenCalledWith(BLEND_ID, { allow_guests: false, expected_version: 7 });
  });

  it("lets guests in where they are off, for people who can change the settings", async () => {
    api.list.mockResolvedValue(answer({ allow_guests: false, can_create: false, links: [], guests: [] }));
    update.mockResolvedValue(blendDetail());
    const { unmount } = show({ allow_guests: false });
    await userEvent.click(await screen.findByRole("button", { name: "Let guests in" }));
    expect(update).toHaveBeenCalledWith(BLEND_ID, { allow_guests: true, expected_version: 7 });
    unmount();
    show({ allow_guests: false, access: blendAccess(["view", "guest_links"]) });
    expect(await screen.findByText(/Someone who can change its settings/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Let guests in" })).toBeNull();
  });

  it("explains when the server or the kind of Blend doesn't allow guests", async () => {
    api.list.mockResolvedValue(answer({ available: false, can_create: false, links: [], guests: [] }));
    const { unmount } = show();
    expect(await screen.findByText(/turned off on this server/)).toBeInTheDocument();
    unmount();
    api.list.mockResolvedValue(answer({ allow_guests: false, can_create: false, links: [], guests: [] }));
    show({ type: "duo", allow_guests: false });
    expect(await screen.findByText(/A Duo is for two people/)).toBeInTheDocument();
  });
});
