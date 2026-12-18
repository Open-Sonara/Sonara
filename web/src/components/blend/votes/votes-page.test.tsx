import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { BLEND_ID, blendAccess, blendDetail, blendItem } from "@/lib/blend/fixtures";
import type { BlendDetail } from "@/lib/blend/types";
import type { Ballot, Exclusion, Suggestion, VoteRule } from "@/lib/blend/votes";
import { BlendVotesPage, ruleSentences } from "./votes-page";

let blend: BlendDetail;
const { blends, votes, toast } = vi.hoisted(() => ({
  blends: { options: vi.fn() },
  votes: { votes: vi.fn(), suggestions: vi.fn(), approve: vi.fn(), reject: vi.fn(), withdraw: vi.fn(), feedback: vi.fn(), exclusions: vi.fn(), removeExclusion: vi.fn(), exclude: vi.fn() },
  toast: { success: vi.fn(), error: vi.fn() },
}));
vi.mock("sonner", () => ({ toast }));
vi.mock("@/components/blend/blend-shell", () => ({ useBlend: () => blend }));
vi.mock("@/lib/library/play", async (original) => ({ ...(await original<typeof import("@/lib/library/play")>()), playTracks: vi.fn(() => true) }));
vi.mock("@/lib/blend/api", async (original) => {
  const actual = await original<typeof import("@/lib/blend/api")>();
  return { ...actual, blendsApi: { ...actual.blendsApi, ...blends } };
});
vi.mock("@/lib/blend/votes", async (original) => ({ ...(await original<typeof import("@/lib/blend/votes")>()), votesApi: votes }));

const rule = (over: Partial<VoteRule> = {}): VoteRule => ({
  enabled: true,
  rule: "majority",
  applies_to: "suggestions",
  open_days: 7,
  eligible: 3,
  needed: 2,
  can_react: true,
  can_veto: false,
  can_approve: true,
  anonymous: { allowed: true, always: false, note: "With three people voting, the others may guess that it was you." },
  ...over,
});
const ballot = (over: Partial<Ballot> = {}): Ballot => ({
  key: "t:t5",
  state: "open",
  votable: true,
  closes_at: "2026-12-24T10:00:00Z",
  totals: { likes: 0, loves: 0, dislikes: 0, skips: 0, more: 0, less: 0, vetoes: 0, approvals: 1, rejections: 1, eligible: 3 },
  you: { reaction: null, steer: null, veto: null, approval: null, anonymous: false, pending: false },
  named: [],
  ...over,
});
const suggestion = (over: Partial<Suggestion> = {}): Suggestion => ({
  id: "50000000-0000-4000-8000-000000000001",
  kind: "track",
  status: "pending",
  item: blendItem(5),
  replaces: null,
  note: "For Sunday mornings",
  by: null,
  created_at: "2026-12-16T10:00:00Z",
  closes_at: "2026-12-24T10:00:00Z",
  decided_at: null,
  decided_by: null,
  by_vote: false, // only a decided one was decided by the votes
  votes: ballot(),
  can_decide: false,
  can_withdraw: false,
  ...over,
});
const exclusion = (over: Partial<Exclusion> = {}): Exclusion => ({ id: "e1", kind: "artist", kind_label: "Artist", for: "me", ref: "a1", label: "Loud Band", until: null, pending: true, created_at: "2026-12-16T10:00:00Z", ...over });

function show() {
  return render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <BlendVotesPage />
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  for (const fn of [...Object.values(blends), ...Object.values(votes), ...Object.values(toast)]) fn.mockReset();
  blend = blendDetail({ has_playlist: true });
  blends.options.mockResolvedValue({ veto_rules: [{ id: "majority", label: "More than half must approve", description: "" }] });
  votes.votes.mockResolvedValue({ rule: rule(), items: [], hidden: 0 });
  votes.suggestions.mockImplementation(async (_id: string, status: string) => ({ items: status === "open" ? [suggestion()] : [], hidden: 0, by_vote: true, next_cursor: null }));
  votes.exclusions.mockResolvedValue({ items: [exclusion(), exclusion({ id: "e2", for: "blend", kind: "explicit", kind_label: "Explicit music", label: "Explicit music", ref: null, until: "2027-01-31", pending: false })], hidden: 1, can_configure: false });
});

describe("votes and suggestions", () => {
  it("says how the Blend decides", async () => {
    show();
    expect(await screen.findByText("More than half must approve.")).toBeInTheDocument();
    expect(screen.getByText("3 people vote; 2 votes decide.")).toBeInTheDocument();
    expect(within(screen.getByTestId("blend-rule")).getByText(/the others may guess that it was you/)).toBeInTheDocument();
  });

  it("shows an open suggestion without a name, how many more votes it needs and when voting ends, and votes without the name", async () => {
    votes.approve.mockResolvedValue(suggestion({ votes: ballot({ you: { reaction: null, steer: null, veto: null, approval: "approve", anonymous: true, pending: true } }) }));
    show();
    const card = await screen.findByTestId("blend-suggestion");
    expect(card).toHaveTextContent("Song t5 by Artist t5");
    expect(card).toHaveTextContent("without a name");
    expect(card).toHaveTextContent("“For Sunday mornings”");
    expect(card).toHaveTextContent("1 more approval is needed.");
    expect(card).toHaveTextContent("Voting ends Dec 24, 2026.");
    await userEvent.click(within(card).getByRole("checkbox", { name: "Without my name" }));
    await userEvent.click(within(card).getByRole("button", { name: "Approve" }));
    await waitFor(() => expect(votes.approve).toHaveBeenCalledWith(BLEND_ID, "50000000-0000-4000-8000-000000000001", true));
    expect(toast.success).toHaveBeenCalledWith("Your vote is saved. It counts with the next update.");
  });

  it("lets the one who suggested withdraw it, and the host decide where the host does", async () => {
    votes.suggestions.mockImplementation(async (_id: string, status: string) => ({ items: status === "open" ? [suggestion({ by_vote: false, can_decide: true, can_withdraw: true })] : [], hidden: 0, by_vote: false, next_cursor: null }));
    votes.withdraw.mockResolvedValue(suggestion({ status: "withdrawn" }));
    show();
    const card = await screen.findByTestId("blend-suggestion");
    expect(within(card).getByRole("button", { name: "Turn down" })).toBeInTheDocument();
    expect(within(card).queryByRole("checkbox", { name: "Without my name" })).toBeNull();
    await userEvent.click(within(card).getByRole("button", { name: "Withdraw" }));
    await waitFor(() => expect(votes.withdraw).toHaveBeenCalledWith(BLEND_ID, "50000000-0000-4000-8000-000000000001"));
  });

  it("lists what is left out, mine and the Blend's, and takes mine back", async () => {
    votes.removeExclusion.mockResolvedValue(undefined);
    show();
    const section = await screen.findByTestId("blend-left-out");
    const rows = await within(section).findAllByTestId("blend-exclusion");
    expect(rows[0]).toHaveTextContent("Loud Band");
    expect(rows[0]).toHaveTextContent("Artist · Always · Counts with the next playlist");
    expect(rows[1]).toHaveTextContent("Explicit music · Until Jan 31, 2027");
    expect(within(rows[1]).queryByRole("button")).toBeNull();
    expect(within(section).getByText(/1 thing left out is about music your library restrictions hide/)).toBeInTheDocument();
    await userEvent.click(within(rows[0]).getByRole("button", { name: "Take back: Loud Band" }));
    await waitFor(() => expect(votes.removeExclusion).toHaveBeenCalledWith(BLEND_ID, "e1"));
  });

  it("changes nothing in an archived Blend", async () => {
    blend = { ...blend, status: "archived", archived_at: "2026-12-10T00:00:00Z", access: blendAccess(["view", "transfer", "delete"]) };
    show();
    const card = await screen.findByTestId("blend-suggestion");
    expect(within(card).queryByRole("button", { name: "Approve" })).toBeNull();
    expect(screen.queryByTestId("blend-leave-out")).toBeNull();
    const rows = await screen.findAllByTestId("blend-exclusion");
    expect(within(rows[0]).queryByRole("button")).toBeNull();
    expect(screen.getByTestId("blend-closed-note")).toBeInTheDocument();
  });
});

describe("the rule in sentences", () => {
  it("says a Blend that doesn't vote still listens to likes", () => {
    expect(ruleSentences(rule({ enabled: false }), undefined)).toEqual([expect.stringMatching(/doesn’t vote on tracks/)]);
    expect(ruleSentences(rule({ anonymous: { allowed: false, always: false, note: null } }), undefined)).toContain("Votes here carry the name of who cast them, as far as each person shows it.");
  });
});
