import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import type { SeekBarStyle } from "@/lib/api/types";
import { SONARA_COMPONENTS } from "@/lib/theme/components";
import { barCount, SeekSlider } from "./waveform-seek";

const bars = Array.from({ length: 160 }, (_, i) => (i * 7) % 255);
const markers = { markers: [{ position_ms: 61_000, label: "Verse 2", kind: "chapter" as const }], ranges: [{ start_ms: 0, end_ms: 20_000, label: "Intro", tone: "warning" as const }] };

function draw(style: SeekBarStyle, value = 10, extra: Partial<Parameters<typeof SeekSlider>[0]> = {}) {
  return render(
    <SeekSlider style={style} seek={{ ...SONARA_COMPONENTS.seek_bar, style }} bars={bars} value={value} max={200} disabled={false} valueText="0:10 of 3:20" onValueChange={() => undefined} onValueCommit={() => undefined} {...extra} />,
  );
}

describe("the seek bar styles", () => {
  it.each([
    ["plain", "plain-seek"],
    ["thin", "thin-seek"],
    ["waveform", "waveform-seek"],
    ["mirrored", "mirrored-seek"],
    ["dots", "dots-seek"],
  ] as const)("%s is the same accessible slider", (style, testId) => {
    draw(style);
    const root = screen.getByTestId(testId);
    expect(root).toHaveAttribute("data-seek-style", style);
    const slider = screen.getByRole("slider", { name: "Seek" });
    expect(slider).toHaveAttribute("aria-valuetext", "0:10 of 3:20");
    expect(slider).toHaveAttribute("aria-valuemax", "200");
  });

  it("draws mirrored bars with their reflection and dots as circles", () => {
    const { container, unmount } = draw("mirrored");
    expect(container.querySelectorAll("[data-seek-played] g, svg > g > g").length).toBeGreaterThan(0);
    unmount();
    const dots = draw("dots");
    expect(dots.container.querySelectorAll("circle").length).toBeGreaterThan(0);
  });

  it("a module seek bar draws under a transparent slider that keeps the keyboard", () => {
    draw("module", 10, { frame: <div data-testid="frame-here" /> });
    expect(screen.getByTestId("module-seek")).toBeInTheDocument();
    expect(screen.getByTestId("frame-here")).toBeInTheDocument();
    expect(screen.getByRole("slider", { name: "Seek" })).toBeInTheDocument();
  });

  it("shows markers on every style and says where the position is", () => {
    draw("thin", 10, { markers });
    expect(screen.getAllByTestId("seek-marker")).toHaveLength(1);
    expect(screen.getByTestId("seek-range")).toHaveAttribute("data-tone", "warning");
    expect(screen.getByRole("slider", { name: "Seek" })).toHaveAttribute("aria-valuetext", "0:10 of 3:20, in Intro");
  });

  it("draws the bars of a long song over the part they show, and a plain line over the rest", () => {
    const parts = (value: number, style: SeekBarStyle = "waveform") => {
      const { container, unmount } = draw(style, value, { covered: 0.25 }); // the first 50 of 200 seconds
      const width = Number(container.querySelector("svg")!.getAttribute("viewBox")!.split(" ")[2]);
      const line = screen.getByTestId("seek-unknown");
      const from = Number(line.getAttribute("x"));
      const played = container.querySelectorAll("[data-seek-played] rect").length;
      const seen = { from: from / width, to: (from + Number(line.getAttribute("width"))) / width, played };
      unmount();
      return seen;
    };
    const start = parts(0);
    expect(start.played).toBe(0);
    expect(start.from).toBeCloseTo(0.25, 1);
    expect(start.to).toBeCloseTo(1);
    // half of the covered part played: half of the bars
    expect(parts(25).played).toBeCloseTo(40, -1);
    // beyond it: all bars, and the line up to the position
    const later = parts(100);
    expect(later.played).toBe(81);
    expect(later.from).toBeCloseTo(0.5);
    expect(parts(100, "mirrored").from).toBeCloseTo(0.5);
    expect(parts(200, "dots").from).toBeCloseTo(1);
    draw("waveform", 10);
    expect(screen.queryByTestId("seek-unknown")).toBeNull();
  });

  it("fits the bars to the width, the theme's count and the gap", () => {
    expect(barCount(400, 1, 100, 160)).toBe(100);
    expect(barCount(400, 4, 160, 160)).toBe(66);
    expect(barCount(400, 1, 160, 160, 5)).toBe(66);
    expect(barCount(0, 1, 120, 160)).toBe(80);
    expect(barCount(20, 4, 120, 160)).toBe(8);
  });
});
