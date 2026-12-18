import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { SmartFieldCatalog, SmartPlaylist } from "@/lib/api/types";
import { SmartPlaylistPanel } from "./smart-playlist-panel";

const api = vi.hoisted(() => ({ get: vi.fn(), fields: vi.fn(), refresh: vi.fn(), reshuffle: vi.fn() }));

vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));
vi.mock("./use-rule-lookup", () => ({ useRuleLookup: () => ({ lookup: () => undefined, labels: {} }) }));
vi.mock("@/lib/api/endpoints", async (original) => {
  const actual = await original<typeof import("@/lib/api/endpoints")>();
  return { ...actual, smartPlaylistsApi: { ...actual.smartPlaylistsApi, ...api } };
});

const CATALOG: SmartFieldCatalog = {
  fields: [{ name: "plays_in_period", label: "Plays in a period", kind: "number", ops: ["gt"], personal: true, unit: null, minimum: 0, maximum: null, period: "needed" }],
  periods: [{ value: "year", label: "This year" }],
  sorts: ["plays_in_period"],
  formats: [],
  keys: [],
  max_tracks: 5000,
  max_conditions: 50,
  max_depth: 4,
};

const smart = (over: Partial<SmartPlaylist>): SmartPlaylist => ({
  playlist: { id: "p", name: "Mine" } as SmartPlaylist["playlist"],
  rules: { match: "all", rules: [{ field: "plays_in_period", op: "gt", value: 0, period: { preset: "year" } }] },
  sort: "plays_in_period",
  sort_direction: "desc",
  limit_tracks: 100,
  limit_minutes: null,
  matched: 3,
  refreshed_at: "2026-12-18T10:00:00Z",
  error: null,
  uses_listening_data: true,
  insights: null,
  ...over,
});

function show(found: SmartPlaylist, isOwner = true) {
  api.get.mockResolvedValue(found);
  api.fields.mockResolvedValue(CATALOG);
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <SmartPlaylistPanel id="p" isOwner={isOwner} />
    </QueryClientProvider>,
  );
}

beforeEach(() => vi.clearAllMocks());

describe("what a smart playlist says about itself", () => {
  it("tells the rules with their period", async () => {
    show(smart({}));
    expect(await screen.findByText("Plays greater than 0 (this year)")).toBeTruthy();
    expect(screen.getByRole("link", { name: "Edit rules" })).toBeTruthy();
    expect(screen.getByText("By plays in the rules’ period, descending, up to 100 tracks.")).toBeTruthy();
  });

  it("has no rules to edit when Sonara Insights fills it", async () => {
    const rules = { match: "all" as const, rules: [] };
    show(smart({ rules, insights: { summary: "Listening per day, This month", question: {} }, error: "Insights is turned off, so this playlist stays as it is." }));
    expect(await screen.findByText("From Sonara Insights: Listening per day, This month")).toBeTruthy();
    expect(screen.queryByRole("link", { name: "Edit rules" })).toBeNull();
    expect(screen.getByRole("button", { name: "Refresh now" })).toBeTruthy();
    expect(screen.getByRole("alert").textContent?.trim()).toBe("Insights is turned off, so this playlist stays as it is.");
    expect(screen.getByText("Counted again once a day, up to 100 tracks. It has no rules to edit.")).toBeTruthy();
  });

  it("doesn't tell others what it asks", async () => {
    show(smart({ rules: { match: "all", rules: [] }, insights: { summary: null, question: null } }), false);
    expect(await screen.findByText("Filled by Sonara Insights")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Refresh now" })).toBeNull();
  });
});
