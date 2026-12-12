import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import type { ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { Revision, RevisionCompare, RevisionRestoreResult } from "@/lib/vault/revisions";
import { RevisionList } from "./revision-list";
import { BIN_IDS, binFake, conflict } from "./recycle-fixtures";

let permissions: string[] = ["vault.use"];

vi.mock("next/navigation", () => ({ useRouter: () => ({ push: vi.fn(), replace: vi.fn() }), useSearchParams: () => new URLSearchParams(), usePathname: () => "/vault/revisions", useParams: () => ({}) }));
vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn(), message: vi.fn() } }));
vi.mock("@/lib/auth/auth-provider", () => ({ useCurrentUser: () => ({ id: BIN_IDS.me, permissions }), useAuth: () => ({ user: { id: BIN_IDS.me, permissions }, features: null }) }));
vi.mock("@/lib/api/client", async (original) => {
  const actual = await original<typeof import("@/lib/api/client")>();
  const { binClient } = await import("./recycle-fixtures");
  return { ...actual, ...binClient() };
});

const PLAYLIST = "0193a2b4-0000-7000-8000-0000000000f1";

function revision(over: Partial<Revision> = {}): Revision {
  return {
    id: "rev-3", entity_type: "playlist", entity_id: PLAYLIST, number: 3, name: "Road trip", summary: "Before 2 tracks were removed", source: "user",
    actor_id: BIN_IDS.me, owner_id: BIN_IDS.me, operation_id: null, significant: false, created_at: "2026-12-01T10:00:00Z", details: { entries: 12, visibility: "private" },
    ...over,
  };
}

function compareAnswer(over: Partial<RevisionCompare> = {}): RevisionCompare {
  return {
    a: revision(), b: null, current: true,
    fields: [{ field: "name", before: "Road trip", after: "Road trip 2" }, { field: "api_password", before: "x", after: "y" }],
    members: { added: [{ user_id: "u2", role: "viewer" }], removed: [], changed: [] },
    entries: { before: 12, after: 10, added_count: 0, removed_count: 2, moved: 1, added: [], removed: [{ id: "e1", track_id: "t1", title: "Alpha", artist: "A" }, { id: "e2", track_id: "t2", title: "Bravo", artist: null }], truncated: false },
    ...over,
  };
}

function restoreAnswer(over: Partial<RevisionRestoreResult> = {}): RevisionRestoreResult {
  return {
    revision: revision(), mode: "entries", undo_revision_id: "rev-4", entity_type: "playlist", entity_id: PLAYLIST, notes: ["Some members are gone, so they’re left out."],
    playlist_id: PLAYLIST, restored: 1, already_present: 0, unavailable_count: 1,
    unavailable: [{ entry_id: "e2", track_id: "t2", title: "Bravo", artist: null, external_recording_id: null, reason: "missing" }],
    ...over,
  };
}

function wrap(children: ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
  return render(<QueryClientProvider client={client}>{children}</QueryClientProvider>);
}

function answer(items: Revision[] = [revision()]) {
  binFake.on("GET", "/vault/revisions", { items, next_cursor: null });
}

describe("RevisionList", () => {
  beforeEach(() => {
    binFake.reset();
    permissions = ["vault.use"];
  });

  it("lists revisions with their number, name, summary, source and details", async () => {
    answer([revision({ significant: true }), revision({ id: "rev-2", number: 2, source: "migration", actor_id: null, entity_type: "quality_profile", name: "Lossless", summary: "Before it was changed", details: { scope: "personal" } })]);
    wrap(<RevisionList showEntity />);
    const rows = await screen.findAllByTestId("vault-revision");
    expect(rows).toHaveLength(2);
    expect(within(rows[0]).getByText("Road trip")).toBeTruthy();
    expect(within(rows[0]).getByText("Revision 3")).toBeTruthy();
    expect(within(rows[0]).getByText("Significant")).toBeTruthy();
    expect(within(rows[0]).getByText("Before 2 tracks were removed")).toBeTruthy();
    expect(within(rows[0]).getByText(/An edit by you/)).toBeTruthy();
    expect(within(rows[0]).getByText(/12 tracks · Only the owner/)).toBeTruthy();
    expect(within(rows[1]).getByText("Quality profile")).toBeTruthy();
    expect(within(rows[1]).getByText(/A migration/)).toBeTruthy();
    expect(within(rows[1]).queryByText("Significant")).toBeNull();
    expect(within(rows[0]).getByRole("button", { name: "Compare revision 3 of Road trip" })).toBeTruthy();
  });

  it("asks for one item's revisions", async () => {
    answer();
    wrap(<RevisionList entityType="playlist" entityId={PLAYLIST} />);
    await screen.findByTestId("vault-revision");
    expect(binFake.sent("GET", "/vault/revisions")[0].query).toMatchObject({ entity_type: "playlist", entity_id: PLAYLIST });
  });

  it("says when there are none, and when loading fails", async () => {
    answer([]);
    const view = wrap(<RevisionList emptyText="Earlier states of this playlist appear here after it changes." />);
    expect(await screen.findByText("No revisions yet")).toBeTruthy();
    expect(screen.getByText("Earlier states of this playlist appear here after it changes.")).toBeTruthy();
    view.unmount();
    binFake.on("GET", "/vault/revisions", () => {
      throw conflict("The database is busy.");
    });
    wrap(<RevisionList />);
    expect(await screen.findByText("Couldn’t load the revisions")).toBeTruthy();
  });

  it("compares a revision with now, keeping secrets hidden", async () => {
    answer();
    binFake.on("GET", "/vault/revisions/compare", compareAnswer());
    wrap(<RevisionList />);
    fireEvent.click(await screen.findByRole("button", { name: /Compare revision 3/ }));
    const dialog = await screen.findByTestId("vault-compare-dialog");
    await within(dialog).findByTestId("vault-compare");
    const fields = within(dialog).getAllByTestId("vault-compare-field");
    expect(fields[0].textContent).toContain("Revision 3: Road trip");
    expect(fields[0].textContent).toContain("Now: Road trip 2");
    expect(fields[1].textContent).toContain("Changed (the value isn’t shown)");
    expect(fields[1].textContent).not.toContain("x");
    expect(within(dialog).getByTestId("vault-compare-members").textContent).toContain("1 person added");
    expect(within(dialog).getByTestId("vault-compare-entries").textContent).toContain("2 removed, 1 moved");
    expect(within(dialog).getByTestId("vault-compare-removed").textContent).toContain("Alpha — A");
    expect(binFake.sent("GET", "/vault/revisions/compare")[0].query).toEqual({ a: "rev-3", b: undefined });
  });

  it("explains when the item is gone and can't be compared with now", async () => {
    answer();
    binFake.on("GET", "/vault/revisions/compare", () => {
      throw conflict("This item no longer exists.", { reason: "entity_deleted" });
    });
    wrap(<RevisionList />);
    fireEvent.click(await screen.findByRole("button", { name: /Compare revision 3/ }));
    expect(await screen.findByText("This playlist no longer exists")).toBeTruthy();
    expect(screen.getByRole("link", { name: "Open the recycle bin" }).getAttribute("href")).toBe("/vault/recycle-bin");
  });

  it("puts back chosen tracks, shows what happened and undoes it", async () => {
    answer();
    binFake.on("GET", "/vault/revisions/compare", compareAnswer());
    binFake.on("POST", "/vault/revisions/rev-3/restore", restoreAnswer());
    binFake.on("POST", "/vault/revisions/rev-4/restore", restoreAnswer({ revision: revision({ id: "rev-4", number: 4 }), mode: "replace", undo_revision_id: "rev-5", unavailable: [], unavailable_count: 0, notes: [] }));
    const onRestored = vi.fn();
    wrap(<RevisionList entityType="playlist" entityId={PLAYLIST} onRestored={onRestored} />);
    fireEvent.click(await screen.findByRole("button", { name: /Restore… revision 3/ }));
    const dialog = await screen.findByTestId("vault-revision-restore");
    expect(within(dialog).getByRole("radio", { name: "Put back missing tracks" }).getAttribute("aria-checked")).toBe("true");
    expect(within(dialog).getByText(/so you can undo this restore/)).toBeTruthy();
    fireEvent.click(within(dialog).getByRole("checkbox", { name: "Choose which tracks to put back" }));
    const missing = await within(dialog).findByTestId("vault-revision-missing");
    fireEvent.click(within(missing).getByRole("checkbox", { name: "Bravo" }));
    fireEvent.click(within(dialog).getByRole("button", { name: /Restore revision 3/ }));

    const result = await within(dialog).findByTestId("vault-revision-result");
    expect(binFake.sent("POST", "/vault/revisions/rev-3/restore")[0].body).toEqual({ mode: "entries", entry_ids: ["e1"] });
    expect(result.textContent).toContain("1 track was put back.");
    expect(within(result).getByTestId("vault-revision-unavailable").textContent).toContain("Bravo — The recording was deleted");
    expect(result.textContent).toContain("Some members are gone");
    expect(onRestored).toHaveBeenCalledTimes(1);

    fireEvent.click(within(result).getByRole("button", { name: /Undo this restore/ }));
    await waitFor(() => expect(binFake.sent("POST", "/vault/revisions/rev-4/restore")).toHaveLength(1));
    expect(binFake.sent("POST", "/vault/revisions/rev-4/restore")[0].body).toEqual({ mode: "replace", entry_ids: [] });
    await waitFor(() => expect(onRestored).toHaveBeenCalledTimes(2));
  });

  it("offers the recycle bin or a copy when the playlist is gone", async () => {
    answer();
    binFake.on("POST", "/vault/revisions/rev-3/restore", (body: unknown) => {
      if ((body as { mode: string }).mode === "duplicate") {
        return restoreAnswer({ mode: "duplicate", undo_revision_id: null, playlist_id: "new-playlist", entity_id: "new-playlist", restored: 12, unavailable: [], unavailable_count: 0, notes: ["The copy is private and shared with nobody."] });
      }
      throw conflict("This item no longer exists.", { reason: "entity_deleted" });
    });
    wrap(<RevisionList />);
    fireEvent.click(await screen.findByRole("button", { name: /Restore… revision 3/ }));
    const dialog = await screen.findByTestId("vault-revision-restore");
    fireEvent.click(within(dialog).getByRole("button", { name: /Restore revision 3/ }));
    expect(await within(dialog).findByText("This playlist no longer exists")).toBeTruthy();
    expect(within(dialog).getByRole("link", { name: "Open the recycle bin" })).toBeTruthy();
    fireEvent.click(within(dialog).getByRole("button", { name: "Make a new playlist from it instead" }));
    const result = await within(dialog).findByTestId("vault-revision-result");
    expect(result.textContent).toContain("A new private playlist was made from revision 3.");
    expect(within(result).getByRole("link", { name: "Open the copy" }).getAttribute("href")).toBe("/playlists/new-playlist");
    expect(within(result).queryByRole("button", { name: /Undo this restore/ })).toBeNull();
  });

  it("explains an owner whose account is gone, and other refusals", async () => {
    answer([revision(), revision({ id: "rev-9", number: 9, entity_type: "storage_rule", name: "Move old files", entity_id: "rule-1", details: {} })]);
    binFake.on("POST", "/vault/revisions/rev-3/restore", () => {
      throw conflict("The playlist's owner no longer has an active account.", { reason: "owner_gone" });
    });
    binFake.on("POST", "/vault/revisions/rev-9/restore", () => {
      throw conflict("This rule's location no longer exists.");
    });
    wrap(<RevisionList />);
    fireEvent.click(await screen.findByRole("button", { name: /Restore… revision 3/ }));
    let dialog = await screen.findByTestId("vault-revision-restore");
    fireEvent.click(within(dialog).getByRole("button", { name: /Restore revision 3/ }));
    expect(await within(dialog).findByText("Its owner’s account is gone")).toBeTruthy();
    fireEvent.click(within(dialog).getByRole("button", { name: "Cancel" }));
    await waitFor(() => expect(screen.queryByTestId("vault-revision-restore")).toBeNull());

    fireEvent.click(screen.getByRole("button", { name: /Restore… revision 9/ }));
    dialog = await screen.findByTestId("vault-revision-restore");
    // one mode: explained, no choice
    expect(within(dialog).queryByRole("radio")).toBeNull();
    expect(within(dialog).getByText(/comes back turned off/)).toBeTruthy();
    fireEvent.click(within(dialog).getByRole("button", { name: /Restore revision 9/ }));
    expect(await within(dialog).findByText("Couldn’t restore it")).toBeTruthy();
    expect(within(dialog).getByText("This rule's location no longer exists.")).toBeTruthy();
  });
});
