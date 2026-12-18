import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { PeriodEditor } from "./period-editor";

const PRESETS = [
  { value: "year", label: "This year" },
  { value: "lifetime", label: "All time" },
];

describe("the period of a rule", () => {
  it("is all time where none is needed and none was chosen", () => {
    const { rerender } = render(<PeriodEditor needed={false} period={null} presets={PRESETS} onChange={() => {}} />);
    expect(screen.getByRole("combobox", { name: "Period" }).textContent).toBe("All time");
    rerender(<PeriodEditor needed period={null} presets={PRESETS} onChange={() => {}} />);
    expect(screen.getByRole("combobox", { name: "Period" }).textContent).toBe("Choose a period");
    rerender(<PeriodEditor needed period={{ preset: "year" }} presets={PRESETS} onChange={() => {}} />);
    expect(screen.getByRole("combobox", { name: "Period" }).textContent).toBe("This year");
    expect(screen.queryByLabelText("First day")).toBeNull();
  });

  it("takes two dates, one at a time", () => {
    const changed = vi.fn();
    render(<PeriodEditor needed period={{ from: "2026-01-01", to: "2026-03-31" }} presets={PRESETS} onChange={changed} />);
    expect(screen.getByRole("combobox", { name: "Period" }).textContent).toBe("Between two dates");
    fireEvent.change(screen.getByLabelText("First day"), { target: { value: "2026-02-01" } });
    expect(changed).toHaveBeenLastCalledWith({ from: "2026-02-01", to: "2026-03-31" });
    fireEvent.change(screen.getByLabelText("Last day"), { target: { value: "2026-02-28" } });
    expect(changed).toHaveBeenLastCalledWith({ from: "2026-01-01", to: "2026-02-28" });
  });
});
