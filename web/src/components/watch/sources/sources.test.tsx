import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { Activity } from "@/components/watch/artist/activity";
import type { ArtistActivity, TargetKindInfo } from "@/lib/watch/sources";
import type { TargetView } from "@/lib/watch/types";
import { SearchesPage, TargetsPage } from "./pages";
import { NewTargetDialog } from "./target-forms";
import { TargetRow } from "./target-list";

let permissions = ["collections.use", "library.stream"];
const api = {
  kinds: vi.fn(),
  list: vi.fn(),
  create: vi.fn(),
  update: vi.fn(),
  pause: vi.fn(),
  resume: vi.fn(),
  refresh: vi.fn(),
  archive: vi.fn(),
  matches: vi.fn(),
  activity: vi.fn(),
};

vi.mock("next/navigation", () => ({ useRouter: () => ({ push: vi.fn(), replace: vi.fn() }), useSearchParams: () => new URLSearchParams(), usePathname: () => "/watch/targets" }));
vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));
vi.mock("@/lib/auth/auth-provider", () => ({ useCurrentUser: () => ({ id: "me", permissions }) }));
vi.mock("@/lib/watch/sources", async (original) => {
  const actual = await original<typeof import("@/lib/watch/sources")>();
  return {
    ...actual,
    sourcesApi: {
      ...actual.sourcesApi,
      kinds: () => api.kinds(),
      list: (q: unknown) => api.list(q),
      create: (body: unknown) => api.create(body),
      update: (id: string, body: unknown) => api.update(id, body),
      pause: (id: string) => api.pause(id),
      resume: (id: string) => api.resume(id),
      refresh: (id: string) => api.refresh(id),
      archive: (id: string) => api.archive(id),
      matches: (id: string, q: unknown) => api.matches(id, q),
      activity: (id: string) => api.activity(id),
    },
  };
});

const ID = "0193a2b4-0000-7000-8000-0000000000b1";

function wrap(children: ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
  return <QueryClientProvider client={client}>{children}</QueryClientProvider>;
}

function kind(over: Partial<TargetKindInfo>): TargetKindInfo {
  return { kind: "label", module_type: null, label: "Label", description: "", available: true, reason: null, count: 0, maximum: 25, fields: {}, ...over };
}

function target(over: Partial<TargetView> = {}): TargetView {
  return {
    id: ID,
    kind: "feed",
    name: "Night Label news",
    reference: { provider: "feed", kind: "feed", external_id: "abc" },
    module_type: null,
    state: "active",
    paused_reason: null,
    monitoring: "future",
    acquisition_mode: "disabled",
    profile_id: null,
    filters: { keywords: ["vinyl"] },
    overrides: {},
    priority: 0,
    origin: "user",
    artist_id: null,
    composition_id: null,
    created_at: "2026-12-01T10:00:00Z",
    paused_at: null,
    last_matched_at: null,
    last_checked_at: null,
    next_check_at: "2026-12-05T10:00:00Z",
    last_error: null,
    matches: 0,
    url: "https://news.example.org/feed.xml",
    ...over,
  };
}

beforeEach(() => {
  permissions = ["collections.use", "library.stream"];
  for (const fn of Object.values(api)) fn.mockReset();
  api.list.mockResolvedValue({ items: [], next_cursor: null });
  api.matches.mockResolvedValue({ items: [], next_cursor: null });
});

describe("target pages", () => {
  it("say why monitoring isn't available without collections.use", () => {
    permissions = ["library.stream"];
    render(wrap(<SearchesPage />));
    expect(screen.getByText("Monitoring isn’t available for your account")).toBeInTheDocument();
    expect(api.list).not.toHaveBeenCalled();
  });

  it("show the cap and why a kind can't be used, and offer a module tab only when a module adds a kind", async () => {
    api.kinds.mockResolvedValue({ items: [kind({ kind: "label", count: 25, maximum: 25 }), kind({ kind: "credit_role", available: false, reason: "An administrator turned MusicBrainz off." }), kind({ kind: "feed", count: 2 })] });
    render(wrap(<TargetsPage />));
    expect(await screen.findByText("25 of 25 labels: archive one to add another")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Watch a label" })).toBeDisabled();
    expect(screen.queryByRole("tab", { name: "From modules" })).not.toBeInTheDocument();
    await userEvent.click(screen.getByRole("tab", { name: "Credits" }));
    expect(await screen.findByText("An administrator turned MusicBrainz off.")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Watch credits" })).toBeDisabled();
    await userEvent.click(screen.getByRole("tab", { name: "Feeds" }));
    expect(await screen.findByText("2 of 25 feeds")).toBeInTheDocument();
    await waitFor(() => expect(api.list).toHaveBeenCalledWith(expect.objectContaining({ kind: "feed" })));
  });
});

describe("target forms", () => {
  it("refuse a search that nothing narrows, without asking the server, and save a narrowed one", async () => {
    api.create.mockResolvedValue(target({ kind: "search", name: "Shoegaze" }));
    const done = vi.fn();
    render(wrap(<NewTargetDialog kind="search" open onOpenChange={done} />));
    await userEvent.type(screen.getByLabelText(/^From/), "2026");
    await userEvent.click(screen.getByRole("button", { name: "Save search" }));
    expect(await screen.findByText(/a search without one would crawl the whole catalog/)).toBeInTheDocument();
    expect(api.create).not.toHaveBeenCalled();
    await userEvent.type(screen.getByLabelText(/^Genre/), "shoegaze");
    await userEvent.click(screen.getByRole("button", { name: "Save search" }));
    await waitFor(() => expect(api.create).toHaveBeenCalledWith({ kind: "search", subject: {}, filters: { provider: "musicbrainz", genre: "shoegaze", date_from: "2026" } }));
    await waitFor(() => expect(done).toHaveBeenCalledWith(false));
  });

  it("send a feed with its keywords, and show the server's refusal as it is", async () => {
    api.create.mockRejectedValueOnce(new Error("subject.url: That address points at this server or a reserved network."));
    render(wrap(<NewTargetDialog kind="feed" open onOpenChange={vi.fn()} />));
    await userEvent.type(screen.getByLabelText("Feed address"), "https://intranet.example/feed");
    await userEvent.type(screen.getByLabelText(/Only posts mentioning/), "vinyl, Tour, tour");
    await userEvent.click(screen.getByRole("button", { name: "Add feed" }));
    await waitFor(() => expect(api.create).toHaveBeenCalledWith({ kind: "feed", subject: { url: "https://intranet.example/feed" }, filters: { keywords: ["vinyl", "Tour"] } }));
    expect(await screen.findByText(/reserved network/)).toBeInTheDocument();
  });
});

describe("a target's row", () => {
  it("shows its address, state and what it found, and pauses, checks and stops it", async () => {
    api.pause.mockResolvedValue(target({ state: "paused" }));
    api.refresh.mockResolvedValue({ job: { id: "j", state: "queued" } });
    api.archive.mockResolvedValue(undefined);
    api.matches.mockResolvedValue({ items: [{ id: "e1", change_type: "announcement", title: "New single out", confidence: "unconfirmed", is_new_release: false, observed_at: "2026-12-02T10:00:00Z" }], next_cursor: null });
    render(wrap(<ul><TargetRow target={target({ matches: 1, last_error: "The feed's server is busy (HTTP 503)." })} /></ul>));
    const row = screen.getByTestId("watch-target");
    expect(within(row).getByText("https://news.example.org/feed.xml")).toBeInTheDocument();
    expect(within(row).getByText(/Items mentioning vinyl/)).toBeInTheDocument();
    expect(within(row).getByText("Check failed")).toBeInTheDocument();
    await userEvent.click(within(row).getByRole("button", { name: "Matches" }));
    expect(await screen.findByText("New single out")).toBeInTheDocument();
    expect(screen.getByText("Unconfirmed")).toBeInTheDocument();
    await userEvent.click(within(row).getByRole("button", { name: "Check now" }));
    await waitFor(() => expect(api.refresh).toHaveBeenCalledWith(ID));
    await userEvent.click(within(row).getByRole("button", { name: "Pause" }));
    await waitFor(() => expect(api.pause).toHaveBeenCalledWith(ID));
    await userEvent.click(within(row).getByRole("button", { name: "Stop watching Night Label news" }));
    await userEvent.click(await screen.findByRole("button", { name: "Stop watching" }));
    await waitFor(() => expect(api.archive).toHaveBeenCalledWith(ID));
  });

  it("can't be checked while paused, and says when a cap paused it", () => {
    render(wrap(<ul><TargetRow target={target({ state: "paused", paused_reason: "cap" })} /></ul>));
    expect(screen.getByText("Paused: over your limit")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Check now" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Resume" })).toBeEnabled();
  });
});

describe("an artist's collaborations and credits", () => {
  const Part = Activity.Component;
  const activity = (over: Partial<ArtistActivity> = {}): ArtistActivity => ({
    releases: [],
    appearances: [
      { release_group_id: ID, title: "Summer Lights", role: "featured", date: "2026-11-30", source: "musicbrainz" },
      { release_group_id: null, title: "Night Remix", role: "remixer", date: null, source: "library", track_id: "t1" },
    ],
    compilations: [{ musicbrainz_release_group_id: "c1", title: "Hits 2026", date: "2026-11-01" }],
    collaborators: [{ musicbrainz_artist_id: "m1", name: "Rio Park", count: 2 }],
    roles_watched: [],
    checked_at: null,
    target_id: null,
    musicbrainz_artist_id: "mb",
    ...over,
  });

  it("lists appearances, keeps compilations apart, and watches the roles chosen", async () => {
    api.activity.mockResolvedValue(activity());
    api.create.mockResolvedValue(target({ kind: "credit_role" }));
    render(wrap(<Part artistId="a1" name="Ana Vale" />));
    expect(await screen.findByText("Summer Lights")).toBeInTheDocument();
    expect(screen.getByText("Remixer · in your library")).toBeInTheDocument();
    expect(screen.getByTestId("artist-watch-compilations")).toHaveTextContent("Also on compilations (not counted as their work): Hits 2026");
    expect(screen.getByText(/Rio Park \(2\)/)).toBeInTheDocument();
    const save = screen.getByRole("button", { name: "Save" });
    expect(save).toBeDisabled(); // roles are opt-in: nothing is watched until one is chosen
    await userEvent.click(screen.getByLabelText("Producer"));
    await userEvent.click(save);
    await waitFor(() => expect(api.create).toHaveBeenCalledWith({ kind: "credit_role", subject: { artist_id: "a1" }, filters: { roles: ["producer"] } }));
  });

  it("changes the roles of the target that already watches them, and offers no form without collections.use", async () => {
    api.activity.mockResolvedValue(activity({ target_id: ID, roles_watched: ["featured"] }));
    api.update.mockResolvedValue(target({ kind: "credit_role" }));
    const { unmount } = render(wrap(<Part artistId="a1" name="Ana Vale" />));
    await userEvent.click(await screen.findByLabelText("Remixer"));
    await userEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(api.update).toHaveBeenCalledWith(ID, { filters: { roles: ["featured", "remixer"] } }));
    unmount();
    permissions = ["library.stream"];
    render(wrap(<Part artistId="a1" name="Ana Vale" />));
    expect(await screen.findByText("Summer Lights")).toBeInTheDocument();
    expect(screen.queryByTestId("artist-watch-roles")).not.toBeInTheDocument();
  });
});
