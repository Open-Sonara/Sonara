import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { Memory } from "@/lib/timemachine/memories";
import type { DraftReference } from "@/lib/timemachine/references";
import { MemoryFormDialog } from "./memory-form";

const { memories } = vi.hoisted(() => ({ memories: { create: vi.fn(), update: vi.fn() } }));
vi.mock("next/navigation", () => ({ useRouter: () => ({ push: vi.fn(), replace: vi.fn() }), usePathname: () => "/time-machine/memories" }));
vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));
vi.mock("@/lib/auth/auth-provider", () => ({ useCurrentUser: () => ({ id: "me", permissions: ["library.stream"] }), useAuth: () => ({ user: { id: "me", permissions: ["library.stream"] }, features: {} }) }));
vi.mock("@/lib/timemachine/memories", async (original) => {
  const actual = await original<typeof import("@/lib/timemachine/memories")>();
  return { ...actual, memoriesApi: { ...actual.memoriesApi, ...memories } };
});

function wrap(node: ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={client}>{node}</QueryClientProvider>);
}

const saved = (over: Partial<Memory> = {}): Memory => ({
  id: "m1",
  title: "Summer",
  note: null,
  written_by: "you",
  image: null,
  date: null,
  tags: [],
  remind_on: null,
  refs_count: 0,
  created_at: "2026-12-13T10:00:00Z",
  updated_at: "2026-12-13T10:00:00Z",
  refs: [],
  ...over,
});

beforeEach(() => {
  memories.create.mockReset().mockImplementation(async () => saved());
  memories.update.mockReset().mockImplementation(async () => saved());
});

describe("MemoryFormDialog", () => {
  it("needs something to remember and a date it can read", async () => {
    wrap(<MemoryFormDialog open onOpenChange={() => undefined} />);
    fireEvent.click(screen.getByTestId("timemachine-memory-save"));
    expect(await screen.findByRole("alert")).toHaveTextContent("Write a title or a note, add an image, or add what it refers to.");

    fireEvent.change(screen.getByTestId("timemachine-memory-title"), { target: { value: "  Summer in Lisbon " } });
    fireEvent.click(screen.getByRole("radio", { name: "A date" }));
    fireEvent.change(screen.getByTestId("timemachine-memory-date"), { target: { value: "15" } });
    fireEvent.click(screen.getByTestId("timemachine-memory-save"));
    expect(await screen.findByText(/a year, a month or a day/i)).toBeInTheDocument();
    expect(memories.create).not.toHaveBeenCalled();

    fireEvent.change(screen.getByTestId("timemachine-memory-date"), { target: { value: "2015-09" } });
    expect(screen.getByText("Reads “September 2015”.")).toBeInTheDocument();
    fireEvent.change(screen.getByLabelText(/Tags/), { target: { value: "Summer, road trip" } });
    fireEvent.click(screen.getByTestId("timemachine-memory-save"));
    await waitFor(() => expect(memories.create).toHaveBeenCalledWith({ title: "Summer in Lisbon", note: null, tags: ["summer", "road trip"], date: "2015-09", image_id: null, remind_on: null }));
  });

  it("starts a new memory with the references it was opened with", async () => {
    const initial: DraftReference[] = [{ input: { kind: "era", id: "e1" }, label: "Synthwave era", subtitle: "Listening era", status: null, keepable: true }];
    wrap(<MemoryFormDialog open onOpenChange={() => undefined} initialRefs={initial} />);
    expect(screen.getByText("Synthwave era")).toBeInTheDocument();
    fireEvent.click(screen.getByTestId("timemachine-memory-save"));
    await waitFor(() => expect(memories.create).toHaveBeenCalledWith(expect.objectContaining({ title: null, refs: [{ kind: "era", id: "e1" }] })));
  });

  it("sends only what changed when editing, so references hidden since aren't dropped", async () => {
    const memory = saved({
      title: "Summer",
      remind_on: "2020-01-01",
      date: { start: "2017-06-01", end: "2017-08-31", precision: "range", text: "2017-06..2017-08", label: "June 2017 to August 2017" },
      refs: [{ id: "r1", position: 0, kind: "album", target_id: null, key: null, status: "hidden", status_label: "An album you can't access", label: null, subtitle: null, from_snapshot: false, item: null, data: {} }],
      refs_count: 1,
    });
    wrap(<MemoryFormDialog open onOpenChange={() => undefined} memory={memory} />);
    expect(screen.getByRole("radio", { name: "From – to" })).toBeChecked();
    fireEvent.change(screen.getByTestId("timemachine-memory-title"), { target: { value: "Summer 2017" } });
    fireEvent.click(screen.getByTestId("timemachine-memory-save"));
    await waitFor(() => expect(memories.update).toHaveBeenCalledWith("m1", { title: "Summer 2017", note: null, tags: [], date_from: "2017-06", date_to: "2017-08" }));
  });
});
