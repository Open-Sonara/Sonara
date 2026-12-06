import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import type { StatsCoverage } from "@/lib/api/types";
import { CoverageNote } from "./coverage-note";

const base: StatsCoverage = {
  native_events: 3,
  imported_events: 0,
  excluded_events: 0,
  unknown_duration_events: 0,
  unknown_duration_plays: 0,
  day_precision_events: 0,
  unmatched_events: 0,
  estimated_listening_ms: null,
  imported_aggregates: null,
  history_starts_at: null,
  imported_included: true,
  incomplete: false,
  notes: [],
};

describe("CoverageNote", () => {
  it("renders nothing for native plays only, or without coverage (older servers)", () => {
    const { container, rerender } = render(<CoverageNote coverage={base} />);
    expect(container).toBeEmptyDOMElement();
    rerender(<CoverageNote coverage={undefined} />);
    expect(container).toBeEmptyDOMElement();
  });

  it("says what the numbers include, and when they're incomplete", () => {
    const { rerender } = render(<CoverageNote coverage={{ ...base, imported_events: 2 }} />);
    expect(screen.getByRole("note")).toHaveTextContent("What these numbers include");
    expect(screen.getByRole("note")).toHaveTextContent("Includes 2 imported plays from other services.");
    rerender(<CoverageNote coverage={{ ...base, imported_events: 2, unknown_duration_plays: 2, unknown_duration_events: 2, incomplete: true, notes: ["unknown_durations"] }} />);
    expect(screen.getByRole("note")).toHaveTextContent("These numbers are incomplete");
    expect(screen.getByRole("note")).toHaveTextContent("2 plays imported without a duration count as plays but add no listening time.");
  });
});
