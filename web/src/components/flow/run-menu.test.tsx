import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { sheetKit } from "@/components/library/menu-sheet";
import type { Permission } from "@/lib/api/types";
import { FlowRunItems } from "./run-menu";

const auth: { user: { id: string; permissions: Permission[] } | null } = { user: null };
const manual = vi.fn();
const run = vi.fn();
const push = vi.fn();
const toastSuccess = vi.fn();

vi.mock("@/lib/auth/auth-provider", () => ({ useAuth: () => auth }));
vi.mock("next/navigation", () => ({ useRouter: () => ({ push }) }));
vi.mock("sonner", () => ({ toast: { success: (...args: unknown[]) => toastSuccess(...args), warning: vi.fn(), error: vi.fn() } }));
vi.mock("@/lib/flow/api", async (original) => {
  const actual = await original<typeof import("@/lib/flow/api")>();
  return { ...actual, flowApi: { ...actual.flowApi, manual: (type: string) => manual(type), run: (id: string, body: unknown) => run(id, body) } };
});

function renderMenu() {
  return render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <ul>
        <FlowRunItems kit={sheetKit} entityType="album" entityId="album-1" />
      </ul>
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  auth.user = { id: "me", permissions: ["flow.use"] };
  manual.mockResolvedValue({ items: [{ id: "w1", name: "Tag the album" }] });
  run.mockResolvedValue({ id: "run-1", state: "running", reason: null });
});

describe("Run workflow in item menus", () => {
  it("lists the manual workflows for this kind of item and runs one on it, with a link to the execution", async () => {
    renderMenu();
    await userEvent.setup().click(await screen.findByRole("button", { name: "Run workflow" }));
    expect(manual).toHaveBeenCalledWith("album");
    await userEvent.setup().click(screen.getByRole("button", { name: "Tag the album" }));
    await waitFor(() => expect(run).toHaveBeenCalledWith("w1", { entity_type: "album", entity_id: "album-1" }));
    await waitFor(() => expect(toastSuccess).toHaveBeenCalled());
    const [message, options] = toastSuccess.mock.calls[0] as [string, { action: { label: string; onClick: () => void } }];
    expect(message).toBe("“Tag the album” started");
    options.action.onClick();
    expect(push).toHaveBeenCalledWith("/flow/runs/run-1");
  });

  it("is hidden when there's nothing to run", async () => {
    manual.mockResolvedValue({ items: [] });
    renderMenu();
    await waitFor(() => expect(manual).toHaveBeenCalled());
    expect(screen.queryByRole("button", { name: "Run workflow" })).toBeNull();
  });

  it("is hidden, and asks nothing, without flow.use", async () => {
    auth.user = { id: "me", permissions: ["library.view", "flow.manage"] };
    renderMenu();
    await new Promise((resolve) => setTimeout(resolve, 20));
    expect(manual).not.toHaveBeenCalled();
    expect(screen.queryByRole("button", { name: "Run workflow" })).toBeNull();
  });
});
