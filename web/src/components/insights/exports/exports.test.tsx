import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { insightsStatus, insightsVocabulary } from "@/lib/insights/fixtures";
import { exportFile } from "@/lib/insights/w4/fixtures";
import { expectAccessible, refusal, renderWithQueries } from "@/lib/insights/w4/testing";
import type { ExportFile } from "@/lib/insights/w4/types";
import { ExportsPage } from "./exports-page";

const { api, exportsApi, toast } = vi.hoisted(() => ({
  api: { status: vi.fn(), vocabulary: vi.fn() },
  exportsApi: { list: vi.fn(), create: vi.fn(), get: vi.fn(), remove: vi.fn(), formats: vi.fn(), check: vi.fn() },
  toast: { success: vi.fn(), error: vi.fn() },
}));
vi.mock("sonner", () => ({ toast }));
vi.mock("next/navigation", () => ({ useRouter: () => ({ push: vi.fn(), replace: vi.fn() }), usePathname: () => "/insights/exports", useSearchParams: () => new URLSearchParams() }));
vi.mock("@/lib/insights/api", async (original) => {
  const actual = await original<typeof import("@/lib/insights/api")>();
  return { ...actual, insightsApi: { ...actual.insightsApi, ...api } };
});
vi.mock("@/lib/insights/w4/api", async (original) => {
  const actual = await original<typeof import("@/lib/insights/w4/api")>();
  return { ...actual, exportsApi: { ...actual.exportsApi, ...exportsApi } };
});

let files: ExportFile[];
beforeEach(() => {
  vi.clearAllMocks();
  files = [
    exportFile({ title: "Weekly listening, Last week", kind: "report", format: "pdf", run_id: "run1", notes: ["One chart became a table."] }),
    exportFile({ id: "f2", title: "Top artists", status: "running", percent: 30, size_bytes: null, finished_at: null, expires_at: null }),
    exportFile({ id: "f3", title: "History", kind: "history", status: "failed", size_bytes: null, error: { code: "too_large", message: "It would be larger than this server allows." } }),
    exportFile({ id: "f4", title: "Old", status: "expired", size_bytes: null }),
  ];
  api.status.mockResolvedValue(insightsStatus());
  api.vocabulary.mockResolvedValue(insightsVocabulary());
  exportsApi.list.mockImplementation(async () => ({ items: files, next_cursor: null, kept_days: 7, limit: 3 }));
  exportsApi.remove.mockImplementation(async (id: string) => void (files = files.filter((f) => f.id !== id)));
  exportsApi.formats.mockResolvedValue({ items: [] });
  exportsApi.check.mockResolvedValue(undefined);
});

describe("Saved files", () => {
  it("says what each is, until when, and what went wrong", async () => {
    renderWithQueries(<ExportsPage />);
    const [report, running, failed, old] = await screen.findAllByTestId("export-row");
    expect(screen.getByTestId("exports-page")).toHaveTextContent("Each one is kept for 7 days, and only you can open it.");
    expect(report).toHaveTextContent(/Report, PDF\. Made .*, kept until .*\. Open the report/);
    expect(report).toHaveTextContent("One chart became a table.");
    expect(within(report).getByRole("link", { name: "Open the report" })).toHaveAttribute("href", "/insights/reports?run=run1");
    expect(within(report).getByRole("link", { name: "Save it: “Weekly listening, Last week” (PDF)" })).toHaveAttribute("href", "/api/v1/insights/exports/f1/file");
    expect(within(running).getByRole("progressbar")).toBeInTheDocument();
    expect(failed).toHaveTextContent("larger than this server allows");
    expect(old).toHaveTextContent("Not kept any more");
    expect(within(old).queryByTestId("export-download")).toBeNull();
    await expectAccessible(screen.getByTestId("exports-page"));
  });
  it("says why one can't be saved any more, instead of a download that only fails", async () => {
    exportsApi.check.mockRejectedValue(refusal(409, "conflict", { reason: "changed" }, "What your account may see has changed. Make the file again."));
    renderWithQueries(<ExportsPage />);
    await userEvent.click(await screen.findByTestId("export-download"));
    await waitFor(() => expect(toast.error).toHaveBeenCalledWith("What your account may see has changed. Make the file again."));
  });
  it("deletes one after asking, and what is over at once", async () => {
    renderWithQueries(<ExportsPage />);
    await userEvent.click(await screen.findByRole("button", { name: "Delete “Old” (CSV)" }));
    await waitFor(() => expect(screen.getAllByTestId("export-row")).toHaveLength(3));
    expect(screen.getByRole("heading", { name: "Saved files" })).toHaveFocus();
    await userEvent.click(screen.getByRole("button", { name: "Stop making “Top artists”" }));
    expect(exportsApi.remove).toHaveBeenCalledTimes(1);
    await userEvent.click(within(await screen.findByRole("alertdialog")).getByRole("button", { name: "Stop" }));
    await waitFor(() => expect(exportsApi.remove).toHaveBeenLastCalledWith("f2"));
  });
  it("saves the history of a period", async () => {
    files = [];
    exportsApi.create.mockResolvedValue(exportFile({ kind: "history" }));
    renderWithQueries(<ExportsPage />);
    expect(await screen.findByText("No files")).toBeInTheDocument();
    await userEvent.click(await screen.findByTestId("exports-history"));
    await userEvent.click(screen.getByRole("combobox", { name: "Period" }));
    await userEvent.click(await screen.findByRole("option", { name: "Last month" }));
    await userEvent.click(screen.getByRole("radio", { name: "JSON Lines" }));
    await userEvent.click(screen.getByTestId("export-make"));
    await waitFor(() => expect(exportsApi.create).toHaveBeenCalledWith({ kind: "history", period: { preset: "last_month" }, format: "jsonl", title: "Listening history, Last month", names: false }));
  });
});
