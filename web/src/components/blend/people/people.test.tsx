import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "@/lib/api/errors";
import { BLEND_ID, blendDetail } from "@/lib/blend/fixtures";
import type { BlendDetail } from "@/lib/blend/types";
import { blendMember, blendOffer, blendOptions, blendPrivacy, consentSwitches, SWITCH_IDS } from "@/lib/blend/w1-fixtures";
import { InviteDialog } from "./invite-dialog";
import { InvitationsPage, JoinPage } from "./invitations-page";
import { JoinFlow } from "./join";
import { ParticipantsPage } from "./participants-page";
import { PrivacyPage } from "./privacy-page";

let current: BlendDetail = blendDetail();
let search = new URLSearchParams();
const push = vi.fn();
const { people, blends } = vi.hoisted(() => ({
  people: {
    search: vi.fn(),
    mine: vi.fn(),
    byToken: vi.fn(),
    decline: vi.fn(),
    preview: vi.fn(),
    rebuildTaste: vi.fn(),
    invitations: vi.fn(),
    invite: vi.fn(),
    resend: vi.fn(),
    revoke: vi.fn(),
    consent: vi.fn(),
    join: vi.fn(),
    leave: vi.fn(),
    privacy: vi.fn(),
    savePrivacy: vi.fn(),
    members: vi.fn(),
    updateMember: vi.fn(),
    removeMember: vi.fn(),
    transfer: vi.fn(),
  },
  blends: { options: vi.fn(), tracks: vi.fn() },
}));

vi.mock("next/navigation", () => ({ useRouter: () => ({ push, replace: vi.fn() }), usePathname: () => "/blends/invitations", useSearchParams: () => search }));
vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));
vi.mock("@/lib/auth/auth-provider", () => ({ useCurrentUser: () => ({ id: "me", permissions: ["library.stream", "blend.use"] }) }));
vi.mock("@/lib/blend/people", async (original) => {
  const actual = await original<typeof import("@/lib/blend/people")>();
  return { ...actual, peopleApi: people };
});
vi.mock("@/lib/blend/api", async (original) => {
  const actual = await original<typeof import("@/lib/blend/api")>();
  return { ...actual, blendsApi: { ...actual.blendsApi, ...blends } };
});
vi.mock("@/components/blend/blend-shell", () => ({ useBlend: () => current }));
vi.mock("@/components/blend/guests/manage", () => ({ BlendGuests: () => <div data-testid="guests-here" /> }));
vi.mock("@/components/blend/slots/slots", () => ({ BlendSlots: ({ kind }: { kind: string }) => <div data-testid={`slots-${kind}`} /> }));

function wrap(node: ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, retryDelay: 0 } } });
  return render(<QueryClientProvider client={client}>{node}</QueryClientProvider>);
}

const refusal = (status: number, code: string, details?: Record<string, unknown>) => new ApiError({ status, code, message: "No.", details });

beforeEach(() => {
  current = blendDetail();
  search = new URLSearchParams();
  push.mockReset();
  for (const fn of [...Object.values(people), ...Object.values(blends)]) fn.mockReset();
  blends.options.mockResolvedValue(blendOptions());
  blends.tracks.mockResolvedValue({ items: [], hidden: 0, skipped: 0, warnings: [], snapshot: null, shares: null });
  people.preview.mockResolvedValue({ status: "ready", message: "This is what the Blend gets." });
});

describe("joining", () => {
  it("shares nothing before Join, starts with what was suggested, and sends every switch as left", async () => {
    const offer = blendOffer();
    people.join.mockResolvedValue(blendDetail({ role: "participant" }));
    wrap(<JoinFlow offer={offer} reload={async () => offer} />);
    expect(screen.getByTestId("blend-invitation-summary")).toHaveTextContent("Road trip");
    expect(screen.getByTestId("blend-switch-artists")).toBeChecked();
    expect(screen.getByTestId("blend-switch-history")).not.toBeChecked();
    await userEvent.click(screen.getByTestId("blend-switch-artists"));
    await userEvent.click(screen.getByTestId("blend-switch-tracks"));
    expect(people.join).not.toHaveBeenCalled();
    await userEvent.click(screen.getByTestId("blend-join-submit"));
    await waitFor(() => expect(people.join).toHaveBeenCalledTimes(1));
    const [id, body] = people.join.mock.calls[0];
    expect(id).toBe(BLEND_ID);
    expect(body.consent_version).toBe(3);
    expect(body.viewer).toBe(false);
    expect(Object.keys(body.choices.sharing).sort()).toEqual([...SWITCH_IDS].sort());
    expect(body.choices.sharing).toMatchObject({ artists: false, tracks: false, genres: true, statistics: true, history: false });
    await waitFor(() => expect(push).toHaveBeenCalledWith(`/blends/${BLEND_ID}`));
  });

  it("shows what changed when the Blend asks for something else meanwhile, and keeps the choices", async () => {
    const offer = blendOffer();
    const newer = blendOffer({ consent: { ...offer.consent, consent_version: 4, switches: consentSwitches({ ...Object.fromEntries(SWITCH_IDS.map((s) => [s, true])) }) } });
    people.join.mockRejectedValue(refusal(409, "blend_consent_required"));
    wrap(<JoinFlow offer={offer} reload={async () => newer} />);
    await userEvent.click(screen.getByTestId("blend-switch-genres"));
    await userEvent.click(screen.getByTestId("blend-join-submit"));
    const changed = await screen.findByTestId("blend-consent-changed");
    expect(changed).toHaveTextContent("It now also asks for: Switch private_sessions, Switch modules.");
    expect(screen.getByTestId("blend-switch-genres")).not.toBeChecked();
  });

  it("joins as a viewer, and declines without telling anyone", async () => {
    const offer = blendOffer();
    people.join.mockResolvedValue(blendDetail({ role: "viewer" }));
    people.decline.mockResolvedValue(undefined);
    const declined = vi.fn();
    wrap(<JoinFlow offer={offer} reload={async () => offer} onDeclined={declined} />);
    await userEvent.click(screen.getByRole("button", { name: "Decline" }));
    const dialog = await screen.findByRole("alertdialog");
    expect(dialog).toHaveTextContent("Whoever invited you isn’t told");
    await userEvent.click(within(dialog).getByRole("button", { name: "Decline" }));
    await waitFor(() => expect(people.decline).toHaveBeenCalledWith(offer.invitation?.id));
    expect(declined).toHaveBeenCalled();
    await userEvent.click(screen.getByLabelText(/Only listen along/));
    await userEvent.click(screen.getByRole("button", { name: "Join as a viewer" }));
    await waitFor(() => expect(people.join.mock.calls[0][1].viewer).toBe(true));
  });

  it("says plainly when a link doesn't work", async () => {
    people.byToken.mockRejectedValue(refusal(404, "blend_invitation_invalid"));
    wrap(<JoinPage token="abc" />);
    expect(await screen.findByText("This link doesn’t work")).toBeInTheDocument();
  });

  it("lists invitations waiting, each opening where you decide", async () => {
    const offer = blendOffer();
    people.mine.mockResolvedValue({ items: [{ invitation: offer.invitation, blend: offer.blend }] });
    wrap(<InvitationsPage />);
    const row = await screen.findByTestId("blend-invitation");
    expect(within(row).getByRole("link", { name: "Look and decide" })).toHaveAttribute("href", `/blends/invitations?blend=${BLEND_ID}`);
  });

  it("says when no invitation waits", async () => {
    people.mine.mockResolvedValue({ items: [] });
    wrap(<InvitationsPage />);
    expect(await screen.findByText("No invitations waiting")).toBeInTheDocument();
  });
});

const ME = blendMember({ member_id: "b1e4d000-0000-4000-8000-0000000000a1", name: "Zoe", you: true, role: "owner", can: { roles: [], weight: true, remove: false, take_over: false } });
const BEN = blendMember();
const ANON = blendMember({ member_id: "b1e4d000-0000-4000-8000-00000000anon", name: "Participant", color: null, anonymous: true, joined_at: null, can: { roles: ["viewer"], weight: false, remove: true, take_over: false } });
const members = (items = [ME, BEN, ANON]) => ({ items, participants: items.length, guests: 0, viewers: 0, capacity: 12 });

describe("participants", () => {
  it("lists people with their roles and never puts an anonymous person's id in the page", async () => {
    people.members.mockResolvedValue(members());
    people.invitations.mockResolvedValue({ items: [], roles: ["participant"], links: true, max_hours: 336, default_hours: 168 });
    const { container } = wrap(<ParticipantsPage />);
    const rows = await screen.findAllByTestId("blend-member");
    expect(rows).toHaveLength(3);
    expect(rows[1]).toHaveTextContent("Ben");
    expect(rows[2]).toHaveTextContent("Participant");
    expect(container.innerHTML).not.toContain(ANON.member_id);
    expect(container.innerHTML).not.toContain(BEN.member_id);
    expect(screen.getByTestId("guests-here")).toBeInTheDocument();
  });

  it("removes someone, and puts the focus on the list's heading afterwards", async () => {
    people.members.mockResolvedValueOnce(members()).mockResolvedValue(members([ME, ANON]));
    people.invitations.mockResolvedValue({ items: [], roles: ["participant"], links: true, max_hours: 336, default_hours: 168 });
    people.removeMember.mockResolvedValue(undefined);
    wrap(<ParticipantsPage />);
    await userEvent.click(await screen.findByRole("button", { name: "Manage Ben" }));
    await userEvent.click(await screen.findByRole("menuitem", { name: "Remove…" }));
    const dialog = await screen.findByRole("alertdialog");
    await userEvent.click(within(dialog).getByLabelText("Also take out the tracks they added"));
    await userEvent.click(within(dialog).getByRole("button", { name: "Remove" }));
    await waitFor(() => expect(people.removeMember).toHaveBeenCalledWith(BLEND_ID, BEN.member_id, true));
    await waitFor(() => expect(screen.getByRole("heading", { name: "Who is in it" })).toHaveFocus());
    expect(screen.getAllByTestId("blend-member")).toHaveLength(2);
  });

  it("gives focus back to what opened a dialog when it closes", async () => {
    people.members.mockResolvedValue(members());
    people.invitations.mockResolvedValue({ items: [], roles: ["participant"], links: true, max_hours: 336, default_hours: 168 });
    wrap(<ParticipantsPage />);
    const invite = await screen.findByTestId("blend-invite");
    await userEvent.click(invite);
    await userEvent.click(within(await screen.findByTestId("blend-invite-dialog")).getByRole("button", { name: "Done" }));
    await waitFor(() => expect(invite).toHaveFocus());
    const manage = screen.getByRole("button", { name: "Manage Ben" });
    await userEvent.click(manage);
    await userEvent.click(await screen.findByRole("menuitem", { name: "Change role…" }));
    await userEvent.click(within(await screen.findByTestId("blend-role-dialog")).getByRole("button", { name: "Cancel" }));
    await waitFor(() => expect(manage).toHaveFocus());
    const handOver = screen.getByRole("button", { name: "Hand the Blend over…" });
    await userEvent.click(handOver);
    await userEvent.click(within(await screen.findByTestId("blend-transfer-dialog")).getByRole("button", { name: "Cancel" }));
    await waitFor(() => expect(handOver).toHaveFocus());
  });

  it("offers the owner a way out: only people who can take it over", async () => {
    people.members.mockResolvedValue(members());
    people.invitations.mockResolvedValue({ items: [], roles: ["participant"], links: true, max_hours: 336, default_hours: 168 });
    people.transfer.mockResolvedValue(blendDetail({ role: "administrator" }));
    wrap(<ParticipantsPage />);
    await userEvent.click(await screen.findByRole("button", { name: "Hand the Blend over…" }));
    const dialog = await screen.findByTestId("blend-transfer-dialog");
    expect(within(dialog).getAllByRole("radio")).toHaveLength(1);
    await userEvent.click(within(dialog).getByTestId("blend-transfer-confirm"));
    await waitFor(() => expect(people.transfer).toHaveBeenCalledWith(BLEND_ID, BEN.member_id));
  });

  it("lets someone else leave, choosing what happens to the tracks they added", async () => {
    current = blendDetail({ role: "participant", access: { ...blendDetail().access, invite: false, configure: false, delete: false } });
    people.members.mockResolvedValue(members([{ ...ME, role: "participant" }, BEN]));
    people.leave.mockResolvedValue(undefined);
    wrap(<ParticipantsPage />);
    expect(await screen.findByTestId("blend-not-allowed")).toHaveTextContent("Only people whose role allows it can invite others.");
    await userEvent.click(screen.getByTestId("blend-leave"));
    const dialog = await screen.findByTestId("blend-leave-dialog");
    await userEvent.click(within(dialog).getByLabelText("Take them out"));
    await userEvent.click(within(dialog).getByTestId("blend-leave-confirm"));
    await waitFor(() => expect(people.leave).toHaveBeenCalledWith(BLEND_ID, { keep_playlist: true, remove_tracks: true }));
    await waitFor(() => expect(push).toHaveBeenCalledWith("/blends"));
  });

  it("gives one neutral answer for whoever can't be invited", async () => {
    people.invitations.mockResolvedValue({ items: [], roles: ["participant", "viewer"], links: true, max_hours: 336, default_hours: 168 });
    people.search.mockResolvedValue({ items: [{ id: "u-cy", username: "cy", name: "Cy" }] });
    people.invite.mockRejectedValue(refusal(422, "validation_error"));
    wrap(<InviteDialog blend={current} open onOpenChange={() => {}} />);
    await userEvent.type(await screen.findByLabelText("Find people on this server"), "cy");
    await userEvent.click(await screen.findByRole("button", { name: "Invite Cy" }));
    await waitFor(() => expect(screen.getByTestId("blend-invite-result")).toHaveTextContent("This person can’t be invited. (Cy)"));
  });
});

describe("my privacy", () => {
  it("says what others see, asks to confirm again when the Blend asks for more, and sends every switch with the version", async () => {
    current = blendDetail({ role: "participant" });
    const data = blendPrivacy({ consent_outdated: true });
    people.privacy.mockResolvedValue(data);
    people.savePrivacy.mockResolvedValue({ ...data, consent_outdated: false });
    wrap(<PrivacyPage />);
    expect(await screen.findByTestId("blend-consent-outdated")).toHaveTextContent("It asks for: switch history, switch statistics");
    expect(screen.getByTestId("blend-seen-by-others")).toHaveTextContent("Your name and initials appear beside the tracks");
    expect(screen.getByTestId("slots-MINE")).toBeInTheDocument();
    await userEvent.click(screen.getByTestId("blend-switch-statistics"));
    await userEvent.click(screen.getByTestId("blend-privacy-save"));
    await waitFor(() => expect(people.savePrivacy).toHaveBeenCalledTimes(1));
    const [id, body] = people.savePrivacy.mock.calls[0];
    expect(id).toBe(BLEND_ID);
    expect(body.consent_version).toBe(3);
    expect(Object.keys(body.sharing).sort()).toEqual([...SWITCH_IDS].sort());
    expect(body.sharing.statistics).toBe(true);
  });

  it("keeps the edits and says what changed when the Blend asked for something else meanwhile", async () => {
    current = blendDetail({ role: "participant" });
    const data = blendPrivacy();
    const newer = blendPrivacy({ consent: { ...data.consent, consent_version: 4, switches: consentSwitches(Object.fromEntries(SWITCH_IDS.map((s) => [s, true]))) } });
    people.privacy.mockResolvedValueOnce(data).mockResolvedValue(newer);
    people.savePrivacy.mockRejectedValue(refusal(409, "blend_consent_required"));
    wrap(<PrivacyPage />);
    await userEvent.click(await screen.findByTestId("blend-switch-statistics"));
    await userEvent.click(screen.getByTestId("blend-privacy-save"));
    expect(await screen.findByTestId("blend-consent-changed")).toHaveTextContent("It asks for more now: Switch private_sessions, Switch modules.");
    expect(screen.getByTestId("blend-switch-statistics")).toBeChecked();
  });

  it("tells a viewer that nothing of theirs is used", async () => {
    current = blendDetail({ role: "viewer" });
    people.privacy.mockResolvedValue(blendPrivacy({ role: "viewer", in_use: false }));
    wrap(<PrivacyPage />);
    expect(await screen.findByTestId("blend-privacy-viewer")).toHaveTextContent("nothing about your music is used");
    expect(screen.queryByTestId("blend-privacy-save")).toBeNull();
  });
});
