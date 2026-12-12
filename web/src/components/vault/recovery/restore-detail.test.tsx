import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import type { ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "@/lib/api/errors";
import { RestoreDetail } from "./restore-detail";
import { RestoreCenter } from "./restores";
import { AT, binFake, conflict, protectionPending } from "./recycle-fixtures";
import { planItem, previewReady, R_IDS, restore } from "./restore-fixtures";

let permissions: string[] = ["vault.use", "vault.restore", "collections.use"];
const push = vi.fn();

vi.mock("next/navigation", () => ({ useRouter: () => ({ push, replace: vi.fn() }), useSearchParams: () => new URLSearchParams(), usePathname: () => "/vault/restores", useParams: () => ({}) }));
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

const ONE = `/vault/restores/${R_IDS.restore}`;
const JOB = { id: R_IDS.job, kind: "restore", status: "running", step: "restoring", waiting_for: null, progress: { done: 1, total: 2 }, error: null, created_at: AT, started_at: AT, finished_at: null };

describe("Restore Center", () => {
  beforeEach(() => {
    binFake.reset();
    push.mockClear();
    permissions = ["vault.use", "vault.restore", "collections.use"];
  });

  it("lists restores with their state and a way to choose what to restore", async () => {
    binFake.on("GET", "/vault/restores", {
      items: [restore(), restore({ id: "r2", state: "completed", results: { entities: { a: { outcome: "restored" }, b: { outcome: "failed" } } } })],
      next_cursor: null,
    });
    wrap(<RestoreCenter />);
    const rows = await screen.findAllByTestId("vault-restore-row");
    expect(within(rows[0] as HTMLElement).getByText("Ready to start")).toBeTruthy();
    expect(within(rows[1] as HTMLElement).getByText(/1 restored, 0 left as they were, 1 failed/)).toBeTruthy();
    expect(within(rows[0] as HTMLElement).getByRole("link", { name: /Open/ }).getAttribute("href")).toBe(ONE);
    expect(screen.getByRole("link", { name: /Choose what to restore/ }).getAttribute("href")).toBe("/vault/explorer");
  });

  it("follows a preview being prepared", async () => {
    binFake.on("GET", ONE, restore({ preview: { state: "preparing" } }));
    binFake.on("GET", `/vault/jobs/${R_IDS.job}`, { ...JOB, kind: "restore", step: "planning" });
    wrap(<RestoreDetail id={R_IDS.restore} />);
    const progress = await screen.findByTestId("vault-job-progress");
    expect(within(progress).getByText("Preparing the preview")).toBeTruthy();
    expect(screen.getByTestId("vault-restore-cancel")).toBeTruthy();
  });

  it("explains the preview: matches, dependencies, files, the estimate and what can't be restored", async () => {
    const items = [
      planItem({ status: "matches", action: "skip", match: { method: "isrc" }, media: { files: 2, available: 1, bytes: 10_485_760, unavailable: { object_missing: 1 }, reconcile: "/collections/missing" } }),
      planItem({ key: `playlist:${R_IDS.playlist}`, type: "playlist", id: R_IDS.playlist, label: "Road trip", dependencies: [{ type: "recording", status: "missing", count: 3, ids: ["a", "b", "c"] }] }),
      planItem({ key: `workflow:${R_IDS.workflow}`, type: "workflow", id: R_IDS.workflow, label: "Tag new", rows: {} }),
      planItem({ key: "music_video:v", type: "music_video", id: "v", label: "", status: "unsupported", action: "none", reason: "Music videos can't be restored from recovery points in this version." }),
    ];
    binFake.on("GET", ONE, restore({ preview: previewReady({ items }) }));
    wrap(<RestoreDetail id={R_IDS.restore} />);
    expect(await screen.findByText("It matches a current recording by the same ISRC.")).toBeTruthy();
    expect(screen.getByText(/1 file can’t be: its stored copy is missing/)).toBeTruthy();
    // the server's reconcile value isn't a website route: the website's missing recordings page stands in
    expect(screen.getByRole("link", { name: "Missing recordings" }).getAttribute("href")).toBe("/collections/missing");
    expect(screen.getByText(/3 recordings it holds are gone now/)).toBeTruthy();
    expect(screen.getByText("Restored workflows come back turned off, waiting for your review in Flow.")).toBeTruthy();
    expect(screen.getByTestId("vault-restore-estimate").textContent).toMatch(/Transfer cost: not estimated/);
    const unsupported = screen.getByRole("heading", { name: "Can’t be restored" }).closest("section") as HTMLElement;
    expect(within(unsupported).getByText(/Music videos can't be restored/)).toBeTruthy();
  });

  it("says when the backup's database can't be opened", async () => {
    binFake.on("GET", ONE, restore({ preview: previewReady({ staging: { needed: true, available: false, reason: "no_createdb", message: "The database role may not create databases." } }) }));
    wrap(<RestoreDetail id={R_IDS.restore} />);
    expect(await screen.findByText("The database role may not create databases.")).toBeTruthy();
  });

  it("needs a decision for each conflict with “ask”, then starts with them", async () => {
    const exists = planItem({ status: "exists", action: "ask" });
    binFake.on("GET", ONE, restore({ conflict_policy: "ask", preview: previewReady({ items: [exists], needs_decisions: true }) }));
    binFake.on("POST", "/vault/restores", { job: { id: R_IDS.job, status: "queued" }, restore: restore({ state: "ready" }) });
    wrap(<RestoreDetail id={R_IDS.restore} />);
    const run = await screen.findByTestId("vault-restore-run");
    expect((run as HTMLButtonElement).disabled).toBe(true);
    expect(screen.getByText("1 conflict still needs a decision.")).toBeTruthy();
    expect(screen.getByLabelText("What to do with “Both Sides Now”")).toBeTruthy();
  });

  it("starts a restore without conflicts, and explains a refusal", async () => {
    binFake.on("GET", ONE, restore());
    binFake.on("POST", "/vault/restores", () => {
      throw conflict("This preview has expired; preview the restore again.", { reason: "expired" });
    });
    wrap(<RestoreDetail id={R_IDS.restore} />);
    fireEvent.click(await screen.findByTestId("vault-restore-run"));
    expect(await screen.findByText(/This preview has expired \(previews last an hour\)/)).toBeTruthy();
    expect(binFake.sent("POST", "/vault/restores")[0]?.body).toEqual({ restore_id: R_IDS.restore, decisions: {} });
  });

  it("says “protecting first” while Vault protects what the restore changes", async () => {
    binFake.on("GET", ONE, restore());
    let calls = 0;
    binFake.on("POST", "/vault/restores", () => {
      calls += 1;
      if (calls === 1) throw protectionPending();
      return new Promise(() => undefined);
    });
    wrap(<RestoreDetail id={R_IDS.restore} />);
    fireEvent.click(await screen.findByTestId("vault-restore-run"));
    expect(await screen.findByTestId("vault-protecting")).toBeTruthy();
    expect(binFake.sent("POST", "/vault/restores").map((c) => c.options?.waitForProtection)).toEqual([false, true]);
  });

  it("shows a run's progress live", async () => {
    binFake.on("GET", ONE, restore({ state: "running", job_status: "running", job_step: "reapplying", results: { entities: {} } }));
    binFake.on("GET", `/vault/jobs/${R_IDS.job}`, JOB);
    wrap(<RestoreDetail id={R_IDS.restore} />);
    expect(await screen.findByText("Applying later deletions again")).toBeTruthy();
    expect(await screen.findByRole("progressbar", { name: /50%/ })).toBeTruthy();
  });

  it("shows the results, the deletions applied again, and undoes the restore", async () => {
    binFake.on(
      "GET",
      ONE,
      restore({
        state: "partial",
        started_at: AT,
        finished_at: AT,
        duration_s: 75,
        results: {
          entities: {
            [`recording:${R_IDS.track}`]: { outcome: "replaced", live_id: R_IDS.track, media_counts: { restored: 1, unavailable: 1 }, media: [{ audio_file_id: "f1", outcome: "unavailable", reason: "not_in_point" }] },
            [`playlist:${R_IDS.playlist}`]: { outcome: "failed", reason: "The playlist's owner is gone." },
          },
          reapplied: { records: 2, rows: 5 },
        },
        preview: previewReady({ items: [planItem(), planItem({ key: `playlist:${R_IDS.playlist}`, type: "playlist", id: R_IDS.playlist, label: "Road trip" })] }),
      }),
    );
    binFake.on("POST", `${ONE}/undo`, () => {
      throw conflict("This restore didn't change anything that existed, so there is nothing to put back.", { reason: "nothing_to_undo" });
    });
    wrap(<RestoreDetail id={R_IDS.restore} />);
    const results = await screen.findAllByTestId("vault-restore-result");
    expect(within(results[0] as HTMLElement).getByRole("link", { name: "Both Sides Now" }).getAttribute("href")).toBe(`/tracks/${R_IDS.track}`);
    expect(within(results[0] as HTMLElement).getByText("Replaced with the backup’s version")).toBeTruthy();
    expect(within(results[0] as HTMLElement).getByText("Files: 1 restored, 1 unavailable")).toBeTruthy();
    expect(within(results[1] as HTMLElement).getByText("The playlist's owner is gone.")).toBeTruthy();
    expect(screen.getByText(/2 later permanent deletions applied again \(5 rows removed\)/)).toBeTruthy();
    expect(screen.getByText("1 min 15 s")).toBeTruthy();
    fireEvent.click(screen.getByTestId("vault-restore-undo"));
    fireEvent.click(await screen.findByRole("button", { name: "Undo restore" }));
    expect(await screen.findByText(/nothing to put back/)).toBeTruthy();
  });

  it("shows an undone restore", async () => {
    binFake.on("GET", ONE, restore({ state: "completed", results: { entities: {}, undone_at: AT, undo: [{ entity_type: "playlist", entity_id: "p", inserted: 3 }] } }));
    wrap(<RestoreDetail id={R_IDS.restore} />);
    expect((await screen.findByTestId("vault-restore-undone")).textContent).toMatch(/1 thing put back/);
    expect(screen.queryByTestId("vault-restore-undo")).toBeNull();
  });

  it("prepares an expired preview again", async () => {
    binFake.on("GET", ONE, restore({ state: "expired" }));
    binFake.on("POST", "/vault/restores/preview", restore({ id: "r-new", preview: { state: "preparing" } }));
    wrap(<RestoreDetail id={R_IDS.restore} />);
    fireEvent.click(await screen.findByRole("button", { name: "Preview again" }));
    await waitFor(() => expect(push).toHaveBeenCalledWith("/vault/restores/r-new"));
    expect(binFake.sent("POST", "/vault/restores/preview")[0]?.body).toMatchObject({ point_id: R_IDS.point, conflict_policy: "missing_only" });
    expect(screen.queryByTestId("vault-restore-run")).toBeNull();
  });

  it("says when a restore can't be found", async () => {
    binFake.on("GET", ONE, () => {
      throw new ApiError({ status: 404, code: "not_found", message: "Restore not found." });
    });
    wrap(<RestoreDetail id={R_IDS.restore} />);
    expect(await screen.findByText("Couldn’t load this restore")).toBeTruthy();
  });
});
