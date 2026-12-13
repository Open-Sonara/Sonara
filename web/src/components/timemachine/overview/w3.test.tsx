import { render, screen, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import type { Overview } from "@/lib/timemachine/types";
import { PANELS, type EraHighlightsBlock, type MemoriesBlock } from "./w3";

const overview: Overview = { today: "2026-12-13", tz: "UTC", data_version: 1, status: "ready", pinned: false, blocks: [] };
const EraHighlights = PANELS.era_highlights;
const Memories = PANELS.memories;

const short = (id: string, title: string, start: string, end: string, status: "proposed" | "accepted" = "accepted") => ({ id, spec: `era:${id}`, title, start_day: start, end_day: end, origin: "detected" as const, status });

describe("W3 Overview panels", () => {
  it("shows the era you're in, the latest others and what waits for you", () => {
    const current = short("e2", "Synthwave era", "2025-01-01", "2026-12-13");
    const data: EraHighlightsBlock = { count: 3, proposed: 1, current, latest: current, recent: [current, short("e1", "University", "2016-09-01", "2019-06-30", "proposed")], analysis: null };
    render(<EraHighlights data={data} overview={overview} />);
    const shown = screen.getByTestId("timemachine-era-highlights");
    expect(within(shown).getByRole("link", { name: "Synthwave era" })).toHaveAttribute("href", "/time-machine/eras/e2");
    const latest = within(shown).getByRole("list", { name: "Latest eras" });
    expect(within(latest).getAllByRole("listitem")).toHaveLength(1);
    expect(latest).toHaveTextContent("University");
    expect(latest).toHaveTextContent("Proposed");
    expect(shown).toHaveTextContent("3 eras, 1 proposed and waiting for you to keep or change.");
    expect(within(shown).getByRole("link", { name: "All eras" })).toHaveAttribute("href", "/time-machine/eras");
  });

  it("shows nothing without eras, memories or chapters", () => {
    const { container } = render(
      <>
        <EraHighlights data={{ count: 0, proposed: 0, current: null, latest: null, recent: [], analysis: null } as unknown as EraHighlightsBlock} overview={overview} />
        <Memories data={{ memories: 0, chapters: 0, next_reminder: null, on_this_day: [] } satisfies MemoriesBlock} overview={overview} />
      </>,
    );
    expect(container).toBeEmptyDOMElement();
  });

  it("shows memories from this day in earlier years and the next reminder", () => {
    const data: MemoriesBlock = {
      memories: 4,
      chapters: 1,
      next_reminder: { memory_id: "m2", remind_on: "2026-12-24", title: "Christmas mix" },
      on_this_day: [{ memory_id: "m1", title: "Summer in Lisbon", date: null, years_ago: 1 }],
    };
    render(<Memories data={data} overview={overview} />);
    const shown = screen.getByTestId("timemachine-memories-panel");
    expect(within(shown).getByRole("link", { name: "Summer in Lisbon" })).toHaveAttribute("href", "/time-machine/memories/m1");
    expect(shown).toHaveTextContent("a year ago");
    expect(within(shown).getByRole("link", { name: "Christmas mix" })).toHaveAttribute("href", "/time-machine/memories/m2");
    expect(shown).toHaveTextContent("4 memories · 1 life chapter");
    expect(within(shown).getByRole("link", { name: "Life chapters" })).toHaveAttribute("href", "/time-machine/chapters");
  });
});
