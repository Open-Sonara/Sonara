import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { BLEND_ID, blendItem } from "@/lib/blend/fixtures";
import type { Ballot, VoteRule } from "@/lib/blend/votes";
import { BallotLine, sayBodies, SayDialog, yourText, type SayChoice } from "./ballot";

const { votes, toast } = vi.hoisted(() => ({ votes: { feedback: vi.fn() }, toast: { success: vi.fn(), error: vi.fn() } }));
vi.mock("sonner", () => ({ toast }));
vi.mock("@/lib/blend/votes", async (original) => ({ ...(await original<typeof import("@/lib/blend/votes")>()), votesApi: votes }));

const ANON = "b1e4d000-0000-4000-8000-0000000000c3";
const totals = { likes: 2, loves: 0, dislikes: 0, skips: 0, more: 0, less: 0, vetoes: 1, approvals: 0, rejections: 0, eligible: 2 };
const ballot = (over: Partial<Ballot> = {}): Ballot => ({
  key: "t:t1",
  state: "none",
  votable: true,
  closes_at: null,
  totals,
  you: { reaction: null, steer: null, veto: null, approval: null, anonymous: false, pending: false },
  named: [{ member_id: "b1e4d000-0000-4000-8000-0000000000b2", name: "Ben", color: 1, reaction: "like", steer: null, veto: null, approval: null }],
  ...over,
});
const rule = (over: Partial<VoteRule> = {}): VoteRule => ({
  enabled: true,
  rule: "any",
  applies_to: "everything",
  open_days: 7,
  eligible: 2,
  needed: 1,
  can_react: true,
  can_veto: true,
  can_approve: false,
  anonymous: { allowed: true, always: false, note: "With only two people voting, the other one will know it was you." },
  ...over,
});

function show(node: ReactNode) {
  return render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>{node}</QueryClientProvider>);
}

beforeEach(() => {
  votes.feedback.mockReset();
  toast.success.mockReset();
  toast.error.mockReset();
});

describe("the votes under a track", () => {
  it("counts votes in totals, names only who voted with their name, and says what waits for the update", () => {
    show(<BallotLine item={blendItem(1)} ballot={ballot({ you: { reaction: "like", steer: "more", veto: null, approval: null, anonymous: true, pending: true } })} rule={rule()} blendId={BLEND_ID} onSay={() => undefined} />);
    expect(screen.getByText(/2 likes, 1 veto/)).toBeInTheDocument();
    expect(within(screen.getByRole("list", { name: "Who voted with their name" })).getByText("likes it")).toBeInTheDocument();
    expect(screen.getByText(/You like it, want more like it, without your name\./)).toBeInTheDocument();
    expect(screen.getByTestId("blend-vote-pending")).toHaveTextContent("Counts with the next update.");
    expect(document.body.innerHTML).not.toContain(ANON);
    expect(document.body.innerHTML).not.toContain("b1e4d000-0000-4000-8000-0000000000b2");
  });

  it("likes with one press and takes it back with the next", async () => {
    votes.feedback.mockResolvedValue({ ...ballot(), applied_globally: null });
    const { rerender } = show(<BallotLine item={blendItem(1)} ballot={ballot()} rule={rule()} blendId={BLEND_ID} />);
    await userEvent.click(screen.getByRole("button", { name: "Like" }));
    expect(votes.feedback).toHaveBeenCalledWith(BLEND_ID, { recording_key: "t:t1", aspect: "reaction", value: "like", anonymous: false });
    rerender(
      <QueryClientProvider client={new QueryClient()}>
        <BallotLine item={blendItem(1)} ballot={ballot({ you: { reaction: "like", steer: null, veto: null, approval: null, anonymous: false, pending: false } })} rule={rule()} blendId={BLEND_ID} />
      </QueryClientProvider>,
    );
    const like = screen.getByRole("button", { name: "Like" });
    expect(like).toHaveAttribute("aria-pressed", "true");
    await userEvent.click(like);
    await waitFor(() => expect(votes.feedback).toHaveBeenLastCalledWith(BLEND_ID, { recording_key: "t:t1", aspect: "reaction", value: null, anonymous: false }));
  });

  it("opens the dialog with the veto chosen", async () => {
    const onSay = vi.fn();
    show(<BallotLine item={blendItem(1)} ballot={ballot()} rule={rule()} blendId={BLEND_ID} onSay={onSay} />);
    await userEvent.click(screen.getByRole("button", { name: "Veto…" }));
    expect(onSay).toHaveBeenCalledWith({ veto: true });
  });

  it("shows nothing for a viewer who can't vote and nothing was said", () => {
    const { container } = show(<BallotLine item={blendItem(1)} ballot={null} rule={rule({ can_react: false, can_veto: false })} blendId={BLEND_ID} />);
    expect(container).toBeEmptyDOMElement();
  });
});

describe("your say about a track", () => {
  it("vetoes without the name, with the note for a Blend of two, and for your own recommendations too", async () => {
    votes.feedback.mockResolvedValue({ ...ballot(), you: { ...ballot().you, veto: "veto", anonymous: true, pending: true }, applied_globally: "hidden" });
    const onOpenChange = vi.fn();
    show(<SayDialog open onOpenChange={onOpenChange} item={blendItem(1)} ballot={ballot()} rule={rule()} preset={{ veto: true }} blendId={BLEND_ID} />);
    expect(screen.getByRole("checkbox", { name: "Veto it" })).toBeChecked();
    expect(screen.getByTestId("blend-anonymous-note")).toHaveTextContent("With only two people voting, the other one will know it was you.");
    await userEvent.click(screen.getByRole("checkbox", { name: "Without my name" }));
    await userEvent.click(screen.getByRole("checkbox", { name: "Also use this for my own recommendations" }));
    await userEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(votes.feedback).toHaveBeenCalledWith(BLEND_ID, { recording_key: "t:t1", aspect: "veto", value: "veto", anonymous: true, apply_globally: true }));
    expect(toast.success).toHaveBeenCalledWith("Saved. It counts with the next update.", { description: "It’s hidden from your own recommendations too." });
    await waitFor(() => expect(onOpenChange).toHaveBeenCalledWith(false));
  });

  it("offers no choice of name where votes never carry it", () => {
    show(<SayDialog open onOpenChange={() => undefined} item={blendItem(1)} ballot={ballot()} rule={rule({ anonymous: { allowed: true, always: true, note: null } })} blendId={BLEND_ID} />);
    expect(screen.queryByRole("checkbox", { name: "Without my name" })).toBeNull();
    expect(screen.getByText(/never carry your name/)).toBeInTheDocument();
  });
});

describe("what the dialog sends", () => {
  const none: SayChoice = { reaction: null, steer: null, veto: false, approval: null, anonymous: false, applyGlobally: false };
  it("sends only what changed, and everything said again when the name changes", () => {
    expect(sayBodies("t:1", none, none)).toEqual([]);
    expect(sayBodies("t:1", none, { ...none, reaction: "love", steer: "less" })).toEqual([
      { recording_key: "t:1", aspect: "reaction", value: "love", anonymous: false, apply_globally: false },
      { recording_key: "t:1", aspect: "steer", value: "less", anonymous: false, apply_globally: false },
    ]);
    const liked = { ...none, reaction: "like" as const };
    expect(sayBodies("t:1", liked, { ...liked, anonymous: true })).toEqual([{ recording_key: "t:1", aspect: "reaction", value: "like", anonymous: true, apply_globally: false }]);
    expect(sayBodies("t:1", liked, { ...liked, reaction: null })).toEqual([{ recording_key: "t:1", aspect: "reaction", value: null, anonymous: false, apply_globally: false }]);
  });

  it("says your votes in words", () => {
    expect(yourText(ballot())).toBeNull();
    expect(yourText(ballot({ you: { reaction: "dislike", steer: null, veto: "veto", approval: null, anonymous: false, pending: false } }))).toBe("You dislike it, vetoed it.");
  });
});
