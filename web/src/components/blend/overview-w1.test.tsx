import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { toast } from "sonner";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "@/lib/api/errors";
import { BLEND_ID, blendAccess, blendDetail, blendItem, blendRow } from "@/lib/blend/fixtures";
import type { BlendDetail } from "@/lib/blend/types";
import { blendOffer, blendOptions } from "@/lib/blend/w1-fixtures";
import { BlendList } from "./blend-list";
import { BlendOverview } from "./blend-overview";

let current: BlendDetail = blendDetail();
const { blends, people, refresh, play } = vi.hoisted(() => ({
  blends: { options: vi.fn(), list: vi.fn(), tracks: vi.fn(), restore: vi.fn() },
  people: { mine: vi.fn() },
  refresh: vi.fn(),
  play: vi.fn(),
}));

vi.mock("next/navigation", () => ({ useRouter: () => ({ push: vi.fn(), replace: vi.fn() }), usePathname: () => "/blends" }));
vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));
vi.mock("@/lib/auth/auth-provider", () => ({ useCurrentUser: () => ({ id: "me", permissions: ["library.stream", "blend.use"] }) }));
vi.mock("@/components/blend/blend-shell", () => ({ useBlend: () => current }));
vi.mock("@/lib/blend/api", async (original) => {
  const actual = await original<typeof import("@/lib/blend/api")>();
  return { ...actual, blendsApi: { ...actual.blendsApi, ...blends } };
});
vi.mock("@/lib/blend/people", async (original) => {
  const actual = await original<typeof import("@/lib/blend/people")>();
  return { ...actual, peopleApi: { ...actual.peopleApi, ...people } };
});
vi.mock("@/lib/blend/actions", async (original) => {
  const actual = await original<typeof import("@/lib/blend/actions")>();
  return { ...actual, refreshApi: { refresh } };
});
vi.mock("@/lib/blend/items", async (original) => {
  const actual = await original<typeof import("@/lib/blend/items")>();
  return { ...actual, playItems: play };
});

function wrap(node: ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, retryDelay: 0 } } });
  return render(<QueryClientProvider client={client}>{node}</QueryClientProvider>);
}

const head = { id: "s", number: 2, kind: "generated", title: null, trigger: "schedule", trigger_label: "Scheduled refresh", mode: null, weighting: null, created_at: "2026-12-10T10:00:00Z", current: true, current_from: null, current_to: null, keep: false, period: null, coverage: null, tracks: 2, new: 5, left: 3, duration_ms: null, warnings: [] };

beforeEach(() => {
  current = blendDetail();
  for (const fn of [...Object.values(blends), ...Object.values(people), refresh, play]) fn.mockReset();
  vi.mocked(toast.error).mockReset();
  blends.options.mockResolvedValue(blendOptions());
  people.mine.mockResolvedValue({ items: [] });
});

describe("the Overview's quick actions and state", () => {
  it("plays the playlist, asks for a new one, and says when that's too soon", async () => {
    current = blendDetail({ has_playlist: true, outdated: ["join"] });
    blends.tracks.mockResolvedValue({ items: [blendItem(1), blendItem(2)], hidden: 0, skipped: 0, warnings: [], snapshot: head, shares: null });
    refresh.mockRejectedValueOnce(new ApiError({ status: 409, code: "blend_refresh_too_soon", message: "No.", details: { retry_at: "2026-12-17T12:00:00Z" } })).mockResolvedValue({ job: {} });
    wrap(<BlendOverview />);
    const actions = await screen.findByTestId("blend-quick-actions");
    await waitFor(() => expect(within(actions).getByTestId("blend-play")).toBeEnabled());
    await userEvent.click(within(actions).getByTestId("blend-play"));
    expect(play).toHaveBeenCalledWith(expect.any(Array), undefined, { blendId: BLEND_ID });
    await userEvent.click(within(actions).getByTestId("blend-refresh"));
    await waitFor(() => expect(toast.error).toHaveBeenCalledWith(expect.stringMatching(/^A new playlist was made a moment ago\. You can ask for the next one from /)));
    expect(await screen.findByTestId("blend-changed")).toHaveTextContent("The last playlist brought 5 new tracks; 3 left. Changed since the last playlist: someone joined.");
    expect(within(actions).getByRole("link", { name: "Invite" })).toHaveAttribute("href", `/blends/${BLEND_ID}/participants?invite=1`);
    expect(within(actions).queryByTestId("blend-overview-leave")).toBeNull(); // the owner hands it over first
  });

  it("says the playlist comes with the first person who joins, and asks to confirm again when the Blend asks for more", async () => {
    const base = blendDetail({ participants: 1, role: "participant", access: blendAccess(["view", "vote"]) });
    current = { ...base, me: base.me && { ...base.me, consent_outdated: true } };
    wrap(<BlendOverview />);
    expect(await screen.findByTestId("blend-waiting")).toHaveTextContent("The playlist is made when the first person joins.");
    const again = screen.getByTestId("blend-confirm-again");
    expect(within(again).getByRole("link", { name: "Look at it in My privacy" })).toHaveAttribute("href", `/blends/${BLEND_ID}/privacy`);
    expect(screen.getByTestId("blend-overview-leave")).toBeInTheDocument();
    expect(screen.queryByTestId("blend-refresh")).toBeNull();
  });
});

describe("the list of Blends", () => {
  it("puts invitations waiting at the top and offers New Blend", async () => {
    const offer = blendOffer();
    people.mine.mockResolvedValue({ items: [{ invitation: offer.invitation, blend: offer.blend }] });
    blends.list.mockResolvedValue({ items: [blendRow()], next_cursor: null });
    wrap(<BlendList />);
    const waiting = await screen.findByTestId("blend-invitations-waiting");
    expect(waiting).toHaveTextContent("An invitation is waiting");
    expect(within(waiting).getByRole("link", { name: "Look and decide" })).toHaveAttribute("href", `/blends/invitations?blend=${BLEND_ID}`);
    expect(await screen.findByTestId("blend-new-link")).toHaveAttribute("href", "/blends/new");
  });

  it("lets the owner restore an archived Blend from the list", async () => {
    blends.list.mockResolvedValue({ items: [blendRow({ status: "archived", archived_at: "2026-12-10T10:00:00Z" }), blendRow({ id: "b2", name: "Not mine", status: "archived", access: blendAccess(["view"]) })], next_cursor: null });
    blends.restore.mockResolvedValue(blendDetail());
    wrap(<BlendList />);
    await userEvent.click(screen.getByRole("tab", { name: "Archived and ended" }));
    const [mine, theirs] = await screen.findAllByTestId("blend-row");
    expect(within(theirs).queryByRole("button", { name: /Restore/ })).toBeNull();
    await userEvent.click(within(mine).getByRole("button", { name: "Restore Road trip" }));
    await userEvent.click(await screen.findByTestId("blend-restore-confirm"));
    await waitFor(() => expect(blends.restore).toHaveBeenCalledWith(BLEND_ID, undefined));
  });
});
