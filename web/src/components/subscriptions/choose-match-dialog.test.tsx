import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "@/lib/api/errors";
import type { Permission, SubscriptionEntry } from "@/lib/api/types";
import { DEFAULT_THRESHOLDS } from "@/lib/imports/match-explain";
import { ChooseMatchDialog } from "./choose-match-dialog";

const acquireEntry = vi.fn();
let permissions: Permission[] = ["acquisition.request", "acquisition.manage"];

vi.mock("@/lib/api/endpoints", () => ({
  subscriptionsApi: { acquireEntry: (...args: unknown[]) => acquireEntry(...args) },
}));
vi.mock("@/lib/auth/auth-provider", () => ({
  useCurrentUser: () => ({ permissions }),
}));

const entry: SubscriptionEntry = {
  id: "e1",
  item_id: "spotify:track:1",
  source_url: "https://open.spotify.com/track/1",
  position: 0,
  title: "Afterglow",
  artists: ["Nova Lines"],
  album: "Low Tide",
  duration_ms: 220_000,
  status: "unmatched",
  track_id: null,
  score: null,
  download_job_id: null,
  message: "No confident YouTube match (best score 72); pick one manually.",
  found_candidates: [
    { url: "https://www.youtube.com/watch?v=b", title: "Afterglow (Live)", artist: null, channel: "Fan uploads", duration_s: 260, score: 41, factors: { title: 0.8, version_mismatch: ["live"] } },
    { url: "https://www.youtube.com/watch?v=a", title: "Nova Lines - Afterglow", artist: "Nova Lines", channel: "Nova Lines - Topic", duration_s: 221, score: 72, factors: { title: 1, artist: 1, duration_delta_s: 1 } },
  ],
  first_seen_at: "2026-11-01T00:00:00Z",
  removed_at: null,
};

function renderDialog() {
  const onOpenChange = vi.fn();
  render(
    <QueryClientProvider client={new QueryClient()}>
      <ChooseMatchDialog subscriptionId="s1" entry={entry} sourceLabel="Spotify" thresholds={DEFAULT_THRESHOLDS} open onOpenChange={onOpenChange} />
    </QueryClientProvider>,
  );
  return { onOpenChange };
}

beforeEach(() => {
  acquireEntry.mockReset();
  permissions = ["acquisition.request", "acquisition.manage"];
});

describe("ChooseMatchDialog", () => {
  it("lists candidates best first with score, verdict and a plain explanation", () => {
    renderDialog();
    expect(screen.getByText(entry.message!)).toBeInTheDocument();
    const rows = screen.getAllByTestId("match-candidate");
    expect(rows).toHaveLength(2);
    expect(within(rows[0]).getByText("Nova Lines - Afterglow")).toBeInTheDocument();
    expect(within(rows[0]).getByText("Nova Lines - Topic · 3:41 (Spotify 3:40)")).toBeInTheDocument();
    expect(within(rows[0]).getByText(/Title exact match · Artist exact match · Duration 1 s longer/)).toBeInTheDocument();
    expect(within(rows[0]).getByTestId("score-badge")).toHaveTextContent("72");
    expect(within(rows[1]).getByText("Weak match")).toBeInTheDocument();
    expect(within(rows[1]).getByText(/Different version/)).toBeInTheDocument();
  });

  it("downloads the chosen candidate", async () => {
    acquireEntry.mockResolvedValue({ ...entry, status: "acquiring" });
    const { onOpenChange } = renderDialog();
    await userEvent.click(screen.getByRole("button", { name: "Download “Nova Lines - Afterglow” for Afterglow" }));
    expect(acquireEntry).toHaveBeenCalledWith("s1", "e1", "https://www.youtube.com/watch?v=a");
    await vi.waitFor(() => expect(onOpenChange).toHaveBeenCalledWith(false));
  });

  it("points managers to the acquisition settings when the source isn't authorized", async () => {
    acquireEntry.mockRejectedValue(
      new ApiError({ status: 403, code: "forbidden", message: "This video's channel is not an authorized source.", details: { reason: "not_authorized" } }),
    );
    renderDialog();
    await userEvent.click(screen.getByRole("button", { name: "Download “Nova Lines - Afterglow” for Afterglow" }));
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("not an authorized source");
    expect(within(alert).getByRole("link", { name: /Settings → Acquisition/ })).toHaveAttribute("href", "/settings/acquisition");
  });

  it("asks an administrator instead when the user can't manage sources", async () => {
    permissions = ["acquisition.request"];
    acquireEntry.mockRejectedValue(new ApiError({ status: 403, code: "forbidden", message: "Not authorized.", details: { reason: "not_authorized" } }));
    renderDialog();
    await userEvent.click(screen.getByRole("button", { name: "Download “Nova Lines - Afterglow” for Afterglow" }));
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent(/Ask an administrator/);
    expect(within(alert).queryByRole("link")).toBeNull();
  });
});
