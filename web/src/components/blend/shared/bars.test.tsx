import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import { BarList, Bars, BarTable, barValueText, type BarRow } from "./bars";

const ROWS: BarRow[] = [
  { id: "artists", label: "Artists", value: 72.4, detail: "From listening" },
  { id: "genres", label: "Genres", value: null, reason: "Too few tags to say." },
  { id: "eras", label: "Eras", value: 140 },
];

describe("Bars", () => {
  it("says every number in text and never draws a bar for a row without one", () => {
    render(<BarList rows={ROWS} label="Musical compatibility by category" />);
    const rows = within(screen.getByRole("list", { name: "Musical compatibility by category" })).getAllByRole("listitem");
    expect(rows).toHaveLength(3);
    expect(within(rows[0]).getByText("72")).toHaveAttribute("aria-hidden"); // seen
    expect(within(rows[0]).getByText("72 of 100")).toHaveClass("sr-only"); // read
    expect(rows[0]).toHaveTextContent("From listening");
    expect(rows[0]).toHaveAttribute("data-value", "72");
    expect(rows[1]).toHaveTextContent("GenresNot enough data yetToo few tags to say.");
    expect(rows[1]).not.toHaveAttribute("data-value");
    expect(rows[1].querySelector("[aria-hidden] > span")).toBeNull(); // no bar at all
    expect(rows[2]).toHaveAttribute("data-value", "100"); // kept within 0–100
    for (const bar of rows[0].querySelectorAll(".bg-chart")) expect(bar.closest("[aria-hidden]")).not.toBeNull();
  });

  it("writes shares in percent", () => {
    expect(barValueText(41, "percent")).toEqual({ shown: "41%", read: "41 percent" });
    render(<BarList rows={[{ id: "m1", label: "Ana", value: 41 }]} label="Shares" unit="percent" />);
    expect(within(screen.getByRole("listitem")).getByText("41%")).toBeInTheDocument();
    expect(within(screen.getByRole("listitem")).getByText("41 percent")).toHaveClass("sr-only");
  });

  it("has a table with the same rows", () => {
    render(<BarTable rows={ROWS} label="Musical compatibility by category" />);
    const table = screen.getByRole("table", { name: "Musical compatibility by category" });
    const rows = within(table).getAllByRole("row");
    expect(rows.map((r) => Array.from(r.children).map((c) => c.textContent))).toEqual([
      ["Name", "Score", "Notes"],
      ["Artists", "72", "From listening"],
      ["Genres", "Not enough data yet", "Too few tags to say."],
      ["Eras", "100", ""],
    ]);
    expect(within(table).getByRole("rowheader", { name: "Genres" })).toBeInTheDocument();
  });

  it("switches between bars and the table", async () => {
    const user = userEvent.setup();
    render(<Bars rows={ROWS} label="Shares" unit="percent" />);
    expect(screen.getByRole("list", { name: "Shares" })).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Show as a table" }));
    expect(screen.getByRole("table", { name: "Shares" })).toBeInTheDocument();
    expect(screen.getByRole("columnheader", { name: "Share" })).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Show as bars" }));
    expect(screen.queryByRole("table")).toBeNull();
  });
});
