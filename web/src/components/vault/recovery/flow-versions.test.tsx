import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import type { ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { FlowWorkflow } from "@/lib/flow/types";
import type { FlowVersionCompare, FlowVersionRestoreResult } from "@/lib/vault/revisions";
import { FlowVersionsDialog } from "./flow-versions";
import { BIN_IDS, binFake, conflict } from "./recycle-fixtures";

let permissions: string[] = ["vault.use"];

vi.mock("next/navigation", () => ({ useRouter: () => ({ push: vi.fn(), replace: vi.fn() }), useSearchParams: () => new URLSearchParams(), usePathname: () => "/flow/w1", useParams: () => ({}) }));
vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn(), message: vi.fn() } }));
vi.mock("@/lib/auth/auth-provider", () => ({ useCurrentUser: () => ({ id: BIN_IDS.me, permissions }), useAuth: () => ({ user: { id: BIN_IDS.me, permissions }, features: null }) }));
vi.mock("@/lib/api/client", async (original) => {
  const actual = await original<typeof import("@/lib/api/client")>();
  const { binClient } = await import("./recycle-fixtures");
  return { ...actual, ...binClient() };
});

const workflow = { id: "w1", name: "Tidy up", version: 3, enabled: true } as unknown as FlowWorkflow;

const versions = {
  items: [
    { number: 2, created_at: "2026-11-20T10:00:00Z", created_by: { id: BIN_IDS.me, name: "Zoey" } },
    { number: 3, created_at: "2026-12-01T10:00:00Z", created_by: null },
  ],
};

const compare: FlowVersionCompare = {
  workflow_id: "w1", a: 2, b: null, draft: true,
  nodes: {
    added: [{ node_id: "n3", type: "action.notify", label: "Tell me" }],
    removed: [],
    changed: [
      {
        node_id: "n1", type: "trigger.webhook", label: "Webhook",
        config: [{ key: "secret", secret: true }, { key: "limit", before: 5, after: 10 }],
        fields: [{ field: "label", before: "Hook", after: "Webhook" }],
        moved: true,
      },
    ],
  },
  edges: { added: [{ source: "n1", source_port: null, target: "n3", target_port: "in" }], removed: [] },
  variables: { added: ["count"], removed: [], changed: ["mode"] },
};

const restored: FlowVersionRestoreResult = {
  workflow_id: "w1", version: 2, draft_revision: 9, review_required: true, risky: true, enabled: false, turned_off: true,
  confirmations_turned_off: { n2: ["confirm_permanent"] },
  review: {
    permissions: ["library.manage"], permissions_missing: ["library.manage"],
    destructive: [{ node_id: "n2", label: "Delete files", message: "Turned off on import: confirm_permanent." }],
    external: [{ node_id: "n1", label: "Webhook", message: "Can be started from outside Sonara through its secret address." }],
    acquisition: [], modules_missing: [], needs_setup: [{ node_id: "n3", field: "playlist_id" }], scope: "personal",
    validation: { errors: [], warnings: [] },
  },
};

function wrap(children: ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
  return render(<QueryClientProvider client={client}>{children}</QueryClientProvider>);
}

function open(props: Partial<Parameters<typeof FlowVersionsDialog>[0]> = {}) {
  const onRestored = vi.fn();
  const beforeRestore = vi.fn(async () => true);
  wrap(<FlowVersionsDialog workflow={workflow} open onOpenChange={vi.fn()} readOnly={false} beforeRestore={beforeRestore} onRestored={onRestored} {...props} />);
  return { onRestored, beforeRestore };
}

describe("FlowVersionsDialog", () => {
  beforeEach(() => {
    binFake.reset();
    permissions = ["vault.use"];
    binFake.on("GET", "/flow/workflows/w1/versions", versions);
  });

  it("lists versions newest first and compares one with the draft, secrets hidden", async () => {
    binFake.on("GET", "/vault/revisions/flow/w1/versions/compare", compare);
    open();
    const rows = await screen.findAllByTestId("flow-version");
    expect(rows[0].textContent).toContain("Version 3");
    expect(within(rows[0]).getByText("Published")).toBeTruthy();
    expect(rows[1].textContent).toContain("by Zoey");
    fireEvent.click(within(rows[1]).getByRole("button", { name: "Compare version 2" }));
    const view = await screen.findByTestId("flow-compare");
    expect(binFake.sent("GET", "/vault/revisions/flow/w1/versions/compare")[0].query).toEqual({ a: 2, b: undefined });
    expect(within(view).getByTestId("flow-compare-added").textContent).toContain("Tell me");
    const changed = within(view).getByTestId("flow-compare-changed");
    expect(changed.textContent).toContain("Secret: changed (the value isn’t shown)");
    expect(changed.textContent).toContain("Limit: 5");
    expect(changed.textContent).toContain("Moved on the canvas");
    expect(within(view).getByTestId("flow-compare-edges-added").textContent).toContain("Webhook → Tell me (in)");
    expect(within(view).getByTestId("flow-compare-variables-added").textContent).toContain("count");
    expect(within(view).getByTestId("flow-compare-variables-changed").textContent).toContain("mode");
  });

  it("restores a version into the draft after asking to discard unpublished changes", async () => {
    binFake.on("POST", "/vault/revisions/flow/w1/versions/2/restore", (body: unknown) => {
      if ((body as { discard_draft: boolean }).discard_draft) return restored;
      throw conflict("The draft has changes that aren't published.", { reason: "draft_unpublished" });
    });
    const { onRestored, beforeRestore } = open();
    const rows = await screen.findAllByTestId("flow-version");
    fireEvent.click(within(rows[1]).getByRole("button", { name: "Restore… version 2" }));
    expect(screen.getByTestId("flow-version-restore").textContent).toContain("Nothing is published");
    fireEvent.click(screen.getByTestId("flow-version-restore-confirm"));
    expect(await screen.findByText("The draft has changes that aren’t published")).toBeTruthy();
    expect(beforeRestore).toHaveBeenCalledTimes(1);
    expect(onRestored).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "Discard the draft and restore" }));
    const review = await screen.findByTestId("flow-restore-review");
    expect(binFake.sent("POST", "/vault/revisions/flow/w1/versions/2/restore").map((c) => c.body)).toEqual([{ discard_draft: false }, { discard_draft: true }]);
    expect(onRestored).toHaveBeenCalledWith(restored);
    expect(review.textContent).toContain("Version 2 is in the draft");
    expect(within(review).getByText("The workflow was turned off")).toBeTruthy();
    expect(within(review).getByTestId("flow-review-confirmations").textContent).toContain("Delete files: confirm permanent");
    // the import wording of a turned-off step isn't repeated
    expect(within(review).queryByTestId("flow-review-destructive")).toBeNull();
    expect(within(review).getByTestId("flow-review-external").textContent).toContain("Webhook");
    expect(within(review).getByTestId("flow-review-setup").textContent).toContain("playlist id");
    expect(within(review).getByTestId("flow-review-permissions").textContent).toContain("library.manage");
    expect(screen.getByRole("button", { name: "Review the draft" })).toBeTruthy();
  });

  it("doesn't restore over changes that couldn't be saved", async () => {
    const beforeRestore = vi.fn(async () => false);
    open({ beforeRestore });
    const rows = await screen.findAllByTestId("flow-version");
    fireEvent.click(within(rows[0]).getByRole("button", { name: "Restore… version 3" }));
    fireEvent.click(screen.getByTestId("flow-version-restore-confirm"));
    expect(await screen.findByText("Your latest changes aren’t saved")).toBeTruthy();
    expect(beforeRestore).toHaveBeenCalled();
    expect(binFake.sent("POST", "/vault/revisions/flow/w1/versions/3/restore")).toHaveLength(0);
  });

  it("only compares for people who can't edit", async () => {
    open({ readOnly: true });
    const rows = await screen.findAllByTestId("flow-version");
    expect(within(rows[0]).getByRole("button", { name: "Compare version 3" })).toBeTruthy();
    expect(within(rows[0]).queryByRole("button", { name: /Restore/ })).toBeNull();
  });

  it("says when there are no versions, and needs vault.use", async () => {
    binFake.on("GET", "/flow/workflows/w1/versions", { items: [] });
    const first = wrap(<FlowVersionsDialog workflow={workflow} open onOpenChange={vi.fn()} readOnly={false} beforeRestore={async () => true} onRestored={vi.fn()} />);
    expect(await screen.findByText("No versions yet")).toBeTruthy();
    first.unmount();
    binFake.reset();
    permissions = [];
    wrap(<FlowVersionsDialog workflow={workflow} open onOpenChange={vi.fn()} readOnly={false} beforeRestore={async () => true} onRestored={vi.fn()} />);
    expect(screen.getByText("Versions isn’t available for your account")).toBeTruthy();
    await waitFor(() => expect(binFake.calls).toHaveLength(0));
  });
});
