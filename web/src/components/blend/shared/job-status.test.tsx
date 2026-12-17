import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render as rtlRender, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactElement } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { BlendJob } from "@/lib/blend/types";
import { JobStatus, jobWords } from "./job-status";
import { BlendWarnings, uniqueWarnings } from "./warnings";

const { blends, toast } = vi.hoisted(() => ({ blends: { cancelJob: vi.fn() }, toast: { error: vi.fn() } }));
vi.mock("sonner", () => ({ toast }));
vi.mock("@/lib/blend/api", async (original) => {
  const actual = await original<typeof import("@/lib/blend/api")>();
  return { ...actual, blendsApi: { ...actual.blendsApi, ...blends } };
});

const render = (ui: ReactElement) => {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const view = rtlRender(<QueryClientProvider client={client}>{ui}</QueryClientProvider>);
  return { ...view, rerender: (next: ReactElement) => view.rerender(<QueryClientProvider client={client}>{next}</QueryClientProvider>) };
};

function job(over: Partial<BlendJob> = {}): BlendJob {
  return {
    id: "j1",
    blend_id: "b1",
    kind: "generate",
    label: "Making a playlist",
    status: "running",
    trigger: "manual",
    origin: "user",
    yours: true,
    step: null,
    waiting_for: null,
    progress: {},
    result: {},
    error: null,
    cancel_requested: false,
    can_cancel: false,
    next_attempt_at: null,
    created_at: "2026-12-17T10:00:00Z",
    started_at: null,
    finished_at: null,
    ...over,
  };
}

beforeEach(() => {
  blends.cancelJob.mockReset();
  toast.error.mockClear();
});

describe("JobStatus", () => {
  it("says each state in words in one polite live region, never the percent", () => {
    const { rerender } = render(<JobStatus job={job({ status: "queued" })} />);
    const region = screen.getByRole("status");
    expect(region).toHaveAttribute("aria-live", "polite");
    expect(region).toHaveTextContent("Making a playlist…Waiting to start.");

    rerender(<JobStatus job={job({ step: "tastes", progress: { percent: 42 } })} />);
    expect(screen.getByRole("status")).toBe(region); // the same region: changes are announced, not a new one
    expect(region).toHaveTextContent("Making a playlist…Reading what everyone shares");
    expect(region).not.toHaveTextContent("42");
    expect(screen.getByTestId("blend-job-progress")).toHaveAttribute("aria-hidden", "true");

    rerender(<JobStatus job={job({ status: "waiting", waiting_for: "slot" })} />);
    expect(region).toHaveTextContent("Waiting for other Blend work on this server to finish.");

    rerender(<JobStatus job={job({ status: "running", step: "something_new" })} />);
    expect(region).toHaveTextContent(/^Making a playlist…$/);

    rerender(<JobStatus job={job({ status: "completed" })} />);
    expect(region).toHaveTextContent(/^$/); // finished ones only with showFinished
    rerender(<JobStatus job={job({ status: "superseded" })} showFinished />);
    expect(region).toHaveTextContent("Making a playlist: a newer request took its place");
    rerender(<JobStatus job={null} />);
    expect(screen.getByRole("status")).toBe(region);
    expect(region).toHaveTextContent(/^$/);
  });

  it("shows a failure with the server's message and hint, and a way to try again", async () => {
    const onRetry = vi.fn();
    render(<JobStatus job={job({ status: "failed", error: "No track fits this Blend's rules." })} hint="Loosen the rules, or add music to the library." onRetry={onRetry} />);
    const region = screen.getByRole("status");
    expect(region).toHaveTextContent("Making a playlist: it didn’t work");
    expect(region).toHaveTextContent("No track fits this Blend's rules.");
    expect(region).toHaveTextContent("Loosen the rules, or add music to the library.");
    await userEvent.setup().click(screen.getByRole("button", { name: "Try again" }));
    expect(onRetry).toHaveBeenCalled();
    expect(screen.queryByRole("button", { name: /stop/i })).toBeNull();
  });

  it("stops a job only where the server allows it", async () => {
    blends.cancelJob.mockResolvedValue(job({ cancel_requested: true }));
    const onCancelled = vi.fn();
    const { rerender } = render(<JobStatus job={job()} />);
    expect(screen.queryByRole("button", { name: /stop/i })).toBeNull();
    rerender(<JobStatus job={job({ can_cancel: true })} onCancelled={onCancelled} label="Looking for new music" />);
    await userEvent.setup().click(screen.getByRole("button", { name: "Stop: Looking for new music" }));
    await waitFor(() => expect(blends.cancelJob).toHaveBeenCalledWith("b1", "j1"));
    await waitFor(() => expect(onCancelled).toHaveBeenCalled());
    rerender(<JobStatus job={job({ can_cancel: true, cancel_requested: true })} />);
    expect(screen.getByRole("status")).toHaveTextContent("Stopping…");
    expect(screen.queryByRole("button", { name: /stop/i })).toBeNull();
  });

  it("words a waiting job with its next try", () => {
    expect(jobWords(job({ status: "waiting", waiting_for: "profiles", next_attempt_at: "2026-12-17T10:05:00Z" })).detail).toMatch(/^Waiting for taste profiles to be built\. Next try: .+\.$/);
    expect(jobWords(job({ status: "waiting", waiting_for: "unheard_of" })).detail).toBe("Waiting.");
  });
});

describe("BlendWarnings", () => {
  it("shows the API's warnings once each, leaving out what the page says elsewhere", () => {
    const a = { code: "stale_profile", message: "Some participants' latest listening isn't counted yet." };
    const b = { code: "restricted_hidden", message: "Some tracks aren't available to you." };
    const c = { code: "provider_unavailable:Deezer", message: "Deezer didn't answer." };
    render(<BlendWarnings warnings={[a, b, null, a, c, { ...a }]} omit={["restricted_hidden"]} label="About this playlist" />);
    const notes = within(screen.getByRole("list", { name: "About this playlist" })).getAllByRole("listitem");
    expect(notes.map((n) => n.textContent?.trim())).toEqual([a.message, c.message]);
    expect(uniqueWarnings([])).toEqual([]);
  });

  it("renders nothing without warnings", () => {
    const { container } = render(<BlendWarnings warnings={[]} />);
    expect(container).toBeEmptyDOMElement();
  });
});
