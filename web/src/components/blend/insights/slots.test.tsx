import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render as rtlRender, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactElement } from "react";
import { beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import { TooltipProvider } from "@/components/ui/tooltip";
import { ApiError } from "@/lib/api/errors";
import { blendDetail } from "@/lib/blend/fixtures";
import { BlendModules, extensionProblems } from "../modules/blend-modules";
import { BlendNotifications } from "../notifications/blend-notifications";
import { CompatibilitySentence, LastMilestone, NewestRecap, OpenChallenge } from "./overview";

const { notes, taste, blends, compat, history, challenges, toast } = vi.hoisted(() => ({
  notes: { get: vi.fn(), set: vi.fn(), digest: vi.fn(), setDigest: vi.fn(), extensions: vi.fn() },
  taste: { get: vi.fn(), rebuild: vi.fn(), export: vi.fn(), extensions: vi.fn() },
  blends: { options: vi.fn(), update: vi.fn() },
  compat: { get: vi.fn(), analysis: vi.fn() },
  history: { recaps: vi.fn(), evolution: vi.fn() },
  challenges: { list: vi.fn() },
  toast: { success: vi.fn(), error: vi.fn(), info: vi.fn() },
}));

vi.mock("next/navigation", () => ({ useRouter: () => ({ push: vi.fn(), replace: vi.fn() }), usePathname: () => "/blends/x" }));
vi.mock("sonner", () => ({ toast }));
vi.mock("@/lib/blend/notifications", async (original) => ({ ...(await original<typeof import("@/lib/blend/notifications")>()), notificationsApi: notes }));
vi.mock("@/lib/blend/taste", async (original) => ({ ...(await original<typeof import("@/lib/blend/taste")>()), tasteApi: taste }));
vi.mock("@/lib/blend/compatibility", async (original) => ({ ...(await original<typeof import("@/lib/blend/compatibility")>()), compatibilityApi: compat }));
vi.mock("@/lib/blend/history", async (original) => ({ ...(await original<typeof import("@/lib/blend/history")>()), historyApi: history }));
vi.mock("@/lib/blend/challenges", async (original) => ({ ...(await original<typeof import("@/lib/blend/challenges")>()), challengesApi: challenges }));
vi.mock("@/lib/blend/api", async (original) => {
  const actual = await original<typeof import("@/lib/blend/api")>();
  return { ...actual, blendsApi: { ...actual.blendsApi, ...blends } };
});

const render = (ui: ReactElement) =>
  rtlRender(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false, retryDelay: 0 } } })}>
      <TooltipProvider>{ui}</TooltipProvider>
    </QueryClientProvider>,
  );

beforeAll(() => {
  Element.prototype.hasPointerCapture ??= () => false;
  Element.prototype.releasePointerCapture ??= () => undefined;
  Element.prototype.scrollIntoView ??= () => undefined;
});

beforeEach(() => {
  for (const group of [notes, taste, blends, compat, history, challenges, toast]) for (const fn of Object.values(group)) fn.mockReset();
  blends.options.mockResolvedValue({
    switches: [],
    statuses: [],
    types: [],
    notification_kinds: [
      { id: "generated", label: "New playlist", description: "When the playlist is made again." },
      { id: "milestone", label: "Milestones", description: "When you reach one together." },
    ],
  });
});

describe("Notifications (My privacy)", () => {
  it("mutes the Blend, chooses each kind, goes back to the Blend settings, and sets the digest", async () => {
    notes.get.mockResolvedValue({ muted: false, kinds: { generated: null, milestone: false }, defaults: { generated: true, milestone: true } });
    notes.set.mockImplementation(async (_id: string, body: { muted?: boolean; kinds?: Record<string, boolean | null> }) => ({ muted: body.muted ?? false, kinds: { generated: null, milestone: false, ...body.kinds }, defaults: { generated: true, milestone: true } }));
    notes.digest.mockResolvedValue({ frequency: "daily", chosen: null, server_default: "daily", available: true, muted: false });
    notes.setDigest.mockResolvedValue({ frequency: "weekly", chosen: "weekly", server_default: "daily", available: true, muted: false });
    const user = userEvent.setup();
    render(<BlendNotifications blend={blendDetail()} />);
    const box = await screen.findByTestId("blend-notifications");
    const generated = await within(box).findByRole("switch", { name: /New playlist/ });
    expect(generated).toBeChecked();
    expect(within(box).getByRole("switch", { name: /Milestones/ })).not.toBeChecked();
    await user.click(generated);
    await waitFor(() => expect(notes.set).toHaveBeenCalledWith(expect.any(String), { kinds: { generated: false } }));
    await user.click(within(box).getByRole("button", { name: "Use your Blend settings again: Milestones" }));
    await waitFor(() => expect(notes.set).toHaveBeenCalledWith(expect.any(String), { kinds: { milestone: null } }));
    await user.click(screen.getByTestId("blend-notifications-mute"));
    await waitFor(() => expect(notes.set).toHaveBeenCalledWith(expect.any(String), { muted: true }));
    expect(within(box).getByRole("link", { name: "your notification settings" })).toHaveAttribute("href", "/settings/notifications");
    const digest = screen.getByTestId("blend-digest");
    expect(within(digest).getByRole("radio", { name: "As the server sets it (once a day)" })).toBeChecked();
    await user.click(within(digest).getByRole("radio", { name: "Once a week" }));
    await waitFor(() => expect(notes.setDigest).toHaveBeenCalledWith("weekly"));
  });

  it("says when the server makes no digests", async () => {
    notes.get.mockResolvedValue({ muted: true, kinds: {}, defaults: {} });
    notes.digest.mockResolvedValue({ frequency: "instant", chosen: null, server_default: "instant", available: false, muted: true });
    render(<BlendNotifications blend={blendDetail()} />);
    expect(await screen.findByText("This server sends every notification at once.")).toBeInTheDocument();
    expect(screen.getByText(/You turned off all Blend notifications/)).toBeInTheDocument();
  });
});

const listing = {
  kinds: [
    { id: "strategy", label: "Strategy", description: "", single: true, personal: false },
    { id: "statistics", label: "Statistics", description: "", single: false, personal: false },
    { id: "taste_profile", label: "Taste profile", description: "", single: false, personal: true },
  ],
  items: [
    { module_id: "mix", module_name: "Mixer", key: "order", kind: "strategy", label: "Mixer order", description: "Orders the playlist.", fields: {}, on: null },
    { module_id: "mix2", module_name: "Other mixer", key: "order", kind: "strategy", label: "Other order", description: "Orders it differently.", fields: {}, on: null },
    { module_id: "facts", module_name: "Facts", key: "cards", kind: "statistics", label: "Fun facts", description: "", fields: {}, on: null },
    { module_id: "lastfm", module_name: "Last.fm", key: "tags", kind: "taste_profile", label: "Tags", description: "", fields: {}, on: false },
  ],
};

describe("Extensions (Settings)", () => {
  it("shows what failed and that Sonara's own way was used, and sends the whole list when one is taken out", async () => {
    notes.extensions.mockResolvedValue({
      items: [
        { module_id: "mix", module_name: "Mixer", key: "order", kind: "strategy", label: "Mixer order", description: "", available: true, failed: true, reason: null, config: { n: 1 } },
        { module_id: "facts", module_name: "Facts", key: "cards", kind: "statistics", label: "Fun facts", description: "", available: false, failed: true, reason: "disabled", config: {} },
      ],
      can_change: true,
    });
    taste.extensions.mockResolvedValue(listing);
    blends.update.mockResolvedValue(blendDetail({ version: 2 } as never));
    const user = userEvent.setup();
    render(<BlendModules blend={blendDetail()} />);
    const rows = await screen.findAllByTestId("blend-module-row");
    expect(rows[0]).toHaveTextContent("so Sonara’s own way was used instead");
    expect(rows[1]).toHaveTextContent("the statistics show no cards from it until it does");
    expect(rows[1]).toHaveTextContent("The module is turned off on this server. Until then Sonara’s own way is used.");
    expect(screen.queryByText("Tags")).toBeNull();
    await user.click(screen.getByRole("button", { name: "Take out Mixer order" }));
    await waitFor(() =>
      expect(blends.update).toHaveBeenCalledWith(expect.any(String), { expected_version: 1, settings: { rules: { extensions: [{ module_id: "facts", key: "cards", config: {} }] } } }),
    );
    await waitFor(() => expect(screen.getByRole("heading", { name: "Extensions" })).toHaveFocus());
  });

  it("puts one of a kind in the place of the one in use, and shows the server's reason at the right row", async () => {
    notes.extensions.mockResolvedValue({
      items: [{ module_id: "mix", module_name: "Mixer", key: "order", kind: "strategy", label: "Mixer order", description: "", available: true, failed: false, reason: null, config: {} }],
      can_change: true,
    });
    taste.extensions.mockResolvedValue(listing);
    blends.update.mockRejectedValue(new ApiError({ status: 422, code: "validation_failed", message: "Invalid", details: { fields: { "settings.rules.extensions.0": ["Other mixer isn't offered anymore."] } } }));
    const user = userEvent.setup();
    render(<BlendModules blend={blendDetail()} />);
    const add = await screen.findByTestId("blend-module-add");
    await user.click(within(add).getByRole("combobox", { name: "Use an extension" }));
    await user.click(await screen.findByRole("option", { name: /Other order/ }));
    expect(add).toHaveTextContent("This one takes the place of the one in use.");
    await user.click(within(add).getByRole("button", { name: "Use it" }));
    await waitFor(() =>
      expect(blends.update).toHaveBeenCalledWith(expect.any(String), { expected_version: 1, settings: { rules: { extensions: [{ module_id: "mix2", key: "order", config: {} }] } } }),
    );
    expect(await within(add).findByRole("alert")).toHaveTextContent("Other mixer isn't offered anymore.");
  });

  it("reads the errors by place", () => {
    const error = new ApiError({ status: 422, code: "validation_failed", message: "x", details: { fields: { "rules.extensions.1": ["Twice."], "settings.rules.extensions.2.config.limit": ["Too big."], name: ["No."] } } });
    expect(extensionProblems(error)).toEqual({ 1: { row: ["Twice."], fields: {} }, 2: { row: [], fields: { limit: "Too big." } } });
  });

  it("only shows them to people who may not change them", async () => {
    notes.extensions.mockResolvedValue({ items: [{ module_id: "mix", module_name: null, key: "order", kind: "strategy", label: "Mixer order", description: "", available: true, failed: false }], can_change: false });
    taste.extensions.mockResolvedValue(listing);
    render(<BlendModules blend={blendDetail()} />);
    expect(await screen.findByText("From a module that isn’t installed anymore")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Take out/ })).toBeNull();
    expect(screen.queryByTestId("blend-module-add")).toBeNull();
  });
});

describe("Overview panels", () => {
  it("say the compatibility in a sentence, the newest recap, the last milestone and an open challenge", async () => {
    compat.get.mockResolvedValue({ score: 64, compared: 3, participants: 4, reason: null });
    history.recaps.mockResolvedValue({
      items: [
        { kind: "month", period_key: "2027-01", label: "January 2027", first_day: "2027-01-01", last_day: "2027-01-31", finished: true, generated_at: "2027-02-01T00:00:00Z", plays: 120, listened_ms: 1 },
        { kind: "month", period_key: "2027-02", label: "February 2027", first_day: "2027-02-01", last_day: "2027-02-28", finished: false, generated_at: null, plays: 3, listened_ms: 1 },
      ],
    });
    history.evolution.mockResolvedValue({
      milestones: [
        { kind: "plays", value: 100, day: "2027-01-05", text: "100 plays together" },
        { kind: "plays", value: 1000, day: "2027-01-25", text: "1,000 plays together" },
      ],
    });
    challenges.list.mockResolvedValue({
      items: [
        { id: "c1", kind: "guess_song", label: "Guess the song", quiz: true, status: "open", closes_at: null, goal: null, mine: null, questions: 5 },
        { id: "c2", kind: "guess_song", label: "Another", quiz: true, status: "open", closes_at: null, goal: null, mine: null, questions: 5 },
      ],
      kinds: [],
      next_cursor: null,
    });
    const blend = blendDetail();
    render(
      <>
        <CompatibilitySentence blend={blend} />
        <NewestRecap blend={blend} />
        <LastMilestone blend={blend} />
        <OpenChallenge blend={blend} />
      </>,
    );
    expect(await screen.findByTestId("overview-compatibility")).toHaveTextContent("64 of 100: how alike your music is. 3 of 4 participants are in it.");
    expect(await screen.findByTestId("overview-recap")).toHaveTextContent("January 2027: 120 plays together.");
    expect(await screen.findByTestId("overview-milestone")).toHaveTextContent("1,000 plays together");
    expect(await screen.findByTestId("overview-challenge")).toHaveTextContent("Guess the song: 5 questions · Open until someone closes it. 1 more is open.");
  });

  it("say nothing while Blend is off, and one quiet line when offline", async () => {
    compat.get.mockRejectedValue(new ApiError({ status: 409, code: "blends_disabled", message: "off" }));
    history.recaps.mockRejectedValue(new ApiError({ status: 0, code: "network_error", message: "offline" }));
    const blend = blendDetail();
    const { container } = render(
      <>
        <CompatibilitySentence blend={blend} />
        <NewestRecap blend={blend} />
      </>,
    );
    expect(await screen.findByText("Blend Rewind couldn’t be loaded while you’re offline.", {}, { timeout: 4000 })).toBeInTheDocument();
    expect(container).not.toHaveTextContent("Musical compatibility");
  });
});
