import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import type { ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { FieldHistoryEntry, HistoryChangeSet, MetadataRestoreResult } from "@/lib/vault/revisions";
import { MetadataHistoryRestore, restoreMessage } from "./metadata-restore";
import { BIN_IDS, binFake, conflict } from "./recycle-fixtures";

let permissions: string[] = ["metadata.edit", "vault.use", "vault.restore"];
let features: unknown = null;
const refresh = vi.fn();

vi.mock("next/navigation", () => ({ useRouter: () => ({ push: vi.fn(), replace: vi.fn() }), useSearchParams: () => new URLSearchParams(), usePathname: () => "/tracks/t1", useParams: () => ({}) }));
vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn(), message: vi.fn() } }));
vi.mock("@/lib/auth/auth-provider", () => ({ useCurrentUser: () => ({ id: BIN_IDS.me, permissions }), useAuth: () => ({ user: { id: BIN_IDS.me, permissions }, features }) }));
vi.mock("@/components/metadata/genre-picker", () => ({ useGenres: () => ({ data: { items: [] } }) }));
vi.mock("@/components/metadata/use-metadata-actions", () => ({ useRefreshCatalog: () => refresh }));
vi.mock("@/lib/api/client", async (original) => {
  const actual = await original<typeof import("@/lib/api/client")>();
  const { binClient } = await import("./recycle-fixtures");
  return { ...actual, ...binClient() };
});

const TRACK = "0193a2b4-0000-7000-8000-0000000000b1";

const change: HistoryChangeSet = {
  id: "c1", actor: { id: BIN_IDS.me, username: "zoey" }, source: "user", action: "edit", entity_type: "track", entity_count: 1, summary: "Edited 2 fields",
  undoable: true, undone_at: null, reverts_id: null, created_at: "2026-12-01T10:00:00Z", operation_id: null, restored_from_id: null,
};

function entry(over: Partial<FieldHistoryEntry> = {}): FieldHistoryEntry {
  return {
    id: "e1", entity_type: "track", entity_id: TRACK, field: "title", old_value: "Old title", new_value: "New title", old_locked: false, new_locked: true,
    created_at: "2026-12-01T10:00:00Z", restorable: true, change_set: change,
    ...over,
  };
}

function result(over: Partial<MetadataRestoreResult> = {}): MetadataRestoreResult {
  return { change_set: { ...change, id: "c9", action: "restore", summary: "Restore: Edited 2 fields" }, restored: [{ entry_id: "e1", field: "title" }], unchanged: [], skipped: [], notes: [], ...over };
}

const later = { entry_id: "e1", entity_type: "track", entity_id: TRACK, field: "title", change_set_id: "c2", history_id: "h2", actor_id: "sam", action: "edit", summary: "Edit: title", created_at: "2026-12-02T10:00:00Z" };

function wrap(children: ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
  return render(<QueryClientProvider client={client}>{children}</QueryClientProvider>);
}

function answer(items: FieldHistoryEntry[]) {
  binFake.on("GET", "/metadata/history", { items, next_cursor: null });
}

describe("MetadataHistoryRestore", () => {
  beforeEach(() => {
    binFake.reset();
    refresh.mockClear();
    permissions = ["metadata.edit", "vault.use", "vault.restore"];
    features = null;
  });

  it("needs metadata.edit and vault.restore, and isn't for demo guests", () => {
    permissions = ["vault.restore"];
    const none = wrap(<MetadataHistoryRestore entityId={TRACK} />);
    expect(none.container.textContent).toBe("");
    none.unmount();
    permissions = ["metadata.edit", "vault.use"];
    const missing = wrap(<MetadataHistoryRestore entityId={TRACK} />);
    expect(screen.getByText(/needs the vault.restore permission/)).toBeTruthy();
    missing.unmount();
    permissions = ["metadata.edit", "vault.use", "vault.restore"];
    features = { demo: { guest: true, restricted: { vault: true } } };
    wrap(<MetadataHistoryRestore entityId={TRACK} />);
    expect(screen.getByText(/isn’t available in the demo/)).toBeTruthy();
    expect(binFake.calls).toHaveLength(0);
  });

  it("lists field history under its change, and says when there is none", async () => {
    answer([entry(), entry({ id: "e2", field: "lyrics", old_value: { status: "none" }, new_value: { status: "found", synced: true, plain: "la", language: "en" } }), entry({ id: "e3", field: "artwork_hash", restorable: false })]);
    const view = wrap(<MetadataHistoryRestore entityId={TRACK} />);
    const group = await screen.findByTestId("metadata-history-change");
    expect(group.textContent).toContain("Edited 2 fields");
    expect(group.textContent).toContain("@zoey");
    const rows = within(group).getAllByTestId("metadata-history-entry");
    expect(rows).toHaveLength(3);
    expect(rows[0].textContent).toContain("Old title");
    expect(rows[1].textContent).toContain("Lyrics");
    expect(rows[1].textContent).toContain("Synced lyrics (en)");
    expect(rows[2].textContent).toContain("can’t be restored on its own");
    expect(binFake.sent("GET", "/metadata/history")[0].query).toMatchObject({ entity_type: "track", entity_id: TRACK });
    view.unmount();
    answer([]);
    wrap(<MetadataHistoryRestore entityId={TRACK} />);
    expect(await screen.findByText("No field history yet")).toBeTruthy();
  });

  it("restores one field, and asks before overwriting a later change", async () => {
    answer([entry()]);
    let attempts = 0;
    binFake.on("POST", "/metadata/history/e1/restore", (body: unknown) => {
      attempts += 1;
      if ((body as { on_conflict: string }).on_conflict === "refuse") throw conflict("Someone changed these fields since.", { reason: "restore_conflict", conflicts: [later] });
      return result();
    });
    wrap(<MetadataHistoryRestore entityId={TRACK} />);
    fireEvent.click(await screen.findByRole("button", { name: "Restore the earlier value of Title" }));
    const conflicts = await screen.findByTestId("metadata-restore-conflicts");
    expect(conflicts.textContent).toContain("Title was changed again by someone");
    expect(conflicts.textContent).toContain("Edit: title");
    expect(refresh).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "Restore anyway" }));
    const status = await screen.findByTestId("metadata-restore-result");
    expect(status.textContent).toContain("Restored 1 field. It’s locked now");
    expect(binFake.sent("POST", "/metadata/history/e1/restore").map((c) => c.body)).toEqual([
      { value: "old", on_conflict: "refuse" },
      { value: "old", on_conflict: "overwrite" },
    ]);
    expect(attempts).toBe(2);
    expect(refresh).toHaveBeenCalledTimes(1);
    expect(screen.queryByTestId("metadata-restore-conflicts")).toBeNull();
  });

  it("puts a lock back, and restores the value a change made", async () => {
    answer([entry({ id: "e4", field: "album", old_value: "A", new_value: "A", old_locked: true, new_locked: false }), entry({ id: "e5", field: "year", old_value: 1999, new_value: 2001 })]);
    binFake.on("POST", "/metadata/history/e4/restore", result({ restored: [{ entry_id: "e4", field: "album" }] }));
    binFake.on("POST", "/metadata/history/e5/restore", result({ change_set: null, restored: [], unchanged: [{ entry_id: "e5", field: "year" }] }));
    wrap(<MetadataHistoryRestore entityId={TRACK} />);
    const rows = await screen.findAllByTestId("metadata-history-entry");
    expect(rows[0].textContent).toContain("Unlocked (the value didn’t change)");
    fireEvent.click(within(rows[0]).getByRole("button", { name: "Put the lock back as it was for Album" }));
    await waitFor(() => expect(binFake.sent("POST", "/metadata/history/e4/restore")[0]?.body).toEqual({ value: "old", on_conflict: "refuse" }));
    fireEvent.click(within(rows[1]).getByRole("button", { name: "Restore this change’s value of Year" }));
    await waitFor(() => expect(binFake.sent("POST", "/metadata/history/e5/restore")[0]?.body).toEqual({ value: "new", on_conflict: "refuse" }));
    expect((await screen.findByTestId("metadata-restore-result")).textContent).toContain("Nothing changed. 1 field already had that value.");
  });

  it("restores chosen fields of a change, skipping later changes on request", async () => {
    answer([entry()]);
    binFake.on("GET", "/metadata/changes/c1", {
      ...change,
      entries: [
        { id: "e1", entity_type: "track", entity_id: TRACK, field: "title", old_value: "Old title", new_value: "New title", old_locked: false, new_locked: true, created_at: "2026-12-01T10:00:00Z", restorable: true },
        { id: "e6", entity_type: "track", entity_id: TRACK, field: "year", old_value: 1999, new_value: 2001, old_locked: false, new_locked: true, created_at: "2026-12-01T10:00:00Z", restorable: true },
        { id: "e7", entity_type: "track", entity_id: TRACK, field: "artwork_hash", old_value: "x", new_value: "y", old_locked: null, new_locked: null, created_at: "2026-12-01T10:00:00Z", restorable: false },
      ],
    });
    binFake.on("POST", "/metadata/changes/c1/restore", (body: unknown) => {
      const sent = body as { on_conflict: string };
      if (sent.on_conflict === "refuse") throw conflict("Someone changed these fields since.", { reason: "restore_conflict", conflicts: [later] });
      return result({ restored: [{ entry_id: "e6", field: "year" }], skipped: [later] });
    });
    wrap(<MetadataHistoryRestore entityId={TRACK} />);
    fireEvent.click(await screen.findByRole("button", { name: "Restore fields… of “Edited 2 fields”" }));
    const dialog = await screen.findByTestId("metadata-change-restore");
    const rows = await within(dialog).findAllByTestId("metadata-change-entry");
    expect(rows).toHaveLength(3);
    expect(within(rows[2]).getByRole("checkbox").hasAttribute("disabled")).toBe(true);
    fireEvent.click(within(dialog).getByRole("radio", { name: "The values this change made" }));
    expect(within(dialog).getByRole("button", { name: /Restore 2 fields/ })).toBeTruthy();
    fireEvent.click(within(dialog).getByRole("button", { name: /Restore 2 fields/ }));
    expect(await within(dialog).findByTestId("metadata-restore-conflicts")).toBeTruthy();
    fireEvent.click(within(dialog).getByRole("button", { name: "Skip the fields changed since" }));
    await waitFor(() => expect(screen.queryByTestId("metadata-change-restore")).toBeNull());
    expect(binFake.sent("POST", "/metadata/changes/c1/restore").map((c) => c.body)).toEqual([
      { value: "new", on_conflict: "refuse", entry_ids: ["e1", "e6"] },
      { value: "new", on_conflict: "skip", entry_ids: ["e1", "e6"] },
    ]);
    expect((await screen.findByTestId("metadata-restore-result")).textContent).toContain("1 field changed since was skipped.");
    expect(refresh).toHaveBeenCalled();
  });

  it("words results plainly", () => {
    expect(restoreMessage(result({ restored: [{ entry_id: "a", field: "title" }, { entry_id: "b", field: "year" }] })).title).toBe("Restored 2 fields. They’re locked now, so scans and matches keep them.");
    expect(restoreMessage(result({ restored: [], change_set: null, notes: ["A track of this change no longer exists."] }))).toEqual({ title: "Nothing changed", description: "A track of this change no longer exists." });
  });
});
