import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { beforeAll, describe, expect, it, vi } from "vitest";
import { serializeConditions } from "@/lib/storage/conditions";
import type { ConditionNode, RuleField } from "@/lib/storage/types";
import { ConditionEditor } from "./condition-editor";

beforeAll(() => {
  // Radix Select uses pointer capture and scrolling, which jsdom lacks.
  Element.prototype.hasPointerCapture ??= () => false;
  Element.prototype.releasePointerCapture ??= () => undefined;
  Element.prototype.scrollIntoView ??= () => undefined;
});

const FIELDS: RuleField[] = [
  { id: "size_bytes", label: "Size", type: "bytes", ops: ["gt", "lt"] },
  { id: "last_played_at", label: "Last played", type: "date", ops: ["not_in_last", "in_last"] },
  { id: "format", label: "Format", type: "enum", ops: ["eq", "in"], options: [{ value: "flac", label: "FLAC" }, { value: "mp3", label: "MP3" }] },
];

function Editor({ onTree, initial = { all: [] } }: { onTree: (t: ConditionNode) => void; initial?: ConditionNode }) {
  const [tree, setTree] = useState<ConditionNode>(initial);
  return (
    <ConditionEditor
      value={tree}
      onChange={(t) => {
        setTree(t);
        onTree(t);
      }}
      fields={FIELDS}
    />
  );
}

describe("ConditionEditor", () => {
  it("adds conditions and groups, negates them, and serializes what's left", async () => {
    const user = userEvent.setup();
    const onTree = vi.fn();
    render(<Editor onTree={onTree} />);
    expect(screen.getByText(/everything of this type matches/)).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Add condition" }));
    expect(onTree).toHaveBeenLastCalledWith({ all: [{ field: "size_bytes", op: "gt", value: null }] });
    await user.click(screen.getAllByRole("button", { name: "Add group" })[0]);
    expect(onTree.mock.lastCall?.[0]).toEqual({ all: [{ field: "size_bytes", op: "gt", value: null }, { any: [{ field: "size_bytes", op: "gt", value: null }] }] });
    await user.click(screen.getAllByRole("button", { name: "Turn into its opposite (not)" })[0]);
    expect(onTree.mock.lastCall?.[0]).toMatchObject({ all: [{ not: { field: "size_bytes" } }, { any: expect.any(Array) }] });
    await user.click(screen.getByRole("button", { name: "Remove “not”" }));
    expect(onTree.mock.lastCall?.[0]).toMatchObject({ all: [{ field: "size_bytes" }, { any: expect.any(Array) }] });
  });

  it("types sizes with a unit, in bytes", async () => {
    const user = userEvent.setup();
    const onTree = vi.fn();
    render(<Editor onTree={onTree} initial={{ all: [{ field: "size_bytes", op: "gt", value: null }] }} />);
    await user.type(screen.getByRole("spinbutton", { name: "Value: amount" }), "100");
    expect(onTree.mock.lastCall?.[0]).toEqual({ all: [{ field: "size_bytes", op: "gt", value: 100 * 1024 ** 2 }] });
  });

  it("takes periods for 'within the last', in seconds", async () => {
    const user = userEvent.setup();
    const onTree = vi.fn();
    render(<Editor onTree={onTree} initial={{ all: [{ field: "last_played_at", op: "not_in_last", value: 30 * 86_400 }] }} />);
    const amount = screen.getByRole("spinbutton", { name: "Value: amount" });
    expect(amount).toHaveValue(30);
    await user.clear(amount);
    await user.type(amount, "2");
    expect(onTree.mock.lastCall?.[0]).toEqual({ all: [{ field: "last_played_at", op: "not_in_last", value: 2 * 86_400 }] });
  });

  it("chooses several values for 'is one of'", async () => {
    const user = userEvent.setup();
    const onTree = vi.fn();
    render(<Editor onTree={onTree} initial={{ all: [{ field: "format", op: "in", value: [] }] }} />);
    const values = screen.getByRole("group", { name: "Values" });
    await user.click(within(values).getByRole("button", { name: "FLAC" }));
    await user.click(within(values).getByRole("button", { name: "MP3" }));
    expect(onTree.mock.lastCall?.[0]).toEqual({ all: [{ field: "format", op: "in", value: ["flac", "mp3"] }] });
    expect(within(values).getByRole("button", { name: "FLAC" })).toHaveAttribute("aria-pressed", "true");
    expect(serializeConditions(onTree.mock.lastCall?.[0])).toEqual({ all: [{ field: "format", op: "in", value: ["flac", "mp3"] }] });
  });

  it("shows problems under their rows", () => {
    render(<ConditionEditor value={{ all: [{ field: "size_bytes", op: "gt", value: null }] }} onChange={vi.fn()} fields={FIELDS} problems={{ "0": "Enter a number." }} />);
    expect(within(screen.getByTestId("storage-condition")).getByRole("alert")).toHaveTextContent("Enter a number.");
  });
});
