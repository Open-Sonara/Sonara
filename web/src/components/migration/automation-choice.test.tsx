import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import { ApprovalPanel } from "./preview";
import { fake, IDS, jobView, plan, preview } from "./test-fixtures";
import { MatchingStep } from "./wizard/setup-steps";

let permissions: string[] = ["migration.use"];
const toasts = vi.hoisted(() => ({ success: vi.fn(), error: vi.fn(), message: vi.fn() }));

vi.mock("next/navigation", () => ({ useRouter: () => ({ push: vi.fn(), replace: vi.fn() }), useSearchParams: () => new URLSearchParams(), usePathname: () => "/migration/new", useParams: () => ({}) }));
vi.mock("sonner", () => ({ toast: toasts }));
vi.mock("@/lib/auth/auth-provider", () => ({ useCurrentUser: () => ({ id: IDS.me, permissions }), useAuth: () => ({ user: { id: IDS.me, permissions } }) }));
vi.mock("@/lib/api/client", async (original) => {
  const actual = await original<typeof import("@/lib/api/client")>();
  const { fakeClient } = await import("./test-fixtures");
  return { ...actual, ...fakeClient() };
});

function wrap(children: ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
  return render(<QueryClientProvider client={client}>{children}</QueryClientProvider>);
}

const ADMIN = ["migration.use", "migration.manage", "flow.use"];
const MINE = "0193a2b4-0000-7000-8000-0000000000f1";
const THEIRS = "0193a2b4-0000-7000-8000-0000000000f2";
const ALL = "Let every automation react: workflows, modules and webhooks";

function workflows() {
  fake.on("GET", "/flow/workflows?scope=all", {
    items: [
      { id: MINE, name: "Tag new imports", owner: { id: IDS.me, name: "Me" }, scope: "personal" },
      { id: THEIRS, name: "Their workflow", owner: { id: IDS.admin, name: "Admin" }, scope: "personal" },
    ],
  });
}

async function options(name: string): Promise<string[]> {
  await userEvent.click(screen.getByRole("combobox", { name }));
  const names = screen.getAllByRole("option").map((o) => o.textContent ?? "");
  await userEvent.keyboard("{Escape}");
  return names;
}

beforeAll(() => {
  // Radix selects in jsdom
  Element.prototype.hasPointerCapture ??= () => false;
  Element.prototype.releasePointerCapture ??= () => undefined;
  Element.prototype.scrollIntoView ??= () => undefined;
});

beforeEach(() => {
  permissions = ["migration.use"];
  fake.reset();
  vi.clearAllMocks();
});

describe("the wizard's matching step", () => {
  it("offers replacing playlists only to people who can approve it", async () => {
    wrap(<MatchingStep plan={plan({ playlist_conflict: "replace" })} source={null} advance={vi.fn()} busy={false} />);
    const conflicts = await options("When a playlist with the same name already exists");
    expect(conflicts).not.toContain("Replace the existing playlist");
    expect(conflicts).toContain("Merge into the existing playlist");
    expect(screen.queryByText(/administrator/)).not.toBeInTheDocument();
    // a plan saved with replace earlier starts at keep both
    expect(screen.getByRole("combobox", { name: "When a playlist with the same name already exists" })).toHaveTextContent("Keep both");
    expect(await options("Automations while importing")).toEqual(["Hold them back: nothing reacts to imported data", "Hold them back and offer them for approval afterwards"]);
  });

  it("offers replacing to administrators, and says letting everything react is chosen when approving", async () => {
    permissions = ADMIN;
    workflows();
    const advance = vi.fn();
    wrap(<MatchingStep plan={plan({ playlist_conflict: "replace" })} source={null} advance={advance} busy={false} />);
    expect(await options("When a playlist with the same name already exists")).toContain("Replace the existing playlist");
    expect(screen.getByText("Replacing is listed in the preview, and you confirm it when approving.")).toBeInTheDocument();
    expect(screen.getByText(/Letting every automation react is chosen when approving\./)).toBeInTheDocument();
    expect(await options("Automations while importing")).not.toContain(ALL);
    await userEvent.click(screen.getByRole("button", { name: "Continue" }));
    expect(advance).toHaveBeenCalledWith({ playlist_conflict: "replace", automation_policy: { mode: "suppress" } });
  });

  it("lets only the workflows you choose react, listed by name", async () => {
    permissions = ["migration.use", "flow.use"];
    workflows();
    const advance = vi.fn();
    wrap(<MatchingStep plan={plan()} source={null} advance={advance} busy={false} />);
    await waitFor(() => expect(fake.sent("GET", "/flow/workflows?scope=all")).toHaveLength(1));
    await userEvent.click(screen.getByRole("combobox", { name: "Automations while importing" }));
    await userEvent.click(await screen.findByRole("option", { name: "Let only the workflows I choose react" }));
    const list = screen.getByTestId("automation-workflows");
    expect(within(list).queryByText("Their workflow")).not.toBeInTheDocument();
    expect(within(list).getByText("Choose at least one workflow.")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Continue" })).toBeDisabled();
    await userEvent.click(within(list).getByRole("checkbox", { name: "Tag new imports" }));
    await userEvent.click(screen.getByRole("button", { name: "Continue" }));
    expect(advance).toHaveBeenCalledWith({ playlist_conflict: "separate", automation_policy: { mode: "allow_selected", workflow_ids: [MINE] } });
  });
});

describe("approving", () => {
  const ready = () => jobView({ state: "ready", waiting_for: "approval", approved_at: null, step: "preview", automation_policy: { mode: "defer" } });

  it("sends the automation choice, starting from the plan's", async () => {
    fake.on("POST", `/migration/jobs/${IDS.job}/approve`, jobView());
    wrap(<ApprovalPanel job={ready()} preview={preview()} canManage={false} />);
    expect(screen.getByRole("combobox", { name: "Automations while importing" })).toHaveTextContent("Hold them back and offer them for approval afterwards");
    expect(await options("Automations while importing")).not.toContain(ALL);
    await userEvent.click(within(screen.getByTestId("approval-panel")).getByRole("button", { name: /Approve/ }));
    await waitFor(() => expect(fake.sent("POST", `/migration/jobs/${IDS.job}/approve`)).toHaveLength(1));
    expect(fake.sent("POST", `/migration/jobs/${IDS.job}/approve`)[0].body).toMatchObject({ preview_fingerprint: "fp-1", automation_policy: { mode: "defer" } });
  });

  it("lets an administrator let every automation react", async () => {
    permissions = ADMIN;
    workflows();
    fake.on("POST", `/migration/jobs/${IDS.job}/approve`, jobView());
    wrap(<ApprovalPanel job={ready()} preview={preview()} canManage />);
    await userEvent.click(screen.getByRole("combobox", { name: "Automations while importing" }));
    await userEvent.click(await screen.findByRole("option", { name: ALL }));
    await userEvent.click(within(screen.getByTestId("approval-panel")).getByRole("button", { name: /Approve/ }));
    await waitFor(() => expect(fake.sent("POST", `/migration/jobs/${IDS.job}/approve`)).toHaveLength(1));
    expect(fake.sent("POST", `/migration/jobs/${IDS.job}/approve`)[0].body).toMatchObject({ automation_policy: { mode: "allow_all" } });
  });

  it("tells someone without migration.manage how to change a preview that replaces something", () => {
    const destructive = preview({ destructive: [{ category: "playlists", operation: "replace_playlists", text: "Replaces 2 playlists." }] });
    wrap(<ApprovalPanel job={ready()} preview={destructive} canManage={false} />);
    expect(screen.queryByTestId("approval-panel")).not.toBeInTheDocument();
    const note = screen.getByTestId("approval-needs-manage");
    expect(note).toHaveTextContent("needs the migration.manage permission");
    expect(note).toHaveTextContent("merge, append or keep separate");
    expect(note).not.toHaveTextContent("an administrator must approve it");
  });
});
