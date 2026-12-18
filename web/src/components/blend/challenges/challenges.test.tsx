import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render as rtlRender, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactElement } from "react";
import { beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import { TooltipProvider } from "@/components/ui/tooltip";
import { ApiError } from "@/lib/api/errors";
import type { Challenge, ChallengeList, ChallengeQuestion } from "@/lib/blend/challenges";
import { blendAccess, blendDetail } from "@/lib/blend/fixtures";
import type { BlendJob } from "@/lib/blend/types";
import { ChallengePage } from "./challenge-page";
import { ChallengesPage } from "./challenges-page";

const { challenges, blends, toast, push } = vi.hoisted(() => ({
  challenges: { list: vi.fn(), get: vi.fn(), create: vi.fn(), start: vi.fn(), question: vi.fn(), answer: vi.fn(), close: vi.fn(), remove: vi.fn(), people: vi.fn() },
  blends: { jobs: vi.fn() },
  toast: { success: vi.fn(), error: vi.fn(), info: vi.fn() },
  push: vi.fn(),
}));

vi.mock("next/navigation", () => ({ useRouter: () => ({ push, replace: vi.fn() }), usePathname: () => "/blends/x/challenges" }));
vi.mock("sonner", () => ({ toast }));
vi.mock("@/lib/auth/auth-provider", () => ({ useAuth: () => ({ user: { id: "me", permissions: ["library.stream"] } }), useCurrentUser: () => ({ id: "me", permissions: ["library.stream"] }) }));
vi.mock("@/components/library/like-button", () => ({ LikeButton: () => null }));
vi.mock("@/components/library/track-menu", () => ({ TrackMenuItems: () => null, AddToPlaylistSub: () => null, AddToPlaylistItems: () => null }));
vi.mock("@/components/modules/module-action-items", () => ({ ModuleActionItems: () => null }));
vi.mock("@/components/rewind/quiz", () => ({ ClipPlayer: ({ label }: { label: string }) => <button type="button">{label}</button> }));
vi.mock("@/lib/blend/challenges", async (original) => {
  const actual = await original<typeof import("@/lib/blend/challenges")>();
  return { ...actual, challengesApi: challenges };
});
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
  for (const fn of [...Object.values(challenges), ...Object.values(blends), ...Object.values(toast), push]) fn.mockReset();
});

const you = { member_id: "m-you", name: "You", color: 0, you: true };
const ben = { member_id: "m-ben", name: "Ben", color: 1, you: false };
const kinds = [
  { id: "guess_song", label: "Guess the song", description: "Hear a clip, name the track.", quiz: true },
  { id: "like_together", label: "Like together", description: "Find tracks everyone likes.", quiz: false },
  { id: "module", label: "Questions from extensions", description: "Whatever the extensions write.", quiz: true },
];
const challenge = (over: Partial<Challenge> = {}): Challenge => ({
  id: "c1",
  kind: "guess_song",
  label: "Guess the song",
  description: "Hear a clip, name the track.",
  quiz: true,
  status: "open",
  created_at: "2027-01-30T10:00:00Z",
  closes_at: null,
  created_by: ben,
  can_manage: true,
  questions: 2,
  difficulty: "normal",
  goal: null,
  mine: null,
  results: [],
  ...over,
});
const list = (over: Partial<ChallengeList> = {}): ChallengeList => ({ items: [], next_cursor: null, kinds, modules: false, ...over });
const job = (over: Partial<BlendJob> = {}): BlendJob =>
  ({
    id: "job-c",
    blend_id: "b",
    kind: "challenge",
    label: "Making a challenge",
    status: "running",
    trigger: null,
    origin: "user",
    yours: true,
    step: null,
    waiting_for: null,
    progress: {},
    result: {},
    error: null,
    cancel_requested: false,
    created_at: "2027-01-30T10:00:00Z",
    started_at: null,
    finished_at: null,
    ...over,
  }) as BlendJob;

describe("Challenges", () => {
  it("lists open challenges and says why a kind can't be started now", async () => {
    challenges.list.mockImplementation(async (_id: string, status: string) => (status === "open" ? list({ items: [challenge({ mine: { started_at: "x", finished_at: null, correct: 1, answered: 1, score: 100, next_question: 1, progress: null } })] }) : list()));
    const blend = blendDetail();
    render(<ChallengesPage blend={{ ...blend, settings: { ...blend.settings, voting: { ...blend.settings.voting, enabled: false } } }} />);
    const row = await screen.findByTestId("challenge-row");
    expect(row).toHaveTextContent("1 of 1 right");
    expect(row).toHaveTextContent("Open until someone closes it");
    expect(within(row).getByRole("link", { name: "Continue: Guess the song" })).toHaveAttribute("href", expect.stringContaining("/challenges/c1"));
    expect(screen.getByText(/Answers aren’t timed/)).toBeInTheDocument();
    const [, like, module] = screen.getAllByTestId("challenge-kind");
    expect(like).toHaveTextContent("Not possible now: This needs likes, and voting is turned off in this Blend.");
    expect(within(like).getByRole("radio")).toBeDisabled();
    expect(module).toHaveTextContent("Not possible now: This Blend uses no extension that writes questions.");
  });

  it("starts a quiz and opens it", async () => {
    challenges.list.mockResolvedValue(list());
    challenges.create.mockResolvedValue({ challenge: challenge({ id: "new" }), job: null });
    const user = userEvent.setup();
    render(<ChallengesPage blend={blendDetail()} />);
    await user.click(await screen.findByTestId("challenge-start"));
    await waitFor(() => expect(challenges.create).toHaveBeenCalledWith(expect.any(String), { kind: "guess_song", count: 5, difficulty: "normal" }));
    await waitFor(() => expect(push).toHaveBeenCalledWith(expect.stringContaining("/challenges/new")));
  });

  it("waits for the job when extensions write the questions, and says what didn't go as asked", async () => {
    challenges.list.mockResolvedValue(list({ modules: true }));
    challenges.create.mockResolvedValue({ challenge: null, job: job() });
    blends.jobs.mockResolvedValue({ items: [job({ status: "completed", result: { challenge_id: "made", questions: 5, from_modules: 0, warnings: [{ code: "module_failed:q", message: "The extension didn’t answer, so the questions are Sonara’s own." }] } })] });
    const user = userEvent.setup();
    render(<ChallengesPage blend={blendDetail()} />);
    await user.click(await screen.findByRole("switch", { name: /Also questions from extensions/ }));
    await user.click(screen.getByTestId("challenge-start"));
    await waitFor(() => expect(challenges.create).toHaveBeenCalledWith(expect.any(String), expect.objectContaining({ kind: "guess_song", modules: true })));
    await waitFor(() => expect(push).toHaveBeenCalledWith(expect.stringContaining("/challenges/made")), { timeout: 4000 });
    expect(toast.info).toHaveBeenCalledWith("The extension didn’t answer, so the questions are Sonara’s own.");
  });

  it("says in plain words when the extensions' questions couldn't be written, and opens nothing", async () => {
    challenges.list.mockResolvedValue(list({ modules: true }));
    challenges.create.mockResolvedValue({ challenge: null, job: job({ status: "queued" }) });
    blends.jobs.mockResolvedValueOnce({ items: [job({ step: "extensions", progress: { percent: 40 } })] });
    blends.jobs.mockResolvedValue({ items: [job({ status: "failed", error: "The extension didn't answer, so there are no questions.", result: { code: "no_questions" } })] });
    const user = userEvent.setup();
    render(<ChallengesPage blend={blendDetail()} />);
    await user.click(await screen.findByRole("radio", { name: /Questions from extensions/ }));
    await user.click(screen.getByTestId("challenge-start"));
    await waitFor(() => expect(challenges.create).toHaveBeenCalledWith(expect.any(String), expect.objectContaining({ kind: "module" })));
    const status = screen.getByTestId("blend-job-status");
    await waitFor(() => expect(status).toHaveTextContent("Writing the questions…"));
    await waitFor(() => expect(status).toHaveTextContent("Writing the questions: it didn’t work"), { timeout: 5000 });
    expect(status).toHaveTextContent("The extension didn't answer, so there are no questions.");
    expect(push).not.toHaveBeenCalled();
    expect(screen.getByTestId("challenge-start")).toBeEnabled(); // they can try again
  });

  it("shows the server's reason next to the kind it refused", async () => {
    challenges.list.mockResolvedValue(list());
    challenges.create.mockRejectedValue(new ApiError({ status: 422, code: "validation_failed", message: "Invalid", details: { fields: { kind: ["there aren't enough tracks with a clip yet"] } } }));
    const user = userEvent.setup();
    render(<ChallengesPage blend={blendDetail()} />);
    await user.click(await screen.findByTestId("challenge-start"));
    expect(await screen.findByRole("alert")).toHaveTextContent("there aren't enough tracks with a clip yet");
    expect(screen.getAllByTestId("challenge-kind")[0]).toHaveTextContent("Not possible now: There aren't enough tracks with a clip yet");
  });

  it("tells viewers why they can't start one", async () => {
    challenges.list.mockResolvedValue(list());
    render(<ChallengesPage blend={blendDetail({ role: "viewer", access: blendAccess(["view"]), me: { ...blendDetail().me!, role: "viewer" } })} />);
    expect(await screen.findByTestId("challenges-start-blocked")).toHaveTextContent("Viewers listen along");
    expect(screen.queryByTestId("challenge-start")).toBeNull();
  });

  it("goes by what the server says someone may do, not by their role", async () => {
    challenges.list.mockResolvedValue(list());
    render(<ChallengesPage blend={blendDetail({ role: "participant", access: blendAccess(["view", "vote"]) })} />);
    expect(await screen.findByTestId("challenges-start-blocked")).toHaveTextContent("Viewers listen along");
  });
});

describe("A challenge", () => {
  const question = (n: number, over: Partial<ChallengeQuestion> = {}): ChallengeQuestion => ({
    index: n,
    type: "guess_song",
    prompt: `Which track is this (${n + 1})?`,
    media: { clip: { url: "/api/v1/blends/b/challenges/c1/questions/0/clip", duration_s: 10 } },
    choices: [{ label: "Song A" }, { label: "Song B" }, { label: "Song C" }],
    source: null,
    result: null,
    ...over,
  });

  it("is played one question at a time without a timer, with a text alternative for the clip", async () => {
    let state = challenge({ mine: { started_at: "x", finished_at: null, correct: 0, answered: 0, score: 0, next_question: 0, progress: null } });
    challenges.get.mockImplementation(async () => state);
    challenges.question.mockImplementation(async (_b: string, _c: string, n: number) => question(n, n === 1 ? { source: { module_id: "quiz", module_name: "Quiz maker" } } : {}));
    challenges.answer.mockImplementation(async (_b: string, _c: string, n: number) =>
      n === 0
        ? { correct: false, correct_choice: 1, explanation: "It was Song B by Ben’s favorite artist.", points: 0, score: 0, streak: 0, next_question: 1, finished: false }
        : { correct: true, correct_choice: 0, explanation: null, points: 100, score: 100, streak: 1, next_question: null, finished: true },
    );
    const user = userEvent.setup();
    render(<ChallengePage blend={blendDetail()} challengeId="c1" />);
    const box = await screen.findByTestId("challenge-question");
    expect(within(box).getByRole("heading", { name: "Question 1 of 2" })).toBeInTheDocument();
    expect(within(box).getByRole("button", { name: "Play the clip (10 seconds)" })).toBeInTheDocument();
    expect(box).toHaveTextContent("This question needs sound: the clip is 10 seconds of a track, without its name.");
    expect(screen.getByTestId("challenge-answer")).toBeDisabled();
    await user.click(within(box).getByRole("radio", { name: "Song A" }));
    await user.click(screen.getByTestId("challenge-answer"));
    const result = await screen.findByTestId("challenge-result");
    expect(result).toHaveTextContent("Not quite: it was “Song B”");
    await waitFor(() => expect(result).toHaveFocus());
    expect(within(box).getByLabelText("The right answer")).toBeInTheDocument();
    await user.click(screen.getByTestId("challenge-next"));
    expect(await screen.findByText("Which track is this (2)?")).toBeInTheDocument();
    expect(screen.getByTestId("challenge-question-source")).toHaveTextContent("A question from Quiz maker");
    await user.click(screen.getByRole("radio", { name: "Song A" }));
    await user.click(screen.getByTestId("challenge-answer"));
    expect(await screen.findByTestId("challenge-result")).toHaveTextContent("Right");
    state = challenge({ mine: { started_at: "x", finished_at: "y", correct: 1, answered: 2, score: 100, next_question: null, progress: null }, results: [{ person: you, finished: true, correct: 1, answered: 2, progress: null }] });
    await user.click(screen.getByTestId("challenge-next"));
    expect(await screen.findByTestId("challenge-done")).toHaveTextContent("1 of 2 right");
    expect(screen.getByTestId("challenge-results")).toHaveTextContent("Finished");
    expect(challenges.answer).toHaveBeenCalledWith(expect.any(String), "c1", 0, 0);
  });

  it("shows a goal's progress and can be closed and deleted by who may manage it", async () => {
    const goal = challenge({ kind: "like_together", label: "Like together", quiz: false, questions: null, goal: { target: 10, progress: 4, reached: false, genre: null, person: null }, results: [{ person: ben, finished: false, correct: null, answered: null, progress: 2 }] });
    let state = goal;
    challenges.get.mockImplementation(async () => state);
    challenges.close.mockImplementation(async () => {
      state = { ...goal, status: "closed" };
      return state;
    });
    challenges.remove.mockResolvedValue(undefined);
    const user = userEvent.setup();
    render(<ChallengePage blend={blendDetail()} challengeId="c1" />);
    expect(await screen.findByTestId("challenge-goal")).toHaveTextContent("4 of 10 tracks");
    expect(screen.getByText("Find 10 tracks that everyone in the Blend likes.")).toBeInTheDocument();
    expect(screen.getByTestId("challenge-results")).toHaveTextContent("2 of 10 tracks");
    await user.click(screen.getByTestId("challenge-close"));
    await waitFor(() => expect(challenges.close).toHaveBeenCalledWith(expect.any(String), "c1"));
    await waitFor(() => expect(screen.queryByTestId("challenge-close")).toBeNull());
    expect(screen.getByRole("heading", { name: /Like together/ })).toHaveTextContent("Closed");
    await user.click(screen.getByRole("button", { name: "Delete" }));
    await user.click(within(await screen.findByRole("alertdialog")).getByRole("button", { name: "Delete" }));
    await waitFor(() => expect(push).toHaveBeenCalledWith(expect.stringMatching(/\/challenges$/)));
  });

  it("lets viewers play a quiz for themselves, but not take part in a goal that counts their listening", async () => {
    const viewer = blendDetail({ role: "viewer", access: blendAccess(["view"]) });
    challenges.get.mockResolvedValue(challenge());
    const view = render(<ChallengePage blend={viewer} challengeId="c1" />);
    expect(await screen.findByTestId("challenge-take-part")).toHaveTextContent("Start");
    expect(screen.getByTestId("challenge-for-yourself")).toHaveTextContent("only you see how you did");
    view.unmount();
    challenges.get.mockResolvedValue(challenge({ kind: "explore_genre", label: "Explore a favorite genre", quiz: false, questions: null, goal: { target: 5, progress: 0, reached: false, genre: { id: "g", name: "Jazz" }, person: ben } }));
    render(<ChallengePage blend={viewer} challengeId="c1" />);
    expect(await screen.findByTestId("challenge-goal")).toBeInTheDocument();
    expect(screen.queryByTestId("challenge-take-part")).toBeNull();
  });

  it("says when a question isn't there anymore", async () => {
    challenges.get.mockResolvedValue(challenge({ mine: { started_at: "x", finished_at: null, correct: 0, answered: 0, score: 0, next_question: 3, progress: null } }));
    challenges.question.mockRejectedValue(new ApiError({ status: 404, code: "not_found", message: "Not found" }));
    render(<ChallengePage blend={blendDetail()} challengeId="c1" />);
    expect(await screen.findByText("This question isn’t there anymore")).toBeInTheDocument();
  });
});
