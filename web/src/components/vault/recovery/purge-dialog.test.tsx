import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { toast } from "sonner";
import { PurgeDialog } from "./purge-dialog";
import { BIN_IDS, binFake, conflict, protectionBlocked, protectionPending, purgePreview } from "./recycle-fixtures";

vi.mock("next/navigation", () => ({ useRouter: () => ({ push: vi.fn(), replace: vi.fn() }), useSearchParams: () => new URLSearchParams(), usePathname: () => "/vault/recycle-bin", useParams: () => ({}) }));
vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn(), message: vi.fn() } }));
vi.mock("@/lib/auth/auth-provider", () => ({ useCurrentUser: () => ({ id: BIN_IDS.me, permissions: ["vault.use", "vault.manage"] }), useAuth: () => ({ user: { id: BIN_IDS.me, permissions: ["vault.use", "vault.manage"] } }) }));
vi.mock("@/lib/api/client", async (original) => {
  const actual = await original<typeof import("@/lib/api/client")>();
  const { binClient } = await import("./recycle-fixtures");
  return { ...actual, ...binClient() };
});

function wrap(children: ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
  return render(<QueryClientProvider client={client}>{children}</QueryClientProvider>);
}

const ALBUM = { id: BIN_IDS.album, label: "Blue — Joni", entity_type: "album" };

const albumPreview = purgePreview({
  entry_id: BIN_IDS.album, entity_type: "album", label: "Blue — Joni", count: 3,
  entities: { recordings: 2, audio_files: 0, other: 0 }, files: { delete: 2, delete_bytes: 2048, left_in_place: 1 },
  shared: { playlist_slots: 4, playlists: 2, favorites: 1, collection_requirements: 0, plays: 12, compilation_parts: [] },
  media_backups: { files: 2, points: 3, destinations: [{ name: "Offsite", immutable_days: 30 }] },
  protection: { kind: "tracks.purge", requirement: "required" },
  consequence: "Deletes 2 recordings permanently: they can't be restored from the recycle bin any more.",
}); // prettier-ignore

describe("PurgeDialog", () => {
  beforeEach(() => {
    binFake.reset();
    vi.mocked(toast.success).mockClear();
  });

  it("shows what it deletes and leaves, and needs the count typed", async () => {
    binFake.on("POST", `/vault/recycle-bin/${BIN_IDS.album}/purge/preview`, albumPreview);
    binFake.on("POST", `/vault/recycle-bin/${BIN_IDS.album}/purge`, { purged: 3, job: null });
    const onPurged = vi.fn();
    wrap(<PurgeDialog entries={[ALBUM]} open onOpenChange={() => {}} onPurged={onPurged} />);
    expect(await screen.findByText(/Deletes 2 recordings permanently/)).toBeTruthy();
    expect(screen.getByText(/2 deleted from the recycle bin folder \(2(\.0)? KB\); 1 left where it is/)).toBeTruthy();
    expect(screen.getByText("4 playlist slots in 2 playlists, 1 like, 12 plays")).toBeTruthy();
    expect(screen.getByText(/on Offsite \(locked for 30 days\)/)).toBeTruthy();
    expect(screen.getByText(/backs up what this deletes first. If it can’t, nothing is deleted/)).toBeTruthy();
    const confirm = screen.getByRole("button", { name: "Delete permanently" }) as HTMLButtonElement;
    expect(confirm.disabled).toBe(true);
    fireEvent.change(screen.getByLabelText("Type 3 to confirm"), { target: { value: "2" } });
    expect(confirm.disabled).toBe(true);
    fireEvent.change(screen.getByLabelText("Type 3 to confirm"), { target: { value: "3" } });
    expect(confirm.disabled).toBe(false);
    fireEvent.click(confirm);
    await waitFor(() => expect(onPurged).toHaveBeenCalledWith([BIN_IDS.album]));
    expect(binFake.sent("POST", `/vault/recycle-bin/${BIN_IDS.album}/purge`)[0]?.body).toEqual({ confirm: 3 });
    expect(toast.success).toHaveBeenCalledWith("“Blue — Joni” was deleted permanently.");
  });

  it("says “Protecting first…” while Vault backs it up, then sends it again waiting", async () => {
    binFake.on("POST", `/vault/recycle-bin/${BIN_IDS.album}/purge/preview`, albumPreview);
    let release: (value: unknown) => void = () => {};
    binFake.on("POST", `/vault/recycle-bin/${BIN_IDS.album}/purge`, () => {
      if (binFake.sent("POST", `/vault/recycle-bin/${BIN_IDS.album}/purge`).length === 1) throw protectionPending();
      return new Promise((resolve) => (release = resolve));
    });
    wrap(<PurgeDialog entries={[ALBUM]} open onOpenChange={() => {}} />);
    fireEvent.change(await screen.findByLabelText("Type 3 to confirm"), { target: { value: "3" } });
    fireEvent.click(screen.getByRole("button", { name: "Delete permanently" }));
    expect(await screen.findByTestId("vault-protecting")).toBeTruthy();
    expect(screen.getByRole("button", { name: "Protecting first…" })).toBeTruthy();
    const sent = binFake.sent("POST", `/vault/recycle-bin/${BIN_IDS.album}/purge`);
    expect(sent.map((c) => c.options?.waitForProtection)).toEqual([false, true]);
    release({ purged: 3, job: { id: BIN_IDS.job, kind: "purge", status: "queued", step: null, waiting_for: null, error: null } });
    await waitFor(() => expect(toast.success).toHaveBeenCalledWith("“Blue — Joni” is being deleted permanently in a Vault job."));
  });

  it("explains a blocked protection: nothing was deleted", async () => {
    binFake.on("POST", `/vault/recycle-bin/${BIN_IDS.album}/purge/preview`, albumPreview);
    binFake.on("POST", `/vault/recycle-bin/${BIN_IDS.album}/purge`, () => {
      throw protectionBlocked("No destination is reachable");
    });
    wrap(<PurgeDialog entries={[ALBUM]} open onOpenChange={() => {}} />);
    fireEvent.change(await screen.findByLabelText("Type 3 to confirm"), { target: { value: "3" } });
    fireEvent.click(screen.getByRole("button", { name: "Delete permanently" }));
    expect(await screen.findByText("Nothing was deleted")).toBeTruthy();
    expect(screen.getByText("No destination is reachable. Nothing was deleted or changed.")).toBeTruthy();
    expect(screen.getByRole("link", { name: /Protected operations/ })).toBeTruthy();
  });

  it("can't go ahead while compilation parts are cut from the recordings", async () => {
    binFake.on("POST", `/vault/recycle-bin/${BIN_IDS.album}/purge/preview`, {
      ...albumPreview,
      shared: { ...albumPreview.shared, compilation_parts: [{ track_id: "p1", title: "Mix part 1", in_recycle_bin: false }] },
      blockers: ["Compilation parts are cut from these recordings: remove the parts first."],
    });
    wrap(<PurgeDialog entries={[ALBUM]} open onOpenChange={() => {}} />);
    expect(await screen.findByText("Mix part 1")).toBeTruthy();
    expect(screen.queryByLabelText("Type 3 to confirm")).toBeNull();
    expect((screen.getByRole("button", { name: "Delete permanently" }) as HTMLButtonElement).disabled).toBe(true);
  });

  it("confirms several entries with the sum of their counts and lists failures", async () => {
    const other = { id: BIN_IDS.entry, label: "Road trip", entity_type: "playlist" };
    binFake.on("POST", `/vault/recycle-bin/${BIN_IDS.album}/purge/preview`, albumPreview);
    binFake.on("POST", `/vault/recycle-bin/${BIN_IDS.entry}/purge/preview`, purgePreview());
    binFake.on("POST", "/vault/recycle-bin/purge", {
      results: [
        { entry_id: BIN_IDS.album, ok: true, purged: 3, job_id: null, error: null },
        { entry_id: BIN_IDS.entry, ok: false, purged: null, job_id: null, error: "It isn't in the recycle bin any more." },
      ],
    });
    wrap(<PurgeDialog entries={[ALBUM, other]} open onOpenChange={() => {}} />);
    fireEvent.change(await screen.findByLabelText("Type 4 to confirm"), { target: { value: "4" } });
    fireEvent.click(screen.getByRole("button", { name: "Delete permanently" }));
    expect(await screen.findByText("1 entry couldn’t be deleted")).toBeTruthy();
    expect(screen.getByText("Road trip: It isn't in the recycle bin any more.")).toBeTruthy();
    expect(binFake.sent("POST", "/vault/recycle-bin/purge")[0]?.body).toEqual({ ids: [BIN_IDS.album, BIN_IDS.entry], confirm: 4 });
  });

  it("asks again when the count changed meanwhile", async () => {
    binFake.on("POST", `/vault/recycle-bin/${BIN_IDS.album}/purge/preview`, albumPreview);
    binFake.on("POST", `/vault/recycle-bin/${BIN_IDS.album}/purge`, () => {
      throw conflict("Confirm with the number of things it deletes permanently (4).", { reason: "confirm", count: 4 });
    });
    wrap(<PurgeDialog entries={[ALBUM]} open onOpenChange={() => {}} />);
    fireEvent.change(await screen.findByLabelText("Type 3 to confirm"), { target: { value: "3" } });
    fireEvent.click(screen.getByRole("button", { name: "Delete permanently" }));
    expect(await screen.findByText("The number didn’t match")).toBeTruthy();
    await waitFor(() => expect(binFake.sent("POST", `/vault/recycle-bin/${BIN_IDS.album}/purge/preview`).length).toBe(2));
  });

  it("explains a preview that's refused", async () => {
    binFake.on("POST", `/vault/recycle-bin/${BIN_IDS.album}/purge/preview`, () => {
      throw conflict("It isn't in the recycle bin any more.", { state: "restored" });
    });
    wrap(<PurgeDialog entries={[ALBUM]} open onOpenChange={() => {}} />);
    expect(await screen.findByText("Couldn’t check what this deletes")).toBeTruthy();
  });
});
