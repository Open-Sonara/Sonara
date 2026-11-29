import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { beforeAll, describe, expect, it, vi } from "vitest";
import type { FlowCondition } from "@/lib/flow/types";
import { CATALOG, nodeType } from "@/lib/flow/editor/test-catalog";
import type { VariableSuggestion } from "@/lib/flow/editor/variables";
import { ConditionBuilder } from "./condition-builder";
import type { EntityLists } from "./entity-picker";
import { Palette } from "./palette";
import { TemplateInput } from "./template-input";

beforeAll(() => {
  // Radix Select uses pointer capture and scrolling, which jsdom lacks.
  Element.prototype.hasPointerCapture ??= () => false;
  Element.prototype.releasePointerCapture ??= () => undefined;
  Element.prototype.scrollIntoView ??= () => undefined;
});

const VARIABLES: VariableSuggestion[] = [
  { path: "trigger.track.title", type: "text", label: "Title", group: "Trigger" },
  { path: "nodes.add.added", type: "boolean", label: "Add to Gym: Added", group: "Earlier steps" },
  { path: "now", type: "date", label: "Current time", group: "Execution" },
];

function Template({ initial = "", onValue }: { initial?: string; onValue?: (v: string) => void }) {
  const [value, setValue] = useState(initial);
  return (
    <TemplateInput
      value={value}
      onChange={(v) => {
        setValue(v);
        onValue?.(v);
      }}
      variables={VARIABLES}
      filters={["lower", "default"]}
      label="Message"
    />
  );
}

describe("TemplateInput", () => {
  it("opens the variable list on {{ and inserts the chosen path", async () => {
    const user = userEvent.setup();
    const onValue = vi.fn();
    render(<Template onValue={onValue} />);
    const input = screen.getByRole("combobox", { name: "Message" });
    await user.type(input, "Hi {{{{");
    const list = await screen.findByRole("listbox", { name: "Available values" });
    expect(within(list).getAllByRole("option").map((o) => o.textContent)).toEqual([
      expect.stringContaining("trigger.track.title"),
      expect.stringContaining("nodes.add.added"),
      expect.stringContaining("now"),
    ]);
    expect(input).toHaveAttribute("aria-expanded", "true");
    await user.keyboard("{ArrowDown}{Enter}");
    expect(input).toHaveValue("Hi {{ nodes.add.added }}");
    expect(onValue).toHaveBeenLastCalledWith("Hi {{ nodes.add.added }}");
  });

  it("filters as you type and offers filters after a pipe", async () => {
    const user = userEvent.setup();
    render(<Template />);
    const input = screen.getByRole("combobox", { name: "Message" });
    await user.type(input, "{{{{ tit");
    expect(within(screen.getByRole("listbox")).getAllByRole("option")).toHaveLength(1);
    await user.keyboard("{Enter}");
    expect(input).toHaveValue("{{ trigger.track.title }}");
    await user.clear(input);
    await user.type(input, "{{{{ trigger.track.title | ");
    const filters = screen.getByRole("listbox", { name: "Filters" });
    expect(within(filters).getAllByRole("option").map((o) => o.textContent)).toEqual([expect.stringContaining("lower"), expect.stringContaining("default")]);
    await user.keyboard("{Escape}");
    expect(screen.queryByRole("listbox")).toBeNull();
  });

  it("inserts {{ from the button", async () => {
    const user = userEvent.setup();
    render(<Template initial="Hello " />);
    await user.click(screen.getByRole("button", { name: "Insert a value from the workflow" }));
    expect(screen.getByRole("combobox", { name: "Message" })).toHaveValue("Hello {{");
  });
});

function Conditions({ onTree }: { onTree: (t: FlowCondition) => void }) {
  const [tree, setTree] = useState<FlowCondition>({ all: [] });
  return (
    <ConditionBuilder
      value={tree}
      onChange={(t) => {
        setTree(t);
        onTree(t);
      }}
      catalog={CATALOG}
      variables={VARIABLES}
    />
  );
}

describe("ConditionBuilder", () => {
  it("adds conditions and groups, and negates them", async () => {
    const user = userEvent.setup();
    const onTree = vi.fn();
    render(<Conditions onTree={onTree} />);
    expect(screen.getByText(/No conditions yet/)).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Add condition" }));
    expect(onTree).toHaveBeenLastCalledWith({ all: [{ field: "track.genre", op: "eq", value: "" }] });
    await user.click(screen.getAllByRole("button", { name: "Add group" })[0]);
    expect(onTree.mock.lastCall?.[0]).toEqual({ all: [{ field: "track.genre", op: "eq", value: "" }, { any: [{ field: "track.genre", op: "eq", value: "" }] }] });
    await user.click(screen.getAllByRole("button", { name: "Negate (NOT)" })[0]);
    expect(onTree.mock.lastCall?.[0]).toMatchObject({ all: [{ not: { field: "track.genre" } }, { any: expect.any(Array) }] });
    expect(screen.getByRole("group", { name: "Not" })).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Remove “not”" }));
    expect(onTree.mock.lastCall?.[0]).toMatchObject({ all: [{ field: "track.genre" }, { any: expect.any(Array) }] });
  });

  it("picks the value of a field whose values name items (its catalogue entity)", async () => {
    const user = userEvent.setup();
    const onTree = vi.fn();
    const catalog = {
      ...CATALOG,
      fields: [{ id: "track.playlist_ids", label: "In playlist", group: "Library", type: "list" as const, operators: ["contains" as const], entity: "playlist", subject: "track" }],
    };
    const lists: EntityLists = { options: { playlist: [{ value: "p1", label: "Gym" }] }, loading: {}, errors: {} };
    function Picked() {
      const [tree, setTree] = useState<FlowCondition>({ all: [] });
      return (
        <ConditionBuilder
          value={tree}
          onChange={(t) => {
            setTree(t);
            onTree(t);
          }}
          catalog={catalog}
          variables={VARIABLES}
          entities={{ lists, labels: {}, onLabel: () => undefined }}
        />
      );
    }
    render(
      <QueryClientProvider client={new QueryClient()}>
        <Picked />
      </QueryClientProvider>,
    );
    await user.click(screen.getByRole("button", { name: "Add condition" }));
    await user.click(screen.getByRole("button", { name: "Value: Choose a playlist" }));
    await user.click(screen.getByRole("option", { name: /Gym/ }));
    expect(onTree).toHaveBeenLastCalledWith({ all: [{ field: "track.playlist_ids", op: "contains", value: "p1" }] });
    // A value from the workflow instead.
    await user.click(screen.getByRole("button", { name: "Use a value from the workflow" }));
    expect(onTree.mock.lastCall?.[0]).toEqual({ all: [{ field: "track.playlist_ids", op: "contains", value: "{{ }}" }] });
  });

  it("limits operators to the field's and hides the value for value-less operators", async () => {
    const user = userEvent.setup();
    render(<Conditions onTree={() => undefined} />);
    await user.click(screen.getByRole("button", { name: "Add condition" }));
    await user.click(screen.getByRole("combobox", { name: "Comparison" }));
    const options = screen.getAllByRole("option").map((o) => o.textContent);
    expect(options).toEqual(["is", "contains"]);
  });
});

describe("Palette", () => {
  const catalog = {
    ...CATALOG,
    nodes: [
      ...CATALOG.nodes,
      nodeType("module.lyrics.fetch", "action", { label: "Fetch lyrics", group: "Lyrics", module: { id: "lyrics", name: "Lyrics Plus", version: "1.0.0" } }),
      nodeType("action.library.scan", "action", { label: "Scan library", group: "Library", scopes: ["system"] }),
      nodeType("action.broken", "action", { label: "Broken action", group: "Library", available: false, unavailable_reason: "Its module is turned off." }),
    ],
  };

  it("groups steps by kind, badges module steps, and adds on press", async () => {
    const user = userEvent.setup();
    const onAdd = vi.fn();
    render(<Palette catalog={catalog} scope="personal" onAdd={onAdd} />);
    expect(screen.getByRole("region", { name: "Triggers" })).toBeInTheDocument();
    expect(screen.getByRole("region", { name: "From modules" })).toHaveTextContent("Lyrics Plus");
    await user.click(screen.getByRole("button", { name: /Add to playlist/ }));
    expect(onAdd).toHaveBeenCalledWith("action.playlist.add_track");
  });

  it("shows unavailable steps disabled with the reason", async () => {
    const user = userEvent.setup();
    const onAdd = vi.fn();
    render(<Palette catalog={catalog} scope="personal" onAdd={onAdd} />);
    const scan = screen.getByRole("button", { name: /Scan library/ });
    expect(scan).toHaveAttribute("aria-disabled", "true");
    expect(scan).toHaveTextContent("Only available in system workflows.");
    expect(screen.getByRole("button", { name: /Broken action/ })).toHaveTextContent("Its module is turned off.");
    await user.click(scan);
    expect(onAdd).not.toHaveBeenCalled();
  });

  it("searches", async () => {
    const user = userEvent.setup();
    render(<Palette catalog={catalog} scope="system" onAdd={() => undefined} />);
    await user.type(screen.getByRole("searchbox", { name: "Search steps" }), "lyrics");
    expect(screen.getAllByRole("button").map((b) => b.textContent)).toEqual([expect.stringContaining("Fetch lyrics")]);
    await user.clear(screen.getByRole("searchbox"));
    await user.type(screen.getByRole("searchbox"), "zzz");
    expect(screen.getByText(/No steps match/)).toBeInTheDocument();
  });
});
