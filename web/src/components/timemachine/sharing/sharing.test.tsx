import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import type { ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "@/lib/api/errors";
import { ALL_REDACTED, type SharePage, type SharePreview, type SharedView } from "@/lib/timemachine/shares";
import { ShareButton } from "./share-dialog";
import { SharedWithMeView } from "./shared-with-me";
import { SnapshotView } from "./snapshot-view";

const { shares, people, auth } = vi.hoisted(() => ({
  shares: { list: vi.fn(), preview: vi.fn(), create: vi.fn(), revoke: vi.fn(), received: vi.fn(), receivedOne: vi.fn() },
  people: vi.fn(),
  auth: { features: {} as Record<string, unknown>, permissions: ["library.stream", "playlists.create"] },
}));
vi.mock("next/navigation", () => ({ useRouter: () => ({ push: vi.fn(), replace: vi.fn() }), usePathname: () => "/time-machine" }));
vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));
vi.mock("@/lib/auth/auth-provider", () => ({
  useCurrentUser: () => ({ id: "me", permissions: auth.permissions }),
  useAuth: () => ({ user: { id: "me", permissions: auth.permissions }, features: auth.features }),
}));
vi.mock("@/lib/timemachine/shares", async (original) => {
  const actual = await original<typeof import("@/lib/timemachine/shares")>();
  return { ...actual, sharesApi: { ...actual.sharesApi, ...shares } };
});
vi.mock("@/lib/api/endpoints", async (original) => {
  const actual = await original<typeof import("@/lib/api/endpoints")>();
  return { ...actual, playlistsApi: { ...actual.playlistsApi, people } };
});

function wrap(node: ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={client}>{node}</QueryClientProvider>);
}

const memorySnapshot = {
  kind: "memory",
  title: "Summer in Lisbon",
  written_by: "owner",
  date: { precision: "month", text: "2017-06", label: "June 2017" },
  note: "Every night.",
  tags: [],
  refs: [
    { kind: "track", title: "Song", artist: "Band", available: true },
    { kind: "album", hidden: true, label: "An album you can't access" },
  ],
};

const page = (allow: boolean, items: SharePage["items"] = []): SharePage => ({ items, next_cursor: null, allow_sharing: allow });
const preview = (snapshot: Record<string, unknown>): SharePreview => ({ subject_kind: "memory", subject_id: "m1", title: "Summer in Lisbon", redactions: ALL_REDACTED, snapshot, bytes: 2048 });

beforeEach(() => {
  for (const fn of Object.values(shares)) fn.mockReset();
  people.mockReset();
  auth.features = {};
  auth.permissions = ["library.stream", "playlists.create"];
});

describe("SnapshotView", () => {
  it("shows what recipients see, saying who wrote it and what they can't access", () => {
    render(<SnapshotView snapshot={memorySnapshot} title="x" owner="Alex" hidden={1} />);
    expect(screen.getByRole("heading", { name: "Summer in Lisbon" })).toBeInTheDocument();
    expect(screen.getByText(/Alex/)).toBeInTheDocument();
    expect(screen.getByText("Every night.")).toBeInTheDocument();
    expect(screen.getAllByTestId("snapshot-row").map((r) => r.textContent)).toEqual(["SongBand", "An album you can't access"]);
  });
});

describe("ShareButton", () => {
  it("isn't offered to demo guests, and doesn't ask the server", async () => {
    auth.features = { demo: { guest: true, restricted: { public_sharing: true } } };
    wrap(<ShareButton subject={{ kind: "memory", id: "m1" }} name="Summer" />);
    await new Promise((r) => setTimeout(r, 20));
    expect(screen.queryByTestId("timemachine-share")).toBeNull();
    expect(shares.list).not.toHaveBeenCalled();
  });

  it("isn't offered while sharing is off on this server", async () => {
    shares.list.mockResolvedValue(page(false));
    wrap(<ShareButton subject={{ kind: "memory", id: "m1" }} name="Summer" />);
    await waitFor(() => expect(shares.list).toHaveBeenCalled());
    await new Promise((r) => setTimeout(r, 20));
    expect(screen.queryByTestId("timemachine-share")).toBeNull();
  });

  it("previews with everything left out, shares with a person and lists who has it", async () => {
    shares.list.mockResolvedValue(page(true));
    shares.preview.mockImplementation(async (_s, redactions) => preview(redactions.notes ? { ...memorySnapshot, note: null } : memorySnapshot));
    shares.create.mockResolvedValue({ items: [{ id: "s1" }] });
    people.mockResolvedValue({ items: [{ id: "me", username: "me", display_name: "Me" }, { id: "u2", username: "alex", display_name: "Alex" }] });
    wrap(<ShareButton subject={{ kind: "memory", id: "m1" }} name="Summer in Lisbon" />);
    fireEvent.click(await screen.findByTestId("timemachine-share"));

    const dialog = await screen.findByTestId("timemachine-share-dialog");
    const view = await within(dialog).findByTestId("snapshot-view");
    expect(within(view).queryByText("Every night.")).toBeNull();
    expect(shares.preview).toHaveBeenLastCalledWith({ kind: "memory", id: "m1" }, expect.objectContaining({ notes: true, durations: true }), null);
    expect(within(dialog).getByText("2 KB")).toBeInTheDocument();

    fireEvent.click(within(dialog).getByTestId("timemachine-redact-notes"));
    expect(await within(dialog).findByText("Every night.")).toBeInTheDocument();
    expect(shares.preview).toHaveBeenLastCalledWith({ kind: "memory", id: "m1" }, expect.objectContaining({ notes: false }), null);

    const submit = within(dialog).getByTestId("timemachine-share-submit");
    expect(submit).toBeDisabled();
    fireEvent.change(within(dialog).getByTestId("timemachine-share-search"), { target: { value: "al" } });
    const found = await within(dialog).findAllByTestId("timemachine-share-person");
    expect(found.map((b) => b.textContent)).toEqual(["Alex@alex"]);
    fireEvent.click(found[0]);
    expect(within(dialog).getByRole("list", { name: "Will be shared with" })).toHaveTextContent("Alex");
    await waitFor(() => expect(submit).toBeEnabled());
    fireEvent.click(submit);
    await waitFor(() => expect(shares.create).toHaveBeenCalledWith({ kind: "memory", id: "m1" }, expect.objectContaining({ notes: false }), [{ user_id: "u2" }], null));
  });

  it("stops sharing with someone who already has it", async () => {
    const existing = { id: "s9", subject_kind: "memory" as const, subject_id: "m1", title: "Summer", recipient: { kind: "user" as const, user_id: "u2", role: null, name: "Alex" }, redactions: ALL_REDACTED, created_at: "2026-12-01T10:00:00Z", revoked_at: null, active: true };
    shares.list.mockImplementation(async (params: { subject?: unknown }) => page(true, params.subject ? [existing] : []));
    shares.preview.mockResolvedValue(preview(memorySnapshot));
    shares.revoke.mockResolvedValue(undefined);
    wrap(<ShareButton subject={{ kind: "memory", id: "m1" }} name="Summer" />);
    fireEvent.click(await screen.findByTestId("timemachine-share"));
    fireEvent.click(await screen.findByRole("button", { name: "Stop sharing with Alex" }));
    await waitFor(() => expect(shares.revoke).toHaveBeenCalledWith("s9"));
  });
});

describe("SharedWithMeView", () => {
  const view: SharedView = {
    id: "s1",
    subject_kind: "memory",
    title: "Summer in Lisbon",
    owner: { id: "u1", name: "Sam" },
    created_at: "2026-12-01T10:00:00Z",
    redactions: { ...ALL_REDACTED, notes: false },
    snapshot: memorySnapshot,
    hidden: 1,
  };

  it("shows who shared it, what they left out and the copy", async () => {
    shares.receivedOne.mockResolvedValue(view);
    wrap(<SharedWithMeView id="s1" />);
    const shown = await screen.findByTestId("timemachine-shared-view");
    expect(shown).toHaveTextContent("Shared with you by Sam");
    expect(shown).toHaveTextContent(/Left out by Sam: exact dates and times, life chapter names/);
    expect(shown).not.toHaveTextContent(/your notes/);
    expect(within(shown).getByText("Every night.")).toBeInTheDocument();
  });

  it("says when a share is no longer available", async () => {
    shares.receivedOne.mockRejectedValue(new ApiError({ status: 404, code: "not_found", message: "Not found" }));
    wrap(<SharedWithMeView id="gone" />);
    expect(await screen.findByText("This share isn’t available")).toBeInTheDocument();
  });
});
