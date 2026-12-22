import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeAll, describe, expect, it, vi } from "vitest";
import { expectAccessible } from "@/lib/insights/w4/testing";
import { DEVICE_DEFAULTS } from "@/lib/viz-app/device";
import type { VizQuality } from "@/lib/viz-app/types";
import { CustomQuality } from "./device-section";

beforeAll(() => {
  // Radix Select uses pointer capture and scrolling, which jsdom lacks.
  Element.prototype.hasPointerCapture ??= () => false;
  Element.prototype.releasePointerCapture ??= () => undefined;
  Element.prototype.scrollIntoView ??= () => undefined;
});

const quality: VizQuality = { max_fps: 60, scale: 1, max_ratio: 1.5, max_pixels: 2_100_000, particles: 20_000, texture_size: 1024, shader_steps: 0.85, effects: 2, fft_size: 4096, analysis_rate: 60, antialias: true, detail_3d: 0.75, live_transitions: true };

function setUp(q: VizQuality = quality) {
  const save = vi.fn();
  const device = { ...DEVICE_DEFAULTS, profile: "custom" as const, quality: q };
  render(<CustomQuality device={device} save={save} quality={q} />);
  return { save, saved: () => save.mock.lastCall?.[0].quality as VizQuality };
}

describe("Custom quality", () => {
  it("offers every number the engine reads, each with its name", async () => {
    setUp();
    const box = screen.getByTestId("viz-custom-quality");
    for (const name of [
      "Frames a second, at most",
      "Resolution",
      "Sharpness on dense screens, at most",
      "Particles, at most",
      "Effects",
      "Detail of 3D scenes",
      "Detail of drawn effects",
      "Listening, times a second",
    ])
      expect(within(box).getByRole("slider", { name })).toBeInTheDocument();
    for (const name of ["Picture size, at most", "Images in the picture, at most", "Detail of the sound"]) expect(within(box).getByRole("combobox", { name })).toBeInTheDocument();
    expect(within(box).getByRole("switch", { name: "Smooth edges" })).toBeChecked();
    expect(within(box).getByRole("switch", { name: "Both presets move while one changes into the next" })).toBeChecked();
    expect(within(box).getByRole("slider", { name: "Sharpness on dense screens, at most" })).toHaveAttribute("aria-valuetext", "1.5×");
    await expectAccessible(box);
  });

  it("saves each one, keeping the others", async () => {
    const user = userEvent.setup();
    const { save, saved } = setUp();
    await user.click(screen.getByRole("combobox", { name: "Picture size, at most" }));
    await user.click(await screen.findByRole("option", { name: "8.4 million (4K)" }));
    expect(saved()).toEqual({ ...quality, max_pixels: 8_400_000 });
    await user.click(screen.getByRole("combobox", { name: "Images in the picture, at most" }));
    await user.click(await screen.findByRole("option", { name: "4,096 px" }));
    expect(saved()).toMatchObject({ texture_size: 4096 });
    await user.click(screen.getByRole("combobox", { name: "Detail of the sound" }));
    await user.click(await screen.findByRole("option", { name: "8,192 bands (finest)" }));
    expect(saved()).toMatchObject({ fft_size: 16384 });
    await user.click(screen.getByRole("switch", { name: "Both presets move while one changes into the next" }));
    expect(saved()).toMatchObject({ live_transitions: false });
    const listening = screen.getByRole("slider", { name: "Listening, times a second" });
    listening.focus();
    await user.keyboard("{ArrowRight}");
    await waitFor(() => expect(saved()).toMatchObject({ analysis_rate: 61 }));
    const steps = screen.getByRole("slider", { name: "Detail of drawn effects" });
    steps.focus();
    await user.keyboard("{ArrowRight}");
    await waitFor(() => expect(saved().shader_steps).toBeCloseTo(0.9));
    const ratio = screen.getByRole("slider", { name: "Sharpness on dense screens, at most" });
    ratio.focus();
    await user.keyboard("{ArrowLeft}");
    await waitFor(() => expect(saved()).toMatchObject({ max_ratio: 1.25 }));
    expect(save).toHaveBeenCalledTimes(7);
  });

  it("shows a stored number that is none of the usual ones", async () => {
    const user = userEvent.setup();
    setUp({ ...quality, max_pixels: 3_000_000 });
    expect(screen.getByRole("combobox", { name: "Picture size, at most" })).toHaveTextContent("3 million");
    await user.click(screen.getByRole("combobox", { name: "Picture size, at most" }));
    const names = (await screen.findAllByRole("option")).map((o) => o.textContent);
    expect(names.indexOf("3 million")).toBe(names.indexOf("2.1 million (Full HD)") + 1);
  });
});
