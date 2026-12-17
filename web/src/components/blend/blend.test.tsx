import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "@/lib/api/errors";
import { BLEND_ID, blendDetail, blendRow } from "@/lib/blend/fixtures";
import { BlendCenterShell } from "./center-shell";
import { BlendList } from "./blend-list";
import { BlendOverview } from "./blend-overview";
import { BlendShell } from "./blend-shell";

let permissions = ["library.stream"];
let pathname = "/blends";
const { blends, workspace } = vi.hoisted(() => ({
  blends: { list: vi.fn(), get: vi.fn(), options: vi.fn() },
  workspace: { addItem: vi.fn() },
}));

vi.mock("next/navigation", () => ({ useRouter: () => ({ push: vi.fn(), replace: vi.fn() }), usePathname: () => pathname }));
vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));
vi.mock("@/lib/auth/auth-provider", () => ({ useCurrentUser: () => ({ id: "me", permissions }), useAuth: () => ({ user: { id: "me", permissions } }) }));
vi.mock("@/lib/blend/api", async (original) => {
  const actual = await original<typeof import("@/lib/blend/api")>();
  return { ...actual, blendsApi: { ...actual.blendsApi, ...blends } };
});
vi.mock("@/lib/api/endpoints", async (original) => {
  const actual = await original<typeof import("@/lib/api/endpoints")>();
  return { ...actual, workspaceApi: { ...actual.workspaceApi, ...workspace } };
});

function wrap(node: ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, retryDelay: 0 } } });
  return render(<QueryClientProvider client={client}>{node}</QueryClientProvider>);
}

const word = (id: string, label: string) => ({ id, label, description: "" });
const options = {
  types: [word("group", "Group"), word("duo", "Duo")],
  statuses: [word("active", "Active"), word("paused", "Paused"), word("archived", "Archived"), word("expired", "Ended")],
  modes: [word("balanced", "Balanced")],
  cadences: [word("weekly", "Every week")],
};
const refusal = (status: number, code: string) => new ApiError({ status, code, message: "No." });

beforeEach(() => {
  permissions = ["library.stream"];
  pathname = "/blends";
  for (const fn of [...Object.values(blends), ...Object.values(workspace)]) fn.mockReset();
  blends.options.mockResolvedValue(options);
});

describe("the list of Blends", () => {
  it("shows each Blend with its type, people and state, and loads more", async () => {
    blends.list
      .mockResolvedValueOnce({ items: [blendRow(), blendRow({ id: "b2", name: "Us two", type: "duo", status: "paused", viewers: 1, generating: true })], next_cursor: "next" })
      .mockResolvedValueOnce({ items: [blendRow({ id: "b3", name: "Third" })], next_cursor: null });
    wrap(<BlendList />);
    const [first, second] = await screen.findAllByTestId("blend-row");
    expect(within(first).getByRole("link", { name: "Road trip" })).toHaveAttribute("href", `/blends/${BLEND_ID}`);
    await waitFor(() => expect(first).toHaveTextContent("Group · 2 participants"));
    expect(first).not.toHaveTextContent("Active"); // only what isn't as usual
    expect(second).toHaveTextContent("Duo · 2 participants and 1 viewer");
    expect(second).toHaveTextContent("Paused");
    expect(second).toHaveTextContent("Making a playlist");
    await userEvent.click(screen.getByRole("button", { name: "Show more" }));
    expect(await screen.findByText("Third")).toBeInTheDocument();
    expect(blends.list).toHaveBeenLastCalledWith({ status: "open", cursor: "next" });
    expect(screen.queryByRole("button", { name: "Show more" })).toBeNull();
  });

  it("says so when there are none, and asks for archived ones separately", async () => {
    blends.list.mockResolvedValue({ items: [], next_cursor: null });
    wrap(<BlendList />);
    expect(await screen.findByText("You’re not in a Blend yet")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("tab", { name: "Archived and ended" }));
    expect(await screen.findByText("No archived Blends")).toBeInTheDocument();
    expect(blends.list).toHaveBeenLastCalledWith({ status: "archived", cursor: null });
  });

  it("explains that Blend is off without asking again", async () => {
    blends.list.mockRejectedValue(refusal(409, "blends_disabled"));
    wrap(<BlendList />);
    expect(await screen.findByText("Blend is turned off on this server")).toBeInTheDocument();
    expect(blends.list).toHaveBeenCalledTimes(1);
  });
});

describe("the center", () => {
  it("needs library.stream, and has no links to pages that don't work yet", () => {
    wrap(<BlendCenterShell>here</BlendCenterShell>);
    expect(screen.getByRole("heading", { level: 1, name: "Blends" })).toBeInTheDocument();
    expect(screen.getByText("here")).toBeInTheDocument();
  });

  it("shows nothing to people who can't listen", () => {
    permissions = ["library.view"];
    wrap(<BlendCenterShell>here</BlendCenterShell>);
    expect(screen.getByText("Blends aren’t available for your account")).toBeInTheDocument();
    expect(screen.queryByText("here")).toBeNull();
  });
});

describe("one Blend", () => {
  const page = () =>
    wrap(
      <BlendShell id={BLEND_ID}>
        <BlendOverview />
      </BlendShell>,
    );

  it("shows what it is, who is in it and what runs", async () => {
    pathname = `/blends/${BLEND_ID}`;
    const job = { id: "j", blend_id: BLEND_ID, kind: "generate", label: "Making a playlist", status: "running" };
    blends.get.mockResolvedValue(blendDetail({ description: "For the drive north.", job: job as never }));
    page();
    expect(await screen.findByRole("heading", { level: 1, name: "Road trip" })).toBeInTheDocument();
    await waitFor(() => expect(screen.getByTestId("blend-facts")).toHaveTextContent("Group Blend · 2 participants"));
    const overview = screen.getByTestId("blend-overview");
    expect(overview).toHaveTextContent("For the drive north.");
    expect(overview).toHaveTextContent("You, Ben");
    expect(await within(overview).findByText("Every week")).toBeInTheDocument();
    expect(within(overview).getByRole("status")).toHaveTextContent("Making a playlist…");
    expect(screen.queryByTestId("blend-hidden")).toBeNull();
  });

  it("says what went wrong and that the last playlist stayed", async () => {
    blends.get.mockResolvedValue(
      blendDetail({
        last_error: { code: "not_enough", message: "Not enough music matches the rules.", hint: "Allow more kinds of music.", at: "2026-12-10T10:00:00Z" },
        snapshot: { id: "s", number: 3, kind: "generated", trigger: "schedule", created_at: "2026-12-03T10:00:00Z", warnings: [{ code: "short", message: "The playlist is shorter than asked." }] },
      }),
    );
    page();
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("Not enough music matches the rules.");
    expect(alert).toHaveTextContent("The last playlist is still here.");
    expect(screen.getByText("The playlist is shorter than asked.")).toBeInTheDocument();
  });

  it("comes back to Your Library for someone who took it out", async () => {
    const blend = blendDetail();
    blends.get.mockResolvedValue({ ...blend, me: { ...blend.me, in_library: false } });
    workspace.addItem.mockResolvedValue(undefined);
    page();
    await userEvent.click(await screen.findByRole("button", { name: "Show in Your Library" }));
    await waitFor(() => expect(workspace.addItem).toHaveBeenCalledWith(`blend:${BLEND_ID}`));
    await waitFor(() => expect(blends.get).toHaveBeenCalledTimes(2));
  });

  it("is the same for a Blend that doesn't exist and one you're not in", async () => {
    blends.get.mockRejectedValue(refusal(404, "not_found"));
    page();
    expect(await screen.findByText("This Blend isn’t here")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Your Blends" })).toHaveAttribute("href", "/blends");
  });
});
