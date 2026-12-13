import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import type { ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { toast } from "sonner";
import { RecycleBin } from "./recycle-bin";
import { BIN_IDS, binDetail, binEntry, binFake, conflict, privacy, retention } from "./recycle-fixtures";

let permissions: string[] = ["vault.use"];
let features: unknown = undefined;

vi.mock("next/navigation", () => ({ useRouter: () => ({ push: vi.fn(), replace: vi.fn() }), useSearchParams: () => new URLSearchParams(), usePathname: () => "/vault/recycle-bin", useParams: () => ({}) }));
vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn(), message: vi.fn() } }));
vi.mock("@/lib/auth/auth-provider", () => ({ useCurrentUser: () => ({ id: BIN_IDS.me, permissions }), useAuth: () => ({ user: { id: BIN_IDS.me, permissions }, features }) }));
vi.mock("@/lib/api/client", async (original) => {
  const actual = await original<typeof import("@/lib/api/client")>();
  const { binClient } = await import("./recycle-fixtures");
  return { ...actual, ...binClient() };
});

function wrap(children: ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
  return render(<QueryClientProvider client={client}>{children}</QueryClientProvider>);
}

function answer(items = [binEntry()]) {
  binFake.on("GET", "/vault/recycle-bin", { items, next_cursor: null });
  binFake.on("GET", "/vault/recycle-bin/retention", retention());
  binFake.on("GET", "/vault/privacy", privacy());
  binFake.on("GET", "/vault/deletion-records", { items: [], next_cursor: null });
}

describe("RecycleBin", () => {
  beforeEach(() => {
    binFake.reset();
    vi.mocked(toast.success).mockClear();
    permissions = ["vault.use"];
    features = undefined;
  });

  it("lists entries with who deleted them, when they leave and what they hold", async () => {
    answer([binEntry({ entity_type: "album", label: "Blue — Joni", owner_id: null, personal: false, children: { trashed: 10 }, files: 10, held_files: 4 })]);
    permissions = ["vault.use", "vault.restore"];
    wrap(<RecycleBin />);
    const row = await screen.findByTestId("vault-bin-entry");
    expect(within(row).getByText("Blue — Joni")).toBeTruthy();
    expect(within(row).getByText("Album")).toBeTruthy();
    expect(within(row).getByText(/Deleted by you/)).toBeTruthy();
    expect(within(row).getByText(/10 recordings in the bin · 10 files, 4 held in the recycle bin folder/)).toBeTruthy();
    expect(within(row).getByRole("button", { name: /Restore/ })).toBeTruthy();
    // library items are deleted permanently by Vault managers only
    expect(within(row).queryByRole("button", { name: /Delete permanently/ })).toBeNull();
    expect(screen.getByRole("heading", { name: "Your data in backups" })).toBeTruthy();
    expect(screen.queryByRole("heading", { name: "Deletion records" })).toBeNull();
    expect(await screen.findByText(/stay for 30 days/)).toBeTruthy();
  });

  it("says when the bin is empty and when filters match nothing", async () => {
    answer([]);
    wrap(<RecycleBin />);
    expect(await screen.findByText("The recycle bin is empty")).toBeTruthy();
    fireEvent.change(screen.getByLabelText("Search"), { target: { value: "road" } });
    expect(await screen.findByText("Nothing matches these filters")).toBeTruthy();
    await waitFor(() => expect(binFake.sent("GET", "/vault/recycle-bin").some((c) => c.query?.q === "road")).toBe(true));
  });

  it("shows an error with a retry", async () => {
    answer();
    binFake.on("GET", "/vault/recycle-bin", () => {
      throw conflict("The database is busy.");
    });
    wrap(<RecycleBin />);
    expect(await screen.findByText("Couldn’t load the recycle bin")).toBeTruthy();
    expect(screen.getByRole("button", { name: /Try again/ })).toBeTruthy();
  });

  it("needs vault.use", () => {
    permissions = [];
    wrap(<RecycleBin />);
    expect(screen.getByText("Recycle bin isn’t available for your account")).toBeTruthy();
    expect(binFake.calls.filter((c) => c.path === "/vault/recycle-bin")).toHaveLength(0);
  });

  it("explains a name conflict and restores as a copy", async () => {
    answer();
    binFake.on("POST", `/vault/recycle-bin/${BIN_IDS.entry}/restore`, (body: unknown) => {
      if ((body as { mode: string }).mode === "copy") return { entry_id: BIN_IDS.entry, state: "restored", restored_as: "new-id", notes: ["Restored as “Road trip (restored)”."] };
      throw conflict("A playlist called Road trip exists.", { reason: "conflict", copy_possible: true });
    });
    wrap(<RecycleBin />);
    fireEvent.click(await screen.findByRole("button", { name: /^Restore$/ }));
    expect(await screen.findByText("Something else took the playlist’s place")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Restore as a copy" }));
    await waitFor(() => expect(toast.success).toHaveBeenCalledWith("Restored “Road trip” as a copy.", expect.objectContaining({ description: "Restored as “Road trip (restored)”." })));
    expect(binFake.sent("POST", `/vault/recycle-bin/${BIN_IDS.entry}/restore`).map((c) => (c.body as { mode: string }).mode)).toEqual(["same_ids", "copy"]);
  });

  it("explains a missing folder without offering a copy", async () => {
    answer();
    binFake.on("POST", `/vault/recycle-bin/${BIN_IDS.entry}/restore`, () => {
      throw conflict("Its folder was deleted.", { reason: "missing_reference" });
    });
    wrap(<RecycleBin />);
    fireEvent.click(await screen.findByRole("button", { name: /^Restore$/ }));
    expect(await screen.findByText("It pointed at something that’s gone")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Restore as a copy" })).toBeNull();
  });

  it("opens an album onto its recordings and files, with relative paths only", async () => {
    permissions = ["vault.use", "vault.restore"];
    const album = binEntry({ id: BIN_IDS.album, entity_type: "album", label: "Blue — Joni", owner_id: null, personal: false, children: { trashed: 1 } });
    answer([album]);
    binFake.on("GET", `/vault/recycle-bin/${BIN_IDS.album}`, binDetail({
      ...album,
      media: [{ audio_file_id: "f1", root_id: "r1", root: "Music", relative_path: "Joni/Blue/01.flac", size: 2048, sha256: null, state: "read_only", note: "The library is read-only: Sonara never writes to it, so the file stays where it is.", trash_path: null, restored_path: null }],
      entries: [binEntry({ id: BIN_IDS.child, entity_type: "track", label: "All I Want", owner_id: null, personal: false, group_id: BIN_IDS.album })],
    }));
    wrap(<RecycleBin />);
    fireEvent.click(await screen.findByRole("button", { name: /Recordings and files/ }));
    expect(await screen.findByText("All I Want")).toBeTruthy();
    expect(screen.getByText(/: Joni\/Blue\/01\.flac/)).toBeTruthy();
    expect(screen.getByText(/The library is read-only/)).toBeTruthy();
  });

  it("restores several entries and lists the ones that couldn't come back", async () => {
    answer([binEntry(), binEntry({ id: BIN_IDS.entry2, label: "Gym" })]);
    binFake.on("POST", "/vault/recycle-bin/restore", {
      results: [
        { entry_id: BIN_IDS.entry, ok: true, state: "restored", restored_as: "x", notes: [], error: null, reason: null },
        { entry_id: BIN_IDS.entry2, ok: false, state: null, restored_as: null, notes: [], error: "A playlist called Gym exists.", reason: "conflict" },
      ],
    });
    wrap(<RecycleBin />);
    fireEvent.click(await screen.findByRole("checkbox", { name: "Select Road trip" }));
    fireEvent.click(screen.getByRole("checkbox", { name: "Select Gym" }));
    expect(screen.getByText("2 entries selected")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: /Restore selected/ }));
    expect(await screen.findByText("1 entry couldn’t be restored")).toBeTruthy();
    expect(screen.getByText(/Gym: A playlist called Gym exists\. Restore it on its own/)).toBeTruthy();
    expect(toast.success).toHaveBeenCalledWith("1 restored, 1 couldn’t be");
  });

  it("shows deletion records to Vault managers with ids and scopes only", async () => {
    permissions = ["vault.use", "vault.restore", "vault.manage"];
    answer([]);
    binFake.on("GET", "/vault/deletion-records", {
      items: [{ id: "d1", kind: "listening_history", subject: { user_id: "0193a2b4-0000", since: null }, actor_id: BIN_IDS.me, reason: null, created_at: "2026-12-01T10:00:00Z", mirrored_at: null }],
      next_cursor: null,
    });
    wrap(<RecycleBin />);
    const records = await screen.findByTestId("vault-deletion-records");
    expect(within(records).getByText("Listening history deleted")).toBeTruthy();
    expect(within(records).getByText("Account 0193a2b4, all plays")).toBeTruthy();
    expect(within(records).getByText(/Not written to every backup destination yet/)).toBeTruthy();
  });

  it("explains what backups hold of the person's deletions", async () => {
    answer([]);
    binFake.on("GET", "/vault/privacy", privacy({ deletions: [{ id: "p1", kind: "listening_history", created_at: "2026-12-01T10:00:00Z", scope: null, since: null, points: privacy().points, text: "2 recovery points made before the deletion still hold a copy." }] }));
    wrap(<RecycleBin />);
    const section = await screen.findByTestId("vault-privacy");
    expect(within(section).getByText("2 recovery points made before the deletion still hold a copy.")).toBeTruthy();
    expect(within(section).getByText(/Deleting your listening history removes it/)).toBeTruthy();
    expect(within(section).getByText("Deleting your Time Machine data")).toBeTruthy();
    expect(within(section).getByText(/Deleting your Time Machine data removes it now/)).toBeTruthy();
    expect(within(section).getByText(/Restores apply these deletions again/)).toBeTruthy();
  });

  it("is off for demo guests", () => {
    features = { demo: { guest: true, restricted: { vault: true } } };
    wrap(<RecycleBin />);
    expect(screen.getByText("Recycle bin isn’t available in the demo")).toBeTruthy();
  });
});
