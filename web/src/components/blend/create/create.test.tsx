import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "@/lib/api/errors";
import { BLEND_ID, blendDetail } from "@/lib/blend/fixtures";
import { blendOptions, SWITCH_IDS } from "@/lib/blend/w1-fixtures";
import { CreatePage } from "./create-page";

const push = vi.fn();
const { blends, people } = vi.hoisted(() => ({
  blends: { options: vi.fn(), preferences: vi.fn(), create: vi.fn() },
  people: { search: vi.fn(), invite: vi.fn(), preview: vi.fn() },
}));

vi.mock("next/navigation", () => ({ useRouter: () => ({ push, replace: vi.fn() }), usePathname: () => "/blends/new", useSearchParams: () => new URLSearchParams() }));
vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));
vi.mock("@/lib/auth/auth-provider", () => ({ useCurrentUser: () => ({ id: "me", permissions: ["library.stream", "blend.use"] }) }));
vi.mock("@/lib/blend/api", async (original) => {
  const actual = await original<typeof import("@/lib/blend/api")>();
  return { ...actual, blendsApi: { ...actual.blendsApi, ...blends } };
});
vi.mock("@/lib/blend/people", async (original) => {
  const actual = await original<typeof import("@/lib/blend/people")>();
  return { ...actual, peopleApi: { ...actual.peopleApi, ...people } };
});

function wrap(node: ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, retryDelay: 0 } } });
  return render(<QueryClientProvider client={client}>{node}</QueryClientProvider>);
}

const own = Object.fromEntries(SWITCH_IDS.map((id) => [id, id !== "history"]));

beforeEach(() => {
  push.mockReset();
  for (const fn of [...Object.values(blends), ...Object.values(people)]) fn.mockReset();
  blends.options.mockResolvedValue(blendOptions());
  blends.preferences.mockResolvedValue({ allow_invites: true, sharing: own, notify: {}, quiet_hours: { enabled: false, start: "22:00", end: "08:00" }, modules: [] });
  people.preview.mockResolvedValue({ status: "ready", message: "This is what the Blend gets." });
});

const next = () => userEvent.click(screen.getByTestId("blend-new-next"));

describe("New Blend", () => {
  it("goes through the steps, keeps what was entered, starts the Blend, then invites", async () => {
    blends.create.mockResolvedValue(blendDetail({ name: "Road trip", participants: 1 }));
    people.search.mockResolvedValue({ items: [{ id: "u-ben", username: "ben", name: "Ben" }] });
    people.invite.mockResolvedValue({ invitation: {}, token: null, path: null });
    wrap(<CreatePage />);
    await screen.findByTestId("blend-new");
    await next();
    expect(await screen.findByText("Give the Blend a name.")).toBeInTheDocument();
    await userEvent.type(screen.getByTestId("blend-new-name"), "Road trip");
    await next();
    expect(screen.getByRole("heading", { name: "People" })).toHaveFocus();
    await userEvent.type(screen.getByLabelText("Find people on this server"), "ben");
    await userEvent.click(await screen.findByRole("button", { name: "Add Ben" }));
    expect(screen.getByTestId("blend-new-person")).toHaveTextContent("Ben");
    await next();
    expect(screen.getByTestId("blend-rules-essential")).toBeInTheDocument();
    await next();
    // what I share starts as joining would: asked for and allowed by my defaults
    expect(screen.getByTestId("blend-switch-artists")).toBeChecked();
    expect(screen.getByTestId("blend-switch-history")).not.toBeChecked();
    expect(screen.getByTestId("blend-switch-modules")).not.toBeChecked();
    await userEvent.click(screen.getByTestId("blend-switch-genres"));
    // back and forth loses nothing
    await userEvent.click(screen.getByRole("button", { name: "1. Type" }));
    expect(screen.getByTestId("blend-new-name")).toHaveValue("Road trip");
    for (let i = 0; i < 4; i++) await next();
    const review = screen.getByTestId("blend-new-review");
    expect(review).toHaveTextContent("Ben (participant)");
    expect(within(review).getByText("Road trip")).toBeInTheDocument();
    expect(blends.create).not.toHaveBeenCalled();
    await userEvent.click(screen.getByTestId("blend-new-create"));
    await waitFor(() => expect(blends.create).toHaveBeenCalledTimes(1));
    const body = blends.create.mock.calls[0][0];
    expect(body).toMatchObject({ name: "Road trip", type: "group", timezone: "UTC", settings: {} });
    expect(Object.keys(body.choices.sharing).sort()).toEqual([...SWITCH_IDS].sort());
    expect(body.choices.sharing).toMatchObject({ artists: true, genres: false, history: false, modules: false });
    await waitFor(() => expect(people.invite).toHaveBeenCalledWith(BLEND_ID, { user_id: "u-ben", role: "participant", message: undefined }));
    const done = await screen.findByTestId("blend-created");
    expect(done).toHaveTextContent("Ben is invited and will be told.");
    expect(done).toHaveTextContent("The playlist is made when the first person joins.");
    expect(within(done).getByRole("link", { name: "Open the Blend" })).toHaveAttribute("href", `/blends/${BLEND_ID}`);
  });

  it("goes back to the step of a field the server refused, with its message", async () => {
    blends.create.mockRejectedValue(new ApiError({ status: 422, code: "validation_error", message: "No.", details: { fields: { "body.timezone": ["Choose a time zone, such as Europe/Berlin."] } } }));
    wrap(<CreatePage />);
    await userEvent.type(await screen.findByTestId("blend-new-name"), "Mine");
    for (let i = 0; i < 4; i++) await next();
    await userEvent.click(screen.getByTestId("blend-new-create"));
    expect(await screen.findByText("Choose a time zone, such as Europe/Berlin.")).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Type" })).toBeInTheDocument();
    expect(screen.getByTestId("blend-new-name")).toHaveValue("Mine");
  });

  it("says so to someone who can't start Blends", async () => {
    blends.options.mockResolvedValue(blendOptions({ can_create: false }));
    wrap(<CreatePage />);
    expect(await screen.findByText("You can’t start Blends")).toBeInTheDocument();
  });
});
