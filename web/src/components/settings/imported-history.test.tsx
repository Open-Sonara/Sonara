import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { ImportedHistoryOverview } from "@/lib/migration/history";
import { ImportedHistorySection } from "./imported-history";

const api = vi.hoisted(() => ({ get: vi.fn(), save: vi.fn() }));
const toasts = vi.hoisted(() => ({ success: vi.fn(), error: vi.fn() }));
vi.mock("sonner", () => ({ toast: toasts }));
vi.mock("@/lib/migration/history", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/lib/migration/history")>();
  return { ...actual, importedHistoryApi: api };
});

function overview(over: Partial<ImportedHistoryOverview> = {}): ImportedHistoryOverview {
  return {
    preferences: { statistics: true, rewind: true, recommendations: true, timemachine: true, excluded_source_ids: [] },
    sources: [
      { id: "s1", name: "ListenBrainz", adapter: "listenbrainz", events: 1200, play_counts: 0, excluded: false },
      { id: "s2", name: "Apple Music export", adapter: "apple_export", events: 0, play_counts: 30, excluded: false },
    ],
    events_without_source: 0,
    ...over,
  };
}

function renderSection() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <ImportedHistorySection />
    </QueryClientProvider>,
  );
}

describe("ImportedHistorySection", () => {
  beforeEach(() => {
    api.get.mockReset();
    api.save.mockReset();
    toasts.success.mockReset();
    toasts.error.mockReset();
  });

  it("isn't shown without imported history", async () => {
    api.get.mockResolvedValue(overview({ sources: [] }));
    const { container } = renderSection();
    await waitFor(() => expect(api.get).toHaveBeenCalled());
    await waitFor(() => expect(container.querySelector("[data-testid='imported-history']")).toBeNull());
    expect(screen.queryByText("Imported listening history")).toBeNull();
  });

  it("turns imported history off for one use", async () => {
    api.get.mockResolvedValue(overview());
    api.save.mockResolvedValue(overview({ preferences: { statistics: false, rewind: true, recommendations: true, timemachine: true, excluded_source_ids: [] } }));
    renderSection();
    const statistics = await screen.findByRole("switch", { name: "Count in Statistics and Insights" });
    expect(statistics).toBeChecked();
    expect(screen.getByText("1,200 plays")).toBeInTheDocument();
    expect(screen.getByText("play counts for 30 tracks")).toBeInTheDocument();
    await userEvent.click(statistics);
    await waitFor(() => expect(api.save).toHaveBeenCalledWith({ statistics: false }));
    await waitFor(() => expect(screen.getByRole("switch", { name: "Count in Statistics and Insights" })).not.toBeChecked());
  });

  it("keeps imported history out of Time Machine (Phase 41)", async () => {
    api.get.mockResolvedValue(overview());
    api.save.mockResolvedValue(overview({ preferences: { statistics: true, rewind: true, recommendations: true, timemachine: false, excluded_source_ids: [] } }));
    renderSection();
    const timeMachine = await screen.findByRole("switch", { name: "Show in Time Machine" });
    expect(timeMachine).toBeChecked();
    await userEvent.click(timeMachine);
    await waitFor(() => expect(api.save).toHaveBeenCalledWith({ timemachine: false }));
    await waitFor(() => expect(screen.getByRole("switch", { name: "Show in Time Machine" })).not.toBeChecked());
  });

  it("leaves a source out of everything and brings it back", async () => {
    api.get.mockResolvedValue(overview({ preferences: { statistics: true, rewind: true, recommendations: true, timemachine: true, excluded_source_ids: ["s2"] } }));
    api.save.mockImplementation(async (changes: { excluded_source_ids: string[] }) => overview({ preferences: { statistics: true, rewind: true, recommendations: true, timemachine: true, ...changes } }));
    renderSection();
    const lb = await screen.findByRole("switch", { name: "ListenBrainz" });
    expect(lb).toBeChecked();
    expect(screen.getByRole("switch", { name: "Apple Music export" })).not.toBeChecked();
    await userEvent.click(lb);
    await waitFor(() => expect(api.save).toHaveBeenLastCalledWith({ excluded_source_ids: ["s2", "s1"] }));
    await userEvent.click(screen.getByRole("switch", { name: "Apple Music export" }));
    await waitFor(() => expect(api.save).toHaveBeenLastCalledWith({ excluded_source_ids: ["s1"] }));
  });

  it("says when saving fails", async () => {
    api.get.mockResolvedValue(overview());
    api.save.mockRejectedValue(new Error("nope"));
    renderSection();
    await userEvent.click(await screen.findByRole("switch", { name: "Count in Rewind" }));
    await waitFor(() => expect(toasts.error).toHaveBeenCalled());
  });
});
