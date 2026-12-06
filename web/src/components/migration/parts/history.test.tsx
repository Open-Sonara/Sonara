import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactElement } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { PlanView, SourceView } from "@/lib/migration/types";
import { HistoryOptions } from "./history";

const api = vi.hoisted(() => ({ sources: vi.fn() }));
vi.mock("@/lib/migration/api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/lib/migration/api")>();
  return { ...actual, migrationApi: { ...actual.migrationApi, sources: api.sources } };
});

const plan = { id: "plan-1", source_id: "lb" } as PlanView;
const source = (id: string, name: string) => ({ id, name }) as SourceView;

function renderPart(ui: ReactElement) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={client}>{ui}</QueryClientProvider>);
}

describe("HistoryOptions", () => {
  beforeEach(() => {
    api.sources.mockReset();
    api.sources.mockResolvedValue({ items: [source("lb", "ListenBrainz"), source("fm", "Last.fm")] });
  });

  it("is built and edits both history categories", () => {
    expect(HistoryOptions.available).toBe(true);
    expect(HistoryOptions.categories).toEqual(["history", "play_counts"]);
  });

  it("changes the options the plan keeps", async () => {
    const onChange = vi.fn();
    const { Component } = HistoryOptions;
    renderPart(<Component category="history" value={{ keep: true }} onChange={onChange} plan={plan} source={null} canManage={false} />);

    await userEvent.click(screen.getByRole("switch", { name: /recordings that aren’t in the library/ }));
    expect(onChange).toHaveBeenLastCalledWith({ keep: true, ambiguous: "separate", already_contains: [], review_unmatched: true });

    // the other sources of the person, not this plan's own
    const other = await screen.findByRole("checkbox", { name: "Last.fm" });
    expect(screen.queryByRole("checkbox", { name: "ListenBrainz" })).toBeNull();
    await userEvent.click(other);
    expect(onChange).toHaveBeenLastCalledWith({ keep: true, ambiguous: "separate", already_contains: ["fm"], review_unmatched: false });

    await userEvent.type(screen.getByLabelText(/Duplicate tolerance/), "90");
    await waitFor(() => expect(onChange).toHaveBeenLastCalledWith(expect.objectContaining({ dedupe_seconds: 90 })));
  });

  it("shows an out-of-range tolerance with its error", () => {
    const { Component } = HistoryOptions;
    renderPart(<Component category="history" value={{ dedupe_seconds: 5000 }} onChange={vi.fn()} plan={plan} source={null} canManage={false} />);
    expect(screen.getByRole("alert")).toHaveTextContent("Enter 0 to 3,600 seconds.");
  });

  it("explains what happens to play counts", () => {
    const { Component } = HistoryOptions;
    renderPart(<Component category="play_counts" value={{}} onChange={vi.fn()} plan={plan} source={null} canManage={false} />);
    expect(screen.getByTestId("play-counts-info")).toHaveTextContent("150 plays there has 150 plays here");
    expect(api.sources).not.toHaveBeenCalled();
  });
});
