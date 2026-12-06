import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import type { ReviewItemView } from "@/lib/migration/types";
import { ReviewQueue } from "./reviews";
import { fake, IDS, review } from "./test-fixtures";

let permissions: string[] = ["migration.use"];
const toasts = vi.hoisted(() => ({ success: vi.fn(), error: vi.fn(), message: vi.fn() }));

vi.mock("next/navigation", () => ({ useRouter: () => ({ push: vi.fn(), replace: vi.fn() }), useSearchParams: () => new URLSearchParams(), usePathname: () => "/migration/reviews", useParams: () => ({}) }));
vi.mock("sonner", () => ({ toast: toasts }));
vi.mock("@/lib/auth/auth-provider", () => ({ useCurrentUser: () => ({ id: IDS.me, permissions }), useAuth: () => ({ user: { id: IDS.me, permissions } }) }));
vi.mock("@/lib/api/client", async (original) => {
  const actual = await original<typeof import("@/lib/api/client")>();
  const { fakeClient } = await import("./test-fixtures");
  return { ...actual, ...fakeClient() };
});

const RESOLVE = `/migration/reviews/${IDS.review}/resolve`;

function queue(...items: ReviewItemView[]) {
  fake.on("GET", "/migration/reviews/counts", { open: items.length, deferred: 0, kinds: {} });
  fake.on("GET", "/migration/reviews", { items, next_cursor: null });
  fake.on("POST", RESOLVE, (body: { action: string }) => review({ ...items[0], state: "resolved", resolution: body.action }));
  const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
  const wrap = (children: ReactNode) => <QueryClientProvider client={client}>{children}</QueryClientProvider>;
  render(wrap(<ReviewQueue />));
}

async function row() {
  return screen.findByTestId("review-row");
}

async function sent() {
  await waitFor(() => expect(fake.sent("POST", RESOLVE)).toHaveLength(1));
  return fake.sent("POST", RESOLVE)[0].body;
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

describe("Review panels per kind", () => {
  it("decides a metadata conflict field by field, never by finding a recording", async () => {
    queue(
      review({
        kind: "metadata_conflict",
        category: "library",
        payload: { track_id: "t-1", title: "Old Song", fields: { title: { source: "New Song", current: "Old Song" }, year: { source: 2001, current: 1999 } } },
        actions: ["choose", "confirm", "skip", "defer"],
      }),
    );
    const item = await row();
    expect(within(item).getByText("Differs: Title, Year")).toBeInTheDocument();
    expect(within(item).queryByRole("button", { name: "Find the recording" })).not.toBeInTheDocument();
    expect(within(item).getByRole("button", { name: "Use the source’s values" })).toBeInTheDocument();
    expect(within(item).getByRole("button", { name: "Keep Sonara’s values" })).toBeInTheDocument();
    await userEvent.click(within(item).getByRole("button", { name: "Choose per field" }));
    const panel = within(item).getByTestId("review-panel");
    const save = within(panel).getByRole("button", { name: "Save these values" });
    expect(save).toBeDisabled(); // a value for every field
    await userEvent.click(within(within(panel).getByRole("radiogroup", { name: "Title" })).getByRole("radio", { name: /From the source/ }));
    await userEvent.click(within(within(panel).getByRole("radiogroup", { name: "Year" })).getByRole("radio", { name: /In Sonara/ }));
    await userEvent.click(save);
    expect(await sent()).toEqual({ action: "choose", data: { fields: { title: "source", year: "current" } } });
  });

  it("offers a smart playlist without its rules, as a snapshot, or with new rules from the rule editor", async () => {
    fake.on("GET", "/smart-playlists/fields", {
      fields: [{ name: "favorite", label: "Liked", kind: "bool", ops: ["eq"], personal: true, unit: null, minimum: null, maximum: null }],
      sorts: ["added"], formats: [], keys: [], max_tracks: 1000, max_conditions: 50, max_depth: 4,
    }); // prettier-ignore
    queue(
      review({
        kind: "unsupported_smart_rule",
        category: "smart_playlists",
        payload: { name: "Live", untranslated: ["comment contains live"], can_create_without: true, can_snapshot: true, translated_rules: { rules: { match: "all", rules: [{ field: "favorite", op: "eq", value: true }] }, sort: "added", sort_direction: "desc" } },
        actions: ["confirm", "choose", "keep_separate", "skip", "defer"],
      }),
    );
    const item = await row();
    expect(within(item).getByRole("button", { name: "Keep without these rules" })).toBeInTheDocument();
    expect(within(item).getByRole("button", { name: "Keep as a snapshot" })).toBeInTheDocument();
    await userEvent.click(within(item).getByRole("button", { name: "Write new rules" }));
    const panel = within(item).getByTestId("review-panel");
    expect(within(panel).getByText("comment contains live")).toBeInTheDocument();
    expect(await within(panel).findAllByTestId("rule-condition")).toHaveLength(1); // starts from the rules that translate
    await userEvent.click(within(panel).getByRole("button", { name: "Use these rules" }));
    expect(await sent()).toEqual({ action: "choose", data: { rules: { match: "all", rules: [{ field: "favorite", op: "eq", value: true }] }, sort: "added", sort_direction: "desc" } });
  });

  it("brings a playlist into one of the person's own playlists; replacing is an administrator's confirmed choice", async () => {
    fake.on("GET", "/playlists", {
      folders: [], liked_count: 0,
      playlists: [
        { id: "p-mine", name: "Road trip", kind: "custom", is_owner: true },
        { id: "p-shared", name: "Shared with me", kind: "custom", is_owner: false },
        { id: "p-smart", name: "Smart one", kind: "smart", is_owner: true },
      ],
    }); // prettier-ignore
    queue(review({ kind: "playlist_conflict", payload: { name: "Mix", existing_playlist_id: "p-mix", existing_name: "Mix", entries: 3 }, actions: ["keep_separate", "choose", "skip", "defer"] }));
    const item = await row();
    expect(within(item).getByText("You already have “Mix” · 3 entries in the source")).toBeInTheDocument();
    expect(within(item).getByRole("button", { name: "Create it beside yours" })).toBeInTheDocument();
    await userEvent.click(within(item).getByRole("button", { name: "Add to one of your playlists" }));
    const panel = within(item).getByTestId("review-panel");
    await userEvent.click(await within(panel).findByRole("combobox", { name: "Playlist" }));
    expect(screen.queryByRole("option", { name: "Shared with me" })).not.toBeInTheDocument();
    expect(screen.queryByRole("option", { name: "Smart one" })).not.toBeInTheDocument();
    await userEvent.click(screen.getByRole("option", { name: "Road trip" }));
    await userEvent.click(within(panel).getByRole("combobox", { name: "How" }));
    expect(screen.queryByRole("option", { name: "Replace its entries" })).not.toBeInTheDocument();
    await userEvent.click(screen.getByRole("option", { name: "Add every entry after its own" }));
    await userEvent.click(within(panel).getByRole("button", { name: "Save" }));
    expect(await sent()).toEqual({ action: "choose", data: { playlist_id: "p-mine", mode: "append" } });
  });

  it("lets an administrator replace a playlist's entries only after confirming it", async () => {
    permissions = ["migration.use", "migration.manage"];
    fake.on("GET", "/playlists", { folders: [], liked_count: 0, playlists: [{ id: "p-mine", name: "Road trip", kind: "custom", is_owner: true }] });
    queue(review({ kind: "playlist_conflict", payload: { name: "Mix", existing_playlist_id: "p-mine", existing_name: "Road trip" }, actions: ["keep_separate", "choose", "skip", "defer"] }));
    const item = await row();
    await userEvent.click(within(item).getByRole("button", { name: "Add to one of your playlists" }));
    const panel = within(item).getByTestId("review-panel");
    await userEvent.click(await within(panel).findByRole("combobox", { name: "How" }));
    await userEvent.click(screen.getByRole("option", { name: "Replace its entries" }));
    const save = within(panel).getByRole("button", { name: "Save" });
    expect(save).toBeDisabled();
    await userEvent.click(within(panel).getByRole("checkbox", { name: "Replace its entries with the source’s" }));
    await userEvent.click(save);
    expect(await sent()).toEqual({ action: "choose", data: { playlist_id: "p-mine", mode: "replace", confirm_destructive: true } });
  });

  it("shows the plays an imported one could be, with their time, length and origin, and merges the chosen one", async () => {
    queue(
      review({
        kind: "ambiguous_listen",
        category: "history",
        payload: {
          event_id: "e-imported", title: "Northern Lights", artists: ["Aurora"], started_at: "2026-11-01T20:00:00Z", played_ms: 180000, source: "Last.fm",
          candidates: [
            { event_id: "e-native", started_at: "2026-11-01T20:00:20Z", played_ms: 175000, duration_ms: 180000, source: null, native: true },
            { event_id: "e-other", started_at: "2026-11-01T19:59:40Z", played_ms: null, duration_ms: 180000, source: "ListenBrainz", native: false },
          ],
        },
        actions: ["keep_separate", "choose", "dismiss"],
      }),
    ); // prettier-ignore
    const item = await row();
    expect(within(item).getByRole("button", { name: "Keep both plays" })).toBeInTheDocument();
    await userEvent.click(within(item).getByRole("button", { name: "Compare the plays" }));
    const panel = within(item).getByTestId("review-panel");
    expect(within(panel).getByText(/Imported from Last\.fm/)).toBeInTheDocument();
    expect(within(panel).getByText(/Played in Sonara/)).toBeInTheDocument();
    expect(within(panel).getByText(/how much played unknown · Imported from ListenBrainz/)).toBeInTheDocument();
    await userEvent.click(within(panel).getAllByRole("radio")[0]);
    await userEvent.click(within(panel).getByRole("button", { name: "Same play: merge them" }));
    expect(await sent()).toEqual({ action: "choose", data: { event_id: "e-native" } });
  });

  it("chooses among same-named artists by what tells them apart", async () => {
    queue(
      review({
        kind: "ambiguous_artist",
        category: "follows",
        payload: {
          name: "Echo", entity_type: "follow",
          candidates: [
            { dest_type: "followed_artist", dest_id: "f-1", title: "Echo", artists: [], detail: "followed · MusicBrainz 1234abcd" },
            { dest_type: "followed_artist", dest_id: "f-2", title: "Echo", artists: [], detail: "monitored, not followed" },
          ],
        },
        actions: ["choose", "skip", "defer"],
      }),
    ); // prettier-ignore
    const item = await row();
    expect(within(item).getByText("2 artists have this name · Among the artists you follow")).toBeInTheDocument();
    await userEvent.click(within(item).getByRole("button", { name: "Choose the artist" }));
    const panel = within(item).getByTestId("review-panel");
    await userEvent.click(within(panel).getByRole("radio", { name: /monitored, not followed/ }));
    await userEvent.click(within(panel).getByRole("button", { name: "Use this artist" }));
    expect(await sent()).toEqual({ action: "choose", data: { dest_type: "followed_artist", dest_id: "f-2" } });
  });

  it("names what retrying, acknowledging and keeping do, and links a path to the source's path mappings", async () => {
    queue(
      review({ kind: "unresolved_path", category: "library", payload: { file: "music/a.flac", reason: "unmapped_folder" }, actions: ["retry", "skip", "defer"] }),
      review({ id: IDS.review2, kind: "rollback_conflict", payload: { table: "playlists", target_id: "x", op: "created" }, actions: ["skip", "defer"] }),
    );
    const [path, rollback] = await screen.findAllByTestId("review-row");
    expect(within(path).getByText("No path mapping covers its folder.")).toBeInTheDocument();
    expect(within(path).getByRole("button", { name: "Retry on the next run" })).toBeInTheDocument();
    expect(within(path).getByRole("link", { name: "Fix the source’s path mappings" })).toHaveAttribute("href", `/migration/sources/${IDS.source}`);
    expect(within(rollback).getByText("A playlist changed since the migration")).toBeInTheDocument();
    await userEvent.click(within(path).getByRole("button", { name: "Skip" }));
    expect(await sent()).toEqual({ action: "skip", data: {} });
    expect(within(rollback).getByRole("button", { name: "Keep it as it is" })).toBeInTheDocument();
  });
});
