import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { toast } from "sonner";
import { RecycleBinNote } from "./bin-note";
import { PrivacyNote } from "./privacy-note";
import { BIN_IDS, binEntry, binFake, conflict, privacy, retention } from "./recycle-fixtures";
import { MoveToBinDialog } from "./trash-action";

let permissions: string[] = ["vault.use", "library.manage"];
let features: unknown = undefined;

vi.mock("next/navigation", () => ({ useRouter: () => ({ push: vi.fn(), replace: vi.fn() }), useSearchParams: () => new URLSearchParams(), usePathname: () => "/", useParams: () => ({}) }));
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

const trashed = (over = {}) => ({ entries: [binEntry({ entity_type: "track", label: "All I Want", owner_id: null, personal: false, ...over })], job: null });

describe("MoveToBinDialog", () => {
  beforeEach(() => {
    binFake.reset();
    vi.mocked(toast.success).mockClear();
    permissions = ["vault.use", "library.manage"];
    features = undefined;
    binFake.on("GET", "/vault/recycle-bin/retention", retention());
  });

  it("moves a recording with its files and a reason, and says how long it's kept", async () => {
    binFake.on("POST", "/vault/recycle-bin/trash", trashed());
    const onMoved = vi.fn();
    wrap(<MoveToBinDialog entityType="track" ids={[BIN_IDS.track]} label="All I Want" open onOpenChange={() => {}} onMoved={onMoved} />);
    expect(await screen.findByText(/After 30 days it expires but stays restorable/)).toBeTruthy();
    fireEvent.click(screen.getByRole("checkbox", { name: "Also move its files to the recycle bin folder" }));
    fireEvent.change(screen.getByLabelText(/Reason/), { target: { value: "Duplicate" } });
    fireEvent.click(screen.getByRole("button", { name: "Move to recycle bin" }));
    await waitFor(() => expect(onMoved).toHaveBeenCalled());
    expect(binFake.sent("POST", "/vault/recycle-bin/trash")[0]?.body).toEqual({ entity_type: "track", ids: [BIN_IDS.track], reason: "Duplicate", remove_files: true });
    const [message, options] = vi.mocked(toast.success).mock.calls[0] as unknown as [string, { action?: unknown }];
    expect(message).toBe("Moved “All I Want” to the recycle bin.");
    // no vault.restore: no Undo
    expect(options.action).toBeUndefined();
  });

  it("offers Undo with vault.restore, which restores the entry", async () => {
    permissions = ["vault.use", "vault.restore", "library.manage"];
    binFake.on("POST", "/vault/recycle-bin/trash", trashed());
    binFake.on("POST", `/vault/recycle-bin/${BIN_IDS.entry}/restore`, { entry_id: BIN_IDS.entry, state: "restored", restored_as: BIN_IDS.track, notes: [] });
    wrap(<MoveToBinDialog entityType="track" ids={[BIN_IDS.track]} label="All I Want" open onOpenChange={() => {}} />);
    fireEvent.click(await screen.findByRole("button", { name: "Move to recycle bin" }));
    await waitFor(() => expect(toast.success).toHaveBeenCalled());
    const [, options] = vi.mocked(toast.success).mock.calls[0] as unknown as [string, { action: { label: string; onClick: () => void } }];
    expect(options.action.label).toBe("Undo");
    options.action.onClick();
    await waitFor(() => expect(toast.success).toHaveBeenCalledWith("Restored “All I Want”."));
  });

  it("says files are deleted on expiry when Vault is set to", async () => {
    binFake.on("GET", "/vault/recycle-bin/retention", retention({ days: 7, purge_files: true }));
    wrap(<MoveToBinDialog entityType="album" ids={["a"]} label="Blue" open onOpenChange={() => {}} />);
    expect(await screen.findByText(/After 7 days it expires, and files held in the recycle bin folder are deleted/)).toBeTruthy();
    expect(screen.getByRole("checkbox", { name: "Also move their files to the recycle bin folder" })).toBeTruthy();
  });

  it("explains a refusal and stays open", async () => {
    binFake.on("POST", "/vault/recycle-bin/trash", () => {
      throw conflict("Already in the recycle bin.");
    });
    wrap(<MoveToBinDialog entityType="track" ids={[BIN_IDS.track]} label="All I Want" open onOpenChange={() => {}} />);
    fireEvent.click(await screen.findByRole("button", { name: "Move to recycle bin" }));
    expect(await screen.findByText("It wasn’t moved")).toBeTruthy();
    expect(screen.getByText("Already in the recycle bin.")).toBeTruthy();
  });
});

describe("RecycleBinNote", () => {
  beforeEach(() => {
    binFake.reset();
    permissions = ["vault.use"];
    features = undefined;
  });

  it("says how long the bin keeps it, with the way there", async () => {
    binFake.on("GET", "/vault/recycle-bin/retention", retention({ days: 14 }));
    wrap(<RecycleBinNote />);
    expect(await screen.findByText(/you can restore it there for 14 days, then it’s deleted permanently/)).toBeTruthy();
    expect(screen.getByRole("link", { name: "Open the recycle bin" }).getAttribute("href")).toBe("/vault/recycle-bin");
  });

  it("falls back to words without a number when the retention can't be read", async () => {
    binFake.on("GET", "/vault/recycle-bin/retention", () => {
      throw conflict("x");
    });
    wrap(<RecycleBinNote />);
    expect(await screen.findByText(/It goes to the recycle bin, where you can restore it until it’s deleted permanently/)).toBeTruthy();
  });

  it("tells people without vault.use that an administrator can restore it", () => {
    permissions = [];
    wrap(<RecycleBinNote />);
    expect(screen.getByText(/where an administrator can restore it/)).toBeTruthy();
    expect(screen.queryByRole("link")).toBeNull();
    expect(binFake.calls).toHaveLength(0);
  });

  it("says nothing to demo guests, whose things don't go to the bin", () => {
    features = { demo: { guest: true, restricted: { vault: true } } };
    wrap(<RecycleBinNote />);
    expect(screen.queryByTestId("vault-bin-note")).toBeNull();
  });
});

describe("PrivacyNote", () => {
  beforeEach(() => {
    binFake.reset();
    permissions = ["vault.use"];
    features = undefined;
  });

  it("shows the server's words for the deletion", async () => {
    binFake.on("GET", "/vault/privacy", privacy());
    wrap(<PrivacyNote kind="history_deletion" />);
    expect(await screen.findByText(/Deleting your listening history removes it from Sonara now/)).toBeTruthy();
    expect(binFake.sent("GET", "/vault/privacy")[0]?.query).toEqual({ user_id: undefined });
  });

  it("says what deleting Time Machine data leaves in backups", async () => {
    binFake.on("GET", "/vault/privacy", privacy());
    wrap(<PrivacyNote kind="timemachine_deletion" />);
    expect(await screen.findByText(/Deleting your Time Machine data removes it now/)).toBeTruthy();
  });

  it("says what leaving a Blend leaves in backups", async () => {
    binFake.on("GET", "/vault/privacy", privacy());
    wrap(<PrivacyNote kind="blend_deletion" />);
    expect(await screen.findByText(/in a Blend you leave is deleted/)).toBeTruthy();
  });

  it("asks about someone else's account only with vault.manage", async () => {
    binFake.on("GET", "/vault/privacy", privacy());
    const { unmount } = wrap(<PrivacyNote kind="account_deletion" userId={BIN_IDS.other} />);
    expect(screen.queryByTestId("vault-privacy-note")).toBeNull();
    expect(binFake.calls).toHaveLength(0);
    unmount();
    permissions = ["vault.use", "vault.manage"];
    wrap(<PrivacyNote kind="account_deletion" userId={BIN_IDS.other} />);
    expect(await screen.findByText(/Deleting the account removes it now/)).toBeTruthy();
    expect(binFake.sent("GET", "/vault/privacy")[0]?.query).toEqual({ user_id: BIN_IDS.other });
  });

  it("shows nothing without vault.use or when the answer fails", async () => {
    permissions = [];
    const { unmount } = wrap(<PrivacyNote kind="watch_deletion" />);
    expect(screen.queryByTestId("vault-privacy-note")).toBeNull();
    unmount();
    permissions = ["vault.use"];
    binFake.on("GET", "/vault/privacy", () => {
      throw conflict("x");
    });
    wrap(<PrivacyNote kind="watch_deletion" />);
    await waitFor(() => expect(binFake.calls).toHaveLength(1));
    expect(screen.queryByTestId("vault-privacy-note")).toBeNull();
  });
});
