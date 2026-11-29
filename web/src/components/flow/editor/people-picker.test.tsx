import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { beforeAll, describe, expect, it, vi } from "vitest";
import type { FlowPerson } from "@/lib/flow/types";
import { EntityPicker, PeoplePicker, type EntityLists } from "./entity-picker";

const PEOPLE: FlowPerson[] = [
  { id: "0190a000-0000-7000-8000-000000000001", username: "ada", display_name: "Ada" },
  { id: "0190a000-0000-7000-8000-000000000002", username: "bo", display_name: "Bo" },
];
const people = vi.fn(async (params: { q?: string; ids?: string[] }) => ({
  items: params.ids ? PEOPLE.filter((p) => params.ids?.includes(p.id)) : PEOPLE.filter((p) => p.username.includes((params.q ?? "").toLowerCase())),
}));

vi.mock("@/lib/flow/api", async (importOriginal) => {
  const original = await importOriginal<typeof import("@/lib/flow/api")>();
  return { ...original, flowApi: { ...original.flowApi, people: (params: { q?: string; ids?: string[] }) => people(params) } };
});

beforeAll(() => {
  Element.prototype.hasPointerCapture ??= () => false;
  Element.prototype.releasePointerCapture ??= () => undefined;
  Element.prototype.scrollIntoView ??= () => undefined;
});

function Wrap({ children }: { children: React.ReactNode }) {
  return <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>{children}</QueryClientProvider>;
}

function People({ initial, onValue, templates = false }: { initial: string[]; onValue: (v: string[]) => void; templates?: boolean }) {
  const [value, setValue] = useState<string[]>(initial);
  return (
    <PeoplePicker
      value={value}
      onChange={(v) => {
        setValue(v);
        onValue(v);
      }}
      label="People"
      labels={{}}
      onLabel={() => undefined}
      renderTemplate={templates ? (entry, i) => <span data-testid={`template-${i}`}>{entry}</span> : undefined}
    />
  );
}

describe("PeoplePicker", () => {
  it("names people chosen earlier, adds from a search and removes them", async () => {
    const user = userEvent.setup();
    const onValue = vi.fn();
    render(
      <Wrap>
        <People initial={[PEOPLE[0].id]} onValue={onValue} />
      </Wrap>,
    );
    const chosen = await screen.findByRole("list", { name: "People: chosen" });
    expect(await within(chosen).findByText("Ada")).toBeInTheDocument();
    expect(people).toHaveBeenCalledWith({ ids: [PEOPLE[0].id] });
    await user.click(screen.getByRole("button", { name: "Add to People" }));
    await user.type(screen.getByRole("textbox", { name: "Search: Add to People" }), "bo");
    await user.click(await screen.findByRole("option", { name: /Bo/ }));
    expect(onValue).toHaveBeenLastCalledWith([PEOPLE[0].id, PEOPLE[1].id]);
    await user.click(screen.getByRole("button", { name: "Remove Ada" }));
    expect(onValue).toHaveBeenLastCalledWith([PEOPLE[1].id]);
  });

  it("adds values from the workflow when expressions are allowed", async () => {
    const user = userEvent.setup();
    const onValue = vi.fn();
    render(
      <Wrap>
        <People initial={["{{ trigger.input.who }}"]} onValue={onValue} templates />
      </Wrap>,
    );
    expect(screen.getByTestId("template-0")).toHaveTextContent("{{ trigger.input.who }}");
    await user.click(screen.getByRole("button", { name: "Add a value from the workflow" }));
    expect(onValue).toHaveBeenLastCalledWith(["{{ trigger.input.who }}", "{{ }}"]);
  });
});

describe("EntityPicker for one person", () => {
  it("shows the name of the person chosen earlier", async () => {
    const lists: EntityLists = { options: {}, loading: {}, errors: {} };
    render(
      <Wrap>
        <EntityPicker type="user" value={PEOPLE[1].id} onChange={() => undefined} label="For whom" lists={lists} labels={{}} onLabel={() => undefined} />
      </Wrap>,
    );
    expect(await screen.findByRole("button", { name: "For whom: Bo" })).toBeInTheDocument();
  });

  it("lists subscriptions from the loaded list", async () => {
    const user = userEvent.setup();
    const onChange = vi.fn();
    const lists: EntityLists = { options: { subscription: [{ value: "s1", label: "Weekly picks", hint: "youtube" }] }, loading: {}, errors: {} };
    render(
      <Wrap>
        <EntityPicker type="subscription" value={null} onChange={onChange} label="Subscription" lists={lists} labels={{}} onLabel={() => undefined} />
      </Wrap>,
    );
    await user.click(screen.getByRole("button", { name: "Subscription: Choose a subscription" }));
    await user.click(screen.getByRole("option", { name: /Weekly picks/ }));
    expect(onChange).toHaveBeenLastCalledWith("s1");
  });
});
