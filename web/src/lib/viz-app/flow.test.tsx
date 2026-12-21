import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, expect, it, vi } from "vitest";
import { EntityPicker, useEntityLists } from "@/components/flow/editor/entity-picker";
import { CATALOG } from "@/lib/flow/editor/test-catalog";
import { conditionPicker } from "@/lib/flow/editor/fields";
import { reasonLabel } from "@/lib/flow/run-states";
import { renderWithQueries } from "@/lib/insights/w4/testing";
import { vizPreset } from "./fixtures";
import { presetHint } from "./flow";

const calls = vi.hoisted(() => ({ presets: vi.fn() }));
vi.mock("./api", async (original) => {
  const actual = await original<typeof import("./api")>();
  return { ...actual, vizApi: { ...actual.vizApi, presets: calls.presets } };
});

beforeEach(() => {
  calls.presets.mockReset();
  calls.presets.mockResolvedValueOnce({ items: [vizPreset({ ref: "builtin:aurora", name: "Aurora" })], next_cursor: "two" });
  calls.presets.mockResolvedValueOnce({ items: [vizPreset({ ref: "preset:1", name: "Strobe", flashing: "strong" })], next_cursor: null });
});

function Picker({ onChange }: { onChange: (value: string | null) => void }) {
  const lists = useEntityLists(new Set(["visualizer_preset"]), CATALOG);
  return <EntityPicker type="visualizer_preset" value="builtin:aurora" onChange={onChange} label="Preset" lists={lists} labels={{}} onLabel={() => {}} />;
}

it("a workflow's step chooses a preset by name, from every page of the list", async () => {
  const onChange = vi.fn();
  renderWithQueries(<Picker onChange={onChange} />);
  await waitFor(() => expect(screen.getByRole("button", { name: /Preset/ })).toHaveTextContent("Aurora"));
  expect(calls.presets.mock.calls.map(([query]) => query.cursor)).toEqual([undefined, "two"]);
  await userEvent.click(screen.getByRole("button", { name: /Preset/ }));
  const strobe = await screen.findByRole("option", { name: /Strobe/ });
  expect(strobe).toHaveTextContent("strong flashing");
  await userEvent.click(strobe);
  expect(onChange).toHaveBeenCalledWith("preset:1");
});

it("conditions on the preset use the same picker, and failures have a sentence", () => {
  expect(conditionPicker({ id: "visualizer.preset", type: "text", entity: "visualizer_preset", subject: null })).toBe("visualizer_preset");
  expect(presetHint({ flashing: "none", shared_by: "Ana" })).toBe("by Ana");
  expect(presetHint({ flashing: "none", shared_by: null })).toBeUndefined();
  for (const code of ["device_offline", "visualizer_no_answer", "visualizer_strong", "not_available"]) expect(reasonLabel(code)).toMatch(/^[A-Z].* /);
});
