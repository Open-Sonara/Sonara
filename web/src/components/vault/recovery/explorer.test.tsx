import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import type { ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { Explorer } from "./explorer";
import { AT, binFake } from "./recycle-fixtures";
import { contents, explorerItem, explorerPoint, pointListItem, R_IDS, restore } from "./restore-fixtures";

let permissions: string[] = ["vault.use", "vault.restore"];
let search = new URLSearchParams();
const push = vi.fn();
const replace = vi.fn();

vi.mock("next/navigation", () => ({ useRouter: () => ({ push, replace }), useSearchParams: () => search, usePathname: () => "/vault/explorer", useParams: () => ({}) }));
vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn(), message: vi.fn() } }));
vi.mock("@/lib/auth/auth-provider", () => ({ useCurrentUser: () => ({ id: R_IDS.me, permissions }), useAuth: () => ({ user: { id: R_IDS.me, permissions } }) }));
vi.mock("@/lib/api/client", async (original) => {
  const actual = await original<typeof import("@/lib/api/client")>();
  const { binClient } = await import("./recycle-fixtures");
  return { ...actual, ...binClient() };
});

function wrap(children: ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
  return render(<QueryClientProvider client={client}>{children}</QueryClientProvider>);
}

const CONTENTS = `/vault/recovery-points/${R_IDS.point}/contents`;

describe("Explorer", () => {
  beforeEach(() => {
    binFake.reset();
    push.mockClear();
    replace.mockClear();
    permissions = ["vault.use", "vault.restore"];
    search = new URLSearchParams();
  });

  it("lists recovery points to browse and compare for restorers", async () => {
    binFake.on("GET", "/vault/recovery-points", {
      items: [pointListItem({ pinned: true }), pointListItem({ id: R_IDS.point2, kind: "incremental", status: "failed" })],
      next_cursor: null,
    });
    wrap(<Explorer />);
    const rows = await screen.findAllByTestId("vault-explorer-point-row");
    expect(rows).toHaveLength(2);
    const browse = within(rows[0] as HTMLElement).getByRole("link", { name: /Browse/ });
    expect(browse.getAttribute("href")).toBe(`/vault/explorer?point=${R_IDS.point}`);
    expect(within(rows[0] as HTMLElement).getByText("Pinned")).toBeTruthy();
    // a failed point can't be read
    expect(within(rows[1] as HTMLElement).queryByRole("link")).toBeNull();
    expect(within(rows[1] as HTMLElement).getByText("Can’t be browsed")).toBeTruthy();
    // comparing needs two readable points
    expect(screen.queryByRole("heading", { name: "Compare two points" })).toBeNull();
    expect(screen.getByRole("heading", { name: "What changed between two dates" })).toBeTruthy();
  });

  it("offers people without vault.restore the changes between dates instead of the list", async () => {
    permissions = ["vault.use"];
    wrap(<Explorer />);
    expect(screen.getByText(/Listing recovery points needs the vault.restore permission/)).toBeTruthy();
    expect(binFake.sent("GET", "/vault/recovery-points")).toHaveLength(0);
    fireEvent.change(screen.getByLabelText("From"), { target: { value: "2026-11-01T00:00" } });
    fireEvent.change(screen.getByLabelText("To"), { target: { value: "2026-12-01T00:00" } });
    fireEvent.click(screen.getByRole("button", { name: "Show changes" }));
    expect(replace).toHaveBeenCalledTimes(1);
    expect(String(replace.mock.calls[0]?.[0])).toMatch(/^\/vault\/explorer\?since=.+&until=.+/);
  });

  it("refuses an end date before the start date", () => {
    permissions = ["vault.use"];
    wrap(<Explorer />);
    fireEvent.change(screen.getByLabelText("From"), { target: { value: "2026-12-01T00:00" } });
    fireEvent.change(screen.getByLabelText("To"), { target: { value: "2026-11-01T00:00" } });
    fireEvent.click(screen.getByRole("button", { name: "Show changes" }));
    expect(screen.getByText("The end date must be after the start date.")).toBeTruthy();
    expect(replace).not.toHaveBeenCalled();
  });

  it("shows the points used for dates, how far they are, and lists a kind's changes", async () => {
    permissions = ["vault.use"];
    search = new URLSearchParams({ since: "2026-11-01T00:00:00.000Z", until: "2026-12-01T00:00:00.000Z" });
    const answer = (_body: unknown, query: Record<string, unknown> | undefined) =>
      query?.kind
        ? { state: "ready", from: explorerPoint(), to: explorerPoint({ id: R_IDS.point2 }), counts: {}, items: [{ ...explorerItem(), change: "added" }], next_cursor: null }
        : {
            state: "ready",
            from: explorerPoint(),
            to: explorerPoint({ id: R_IDS.point2 }),
            counts: { tracks: { added: 1, removed: 0, modified: 0 }, playlists: { added: 0, removed: 0, modified: 0 } },
            items: [],
            next_cursor: null,
            requested: { from: "2026-11-01T00:00:00Z", to: "2026-12-01T00:00:00Z" },
            offset_s: { from: 3 * 3600, to: 2 * 86_400 },
          };
    binFake.on("GET", "/vault/changes", answer);
    wrap(<Explorer />);
    expect(await screen.findByText("3 hours from the start date you asked for.")).toBeTruthy();
    expect(screen.getByText("2 days from the end date you asked for.")).toBeTruthy();
    const table = screen.getByTestId("vault-explorer-counts");
    // kinds with no change are left out
    expect(within(table).queryByText("Playlists")).toBeNull();
    fireEvent.click(within(table).getByRole("button", { name: "1 recordings added" }));
    const list = await screen.findByTestId("vault-explorer-changes");
    expect(within(list).getByText("Both Sides Now")).toBeTruthy();
    expect(binFake.sent("GET", "/vault/changes").at(-1)?.query).toMatchObject({ kind: "tracks", change: "added" });
  });

  it("says when the same point is nearest to both dates", async () => {
    permissions = ["vault.use"];
    search = new URLSearchParams({ since: "2026-11-01T00:00:00.000Z", until: "2026-11-02T00:00:00.000Z" });
    binFake.on("GET", "/vault/changes", { state: "ready", from: explorerPoint(), to: explorerPoint(), same_point: true, counts: {}, items: [], next_cursor: null, message: "The same recovery point is nearest to both dates, so there is nothing to compare." });
    wrap(<Explorer />);
    expect(await screen.findByText("The same recovery point")).toBeTruthy();
  });

  it("follows a point's index being read and shows it when it's done", async () => {
    search = new URLSearchParams({ point: R_IDS.point });
    binFake.on("GET", CONTENTS, { state: "preparing", point: explorerPoint(), job_id: R_IDS.job, message: "This recovery point's contents are being read. Try again in a moment." });
    binFake.on("GET", `/vault/jobs/${R_IDS.job}`, { id: R_IDS.job, kind: "reindex", status: "running", step: "catalog", waiting_for: null, progress: { done: 1, total: 4 }, error: null, created_at: AT, started_at: AT, finished_at: null });
    wrap(<Explorer />);
    const progress = await screen.findByTestId("vault-job-progress");
    expect(within(progress).getByText("Reading this recovery point")).toBeTruthy();
    expect(await within(progress).findByText("Running")).toBeTruthy();
    expect(within(progress).getByRole("progressbar", { name: /25%/ })).toBeTruthy();
    expect(screen.getByTestId("vault-explorer-point")).toBeTruthy();
  });

  it("browses a point's recordings, opens one and previews restoring the selection", async () => {
    search = new URLSearchParams({ point: R_IDS.point });
    binFake.on("GET", CONTENTS, (_body: unknown, query: Record<string, unknown> | undefined) =>
      query?.kind === "tracks" ? contents({ items: [explorerItem(), explorerItem({ id: "t2", name: "Gone", deleted: true })] }) : contents(),
    );
    binFake.on("GET", `${CONTENTS}/tracks/${R_IDS.track}`, {
      ...explorerItem(),
      state: "ready",
      point: explorerPoint(),
      data: { title: "Both Sides Now", isrc: "USRE10000001", path: "/srv/music/secret.flac" },
      media: [{ type: "audio", id: "f1", track_id: R_IDS.track, library_root_id: "r1", file_name: "01.flac", relative_path: "Joni/Clouds/01.flac", size: 31_457_280, sha256: "ab", state: "stored", point_id: R_IDS.point }],
    });
    binFake.on("POST", "/vault/restores/preview", restore({ preview: { state: "preparing" } }));
    wrap(<Explorer />);
    const items = await screen.findAllByTestId("vault-explorer-item");
    expect(items).toHaveLength(2);
    expect(within(items[1] as HTMLElement).getByText("Deleted then")).toBeTruthy();
    expect(within(items[0] as HTMLElement).getByText("Joni Mitchell · Clouds")).toBeTruthy();

    fireEvent.click(within(items[0] as HTMLElement).getByRole("button", { name: /Details/ }));
    const dialog = await screen.findByTestId("vault-explorer-entity");
    expect(await within(dialog).findByText("Joni/Clouds/01.flac")).toBeTruthy();
    expect(within(dialog).getByText("USRE10000001")).toBeTruthy();
    // a path outside a library is never shown
    expect(within(dialog).queryByText("/srv/music/secret.flac")).toBeNull();
    fireEvent.click(within(dialog).getAllByRole("button", { name: "Close" })[0] as HTMLElement);

    fireEvent.click(within(items[0] as HTMLElement).getByRole("checkbox", { name: "Select Both Sides Now" }));
    const bar = screen.getByTestId("vault-explorer-selection");
    expect(within(bar).getByText("1 item selected")).toBeTruthy();
    fireEvent.click(within(bar).getByRole("button", { name: /Preview restore/ }));
    const start = await screen.findByTestId("vault-restore-start");
    expect(within(start).getByRole("radio", { name: /Only what’s missing/ }).getAttribute("aria-checked")).toBe("true");
    fireEvent.click(within(start).getByRole("radio", { name: /Use the backup’s version/ }));
    fireEvent.click(within(start).getByTestId("vault-restore-preview"));
    await waitFor(() => expect(push).toHaveBeenCalledWith(`/vault/restores/${R_IDS.restore}`));
    expect(binFake.sent("POST", "/vault/restores/preview")[0]?.body).toEqual({
      point_id: R_IDS.point,
      source: "point",
      selection: { items: [{ type: "recording", id: R_IDS.track }], options: {} },
      conflict_policy: "use_backup",
    });
  });

  it("keeps library items unselectable without vault.restore and says why", async () => {
    permissions = ["vault.use"];
    search = new URLSearchParams({ point: R_IDS.point });
    binFake.on("GET", CONTENTS, (_body: unknown, query: Record<string, unknown> | undefined) => (query?.kind === "tracks" ? contents({ items: [explorerItem()] }) : contents()));
    wrap(<Explorer />);
    const item = await screen.findByTestId("vault-explorer-item");
    expect((within(item).getByRole("checkbox") as HTMLButtonElement).disabled).toBe(true);
    expect(within(item).getByText(/needs the vault.restore permission/)).toBeTruthy();
  });

  it("compares two points from the address", async () => {
    search = new URLSearchParams({ from: R_IDS.point, to: R_IDS.point2 });
    binFake.on("POST", "/vault/recovery-points/compare", { state: "preparing", from: explorerPoint(), to: explorerPoint({ id: R_IDS.point2 }), job_ids: [R_IDS.job], message: "The recovery points' contents are being read. Try again in a moment." });
    binFake.on("GET", `/vault/jobs/${R_IDS.job}`, { id: R_IDS.job, kind: "reindex", status: "queued", step: null, waiting_for: null, progress: {}, error: null, created_at: AT, started_at: null, finished_at: null });
    wrap(<Explorer />);
    expect(await screen.findByText("Reading a recovery point")).toBeTruthy();
    expect(binFake.sent("POST", "/vault/recovery-points/compare")[0]?.body).toMatchObject({ from_point_id: R_IDS.point, to_point_id: R_IDS.point2 });
    expect(screen.getByRole("link", { name: /All recovery points/ }).getAttribute("href")).toBe("/vault/explorer");
  });
});
