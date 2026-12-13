import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import { CoverageNote } from "./coverage-note";

const paused = { code: "history_paused", message: "Listening history was paused during part of this period." };
const imported = { code: "imported_excluded", message: "Imported history is left out of Time Machine, or some of its sources are." };

describe("CoverageNote", () => {
  it("says each coverage state in plain words", () => {
    const cases: [string, string, string][] = [
      ["sufficient", "Covered", "Sonara’s listening history covers this period."],
      ["partial", "Partly covered", "covers only part of this period"],
      ["aggregate_only", "Imported totals only", "never spreads them over days"],
      ["none", "No listening history", "That doesn’t mean nothing was played."],
      ["excluded", "Left out", "exclusions or settings leave this period out"],
    ];
    for (const [state, chip, sentence] of cases) {
      const { unmount } = render(<CoverageNote coverage={{ state }} variant="expanded" />);
      const note = screen.getByTestId("timemachine-coverage-note");
      expect(note).toHaveAttribute("data-state", state);
      expect(within(note).getByText(chip)).toBeInTheDocument();
      expect(note).toHaveTextContent(sentence);
      unmount();
    }
  });

  it("expanded: days, sources and every warning once, with the API's message", () => {
    render(
      <CoverageNote
        coverage={{ state: "partial", warnings: [paused], covered_days: 120, days: 365, sources: [{ key: "native", name: "Played in Sonara", plays: 30 }, { key: "s1", name: "Last.fm", plays: 1 }, { key: "s2", name: "Empty", plays: 0 }] }}
        warnings={[paused, imported]}
        label="2019"
        variant="expanded"
      />,
    );
    const note = screen.getByTestId("timemachine-coverage-note");
    expect(note).toHaveTextContent("2019: Sonara’s listening history covers only part of this period");
    expect(note).toHaveTextContent("120 of 365 days are covered by your listening history. From Played in Sonara (30 plays) and Last.fm (1 play).");
    const warnings = within(note).getByRole("list", { name: "What may be incomplete" });
    expect(within(warnings).getAllByRole("listitem").map((li) => li.textContent)).toEqual([paused.message, imported.message]);
  });

  it("compact: the state, with the details behind a disclosure", async () => {
    render(<CoverageNote coverage={{ state: "aggregate_only" }} warnings={[imported]} />);
    const note = screen.getByTestId("timemachine-coverage-note");
    expect(within(note).getByText("Imported totals only")).toBeVisible();
    const summary = within(note).getByText("1 note about this data");
    await userEvent.setup().click(summary);
    expect(within(note).getByText(imported.message)).toBeVisible();
  });

  it("shows nothing without a state or warnings, and only the chip when fully covered", () => {
    const { container, unmount } = render(<CoverageNote coverage={null} />);
    expect(container).toBeEmptyDOMElement();
    unmount();
    render(<CoverageNote coverage={{ state: "sufficient", warnings: [] }} />);
    expect(screen.getByText("Covered")).toBeInTheDocument();
    expect(screen.queryByText(/about this data/)).toBeNull();
  });
});
