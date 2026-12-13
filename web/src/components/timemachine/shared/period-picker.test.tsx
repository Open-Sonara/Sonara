import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render as rtlRender, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState, type ReactElement } from "react";
import { beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "@/lib/api/errors";
import type { AvailablePeriods, ResolvedPeriod } from "@/lib/timemachine/types";
import { PeriodPicker } from "./period-picker";

const ERA = "0b0f7d3c-6a0e-4a43-9a5e-1f3c2b4d5e6f";
const { tm } = vi.hoisted(() => ({ tm: { periods: vi.fn(), resolve: vi.fn() } }));
vi.mock("@/lib/timemachine/api", async (original) => {
  const actual = await original<typeof import("@/lib/timemachine/api")>();
  return { ...actual, timeMachineApi: { ...actual.timeMachineApi, ...tm } };
});

beforeAll(() => {
  // Radix Select uses pointer capture and scrolling, which jsdom lacks.
  Element.prototype.hasPointerCapture ??= () => false;
  Element.prototype.releasePointerCapture ??= () => undefined;
  Element.prototype.scrollIntoView ??= () => undefined;
});

const available = (extra: AvailablePeriods["extra"] = {}): AvailablePeriods => ({ first_day: "2015-03-01", last_day: "2026-12-12", today: "2026-12-13", years: [], sources: [], pending: false, extra, presets: [] });
const resolved = (spec: string, label: string, over: Partial<ResolvedPeriod> = {}): { items: ResolvedPeriod[] } => ({
  items: [
    {
      spec,
      kind: spec.split(":")[0],
      start_day: "2017-06-01",
      end_day: "2017-06-30",
      days: 30,
      label,
      precision: "month",
      partial: false,
      partial_reasons: [],
      subject_id: null,
      coverage: { state: "partial", warnings: [{ code: "gaps", message: "Some months in this period have no recorded plays from any source." }], counts: { events: 9, plays: 9, listened_ms: 0, unknown_duration: 0, day_precision: 0, unmatched: 0, active_days: 3 }, covered_days: 20, days: 30, sources: [] },
      ...over,
    },
  ],
});

function Harness({ initial, onChange, onResolved }: { initial: string | null; onChange?: (spec: string) => void; onResolved?: (p: ResolvedPeriod | null) => void }) {
  const [value, setValue] = useState(initial);
  return (
    <>
      <PeriodPicker
        value={value}
        onChange={(spec) => {
          onChange?.(spec);
          setValue(spec);
        }}
        onResolved={onResolved}
        label="Soundtrack period"
      />
      <output data-testid="value">{value}</output>
    </>
  );
}

const render = (ui: ReactElement) => rtlRender(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>{ui}</QueryClientProvider>);

beforeEach(() => {
  tm.periods.mockReset().mockResolvedValue(available());
  tm.resolve.mockReset().mockImplementation(async (spec: string) => resolved(spec, `Label of ${spec}`));
});

describe("PeriodPicker", () => {
  it("shows the server's name, days and coverage for the value", async () => {
    const onResolved = vi.fn();
    render(<Harness initial="month:2017-06" onResolved={onResolved} />);
    expect(screen.getByRole("group", { name: "Soundtrack period" })).toBeInTheDocument();
    expect(screen.getByRole("combobox", { name: "Month" })).toHaveTextContent("June");
    expect(screen.getByLabelText("Year")).toHaveValue("2017");
    expect(await screen.findByTestId("timemachine-period-label")).toHaveTextContent("Label of month:2017-06");
    expect(tm.resolve).toHaveBeenCalledWith("month:2017-06");
    expect(screen.getByTestId("timemachine-period-resolved")).toHaveTextContent("Partly covered");
    await waitFor(() => expect(onResolved).toHaveBeenCalledWith(expect.objectContaining({ spec: "month:2017-06" })));
  });

  it("sends only complete specs while typing, and says what's wrong", async () => {
    const onChange = vi.fn();
    const user = userEvent.setup();
    render(<Harness initial="year:2017" onChange={onChange} />);
    const year = screen.getByLabelText("Year");
    await user.clear(year);
    await user.type(year, "1969");
    expect(onChange).not.toHaveBeenCalled();
    expect(await screen.findByTestId("timemachine-period-invalid")).toHaveTextContent("Enter a year from 1970 to 2100.");
    await user.clear(year);
    await user.type(year, "2019");
    expect(onChange).toHaveBeenLastCalledWith("year:2019");
    expect(onChange).toHaveBeenCalledTimes(1);
    expect(screen.queryByTestId("timemachine-period-invalid")).toBeNull();
    expect(await screen.findByText("Label of year:2019")).toBeInTheDocument();
  });

  it("changes the kind with the keyboard and keeps the year", async () => {
    const user = userEvent.setup();
    render(<Harness initial="year:2017" />);
    await user.click(screen.getByRole("combobox", { name: "Kind of period" }));
    await user.click(await screen.findByRole("option", { name: "Season" }));
    expect(screen.getByTestId("value")).toHaveTextContent(/^season:2017-(spring|summer|autumn|winter)$/);
    await user.click(screen.getByRole("combobox", { name: "Season" }));
    await user.click(await screen.findByRole("option", { name: "Summer" }));
    expect(screen.getByTestId("value")).toHaveTextContent("season:2017-summer");
    await user.click(screen.getByRole("combobox", { name: "Kind of period" }));
    await user.click(await screen.findByRole("option", { name: "Years ago" }));
    expect(screen.getByTestId("value")).toHaveTextContent("ago:1y");
    await user.click(screen.getByRole("combobox", { name: "Kind of period" }));
    await user.click(await screen.findByRole("option", { name: "Your first year" }));
    expect(screen.getByTestId("value")).toHaveTextContent("first-year");
  });

  it("offers listening eras and life chapters only when there are some", async () => {
    const user = userEvent.setup();
    const { unmount } = render(<Harness initial="year:2017" />);
    await user.click(screen.getByRole("combobox", { name: "Kind of period" }));
    expect(screen.queryByRole("option", { name: "Listening era" })).toBeNull();
    expect(screen.queryByRole("option", { name: "Life chapter" })).toBeNull();
    await user.keyboard("{Escape}");
    unmount();
    tm.periods.mockResolvedValue(available({ eras: [{ spec: `era:${ERA}`, label: "Synthwave era", start_day: "2016-01-01", end_day: "2017-06-30" }] }));
    render(<Harness initial="year:2017" />);
    await waitFor(() => expect(tm.periods).toHaveBeenCalled());
    await user.click(screen.getByRole("combobox", { name: "Kind of period" }));
    await user.click(await screen.findByRole("option", { name: "Listening era" }));
    expect(screen.getByTestId("value")).toHaveTextContent(`era:${ERA}`);
    expect(screen.getByRole("combobox", { name: "Listening era" })).toHaveTextContent("Synthwave era");
  });

  it("builds weeks, ranges and random months", async () => {
    const user = userEvent.setup();
    render(<Harness initial="week:2017-W24" />);
    const day = screen.getByLabelText("A day in the week");
    expect(day).toHaveValue("2017-06-12");
    expect(screen.getByText("Week 24 of 2017")).toBeInTheDocument();
    await user.clear(day);
    await user.type(day, "2021-01-02");
    expect(screen.getByTestId("value")).toHaveTextContent("week:2020-W53");
    await user.click(screen.getByRole("combobox", { name: "Kind of period" }));
    await user.click(await screen.findByRole("option", { name: "A random month" }));
    expect(screen.getByTestId("value")).toHaveTextContent(/^random$/);
    await user.click(screen.getByTestId("timemachine-period-reroll"));
    expect(screen.getByTestId("value")).toHaveTextContent(/^random:\d{1,9}$/);
  });

  it("starts from the current year when nothing was chosen, and shows the server's refusal", async () => {
    tm.resolve.mockRejectedValue(new ApiError({ status: 422, code: "validation_error", message: "Invalid", details: { fields: { period: ["years go from 1970 to 2100"] } } }));
    render(<Harness initial={null} />);
    await waitFor(() => expect(screen.getByTestId("value")).toHaveTextContent(/^year:\d{4}$/));
    expect(await screen.findByTestId("timemachine-period-error")).toHaveTextContent("Years go from 1970 to 2100");
  });

  it("offers only the kinds asked for, starting with the first", async () => {
    const onChange = vi.fn();
    const user = userEvent.setup();
    render(<PeriodPicker value={null} onChange={onChange} kinds={["ago", "decade"]} />);
    await waitFor(() => expect(onChange).toHaveBeenCalledWith("ago:1y"));
    await user.click(screen.getByRole("combobox", { name: "Kind of period" }));
    expect((await screen.findAllByRole("option")).map((o) => o.textContent)).toEqual(["Decade", "Years ago"]);
  });

  it("names a missing era or chapter", async () => {
    tm.resolve.mockRejectedValue(new ApiError({ status: 404, code: "not_found", message: "Not found." }));
    render(<Harness initial={`chapter:${ERA}`} />);
    expect(await screen.findByTestId("timemachine-period-error")).toHaveTextContent("That listening era or life chapter isn’t there any more.");
    expect(within(screen.getByRole("group", { name: "Soundtrack period" })).getByRole("combobox", { name: "Life chapter" })).toHaveTextContent("This life chapter");
  });
});
