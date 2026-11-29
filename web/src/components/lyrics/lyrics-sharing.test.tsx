import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { tracksApi } from "@/lib/api/endpoints";
import type { Lyrics, LyricsContribution } from "@/lib/api/types";
import { LyricsSharing, contributionStatus } from "./lyrics-sharing";

const base = { track_id: "t1", status: "found", word_synced: true, share: "available", share_reason: null, can_report: false } as Lyrics;

function renderSharing(lyrics: Lyrics) {
  return render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <LyricsSharing trackId="t1" lyrics={lyrics} />
    </QueryClientProvider>,
  );
}

const contribution = (patch: Partial<LyricsContribution>): LyricsContribution =>
  ({ id: "c1", kind: "publish", status: "sent", title: "Song", artist: "Someone", word_synced: true, message: null, created_at: "", finished_at: null, ...patch }) as LyricsContribution;

describe("LyricsSharing", () => {
  it("confirms before sharing, then shows the newest status", async () => {
    vi.spyOn(tracksApi, "lyricsContributions").mockResolvedValueOnce({ items: [] }).mockResolvedValue({ items: [contribution({ status: "queued" })] });
    const share = vi.spyOn(tracksApi, "shareLyrics").mockResolvedValue(contribution({ status: "queued" }));
    renderSharing(base);
    const user = userEvent.setup();
    await user.click(screen.getByRole("button", { name: "Share to LRCLIB" }));
    expect(screen.getByRole("alertdialog")).toHaveTextContent("can’t be taken back");
    expect(share).not.toHaveBeenCalled();
    await user.click(screen.getByRole("button", { name: "Share" }));
    expect(share).toHaveBeenCalledWith("t1");
    await waitFor(() => expect(screen.getByTestId("lyrics-sharing-status")).toHaveTextContent("Sharing with LRCLIB…"));
  });

  it("reports LRCLIB lyrics with a reason, and stays hidden when sharing is off or not allowed", async () => {
    vi.spyOn(tracksApi, "lyricsContributions").mockResolvedValue({ items: [] });
    const report = vi.spyOn(tracksApi, "reportLyrics").mockResolvedValue(contribution({ kind: "report", status: "queued" }));
    const { unmount } = renderSharing({ ...base, share: "unavailable", share_reason: "These lyrics came from LRCLIB.", can_report: true });
    expect(screen.queryByRole("button", { name: "Share to LRCLIB" })).toBeNull();
    const user = userEvent.setup();
    await user.click(screen.getByRole("button", { name: "Report to LRCLIB" }));
    await user.type(screen.getByRole("textbox"), "Wrong song");
    await user.click(screen.getByRole("button", { name: "Report" }));
    expect(report).toHaveBeenCalledWith("t1", "Wrong song");
    unmount();
    for (const share of ["disabled", "not_allowed"] as const) {
      const { container, unmount: done } = renderSharing({ ...base, share });
      expect(container).toBeEmptyDOMElement();
      done();
    }
  });

  it("describes each state", () => {
    expect(contributionStatus(contribution({ status: "sent" }))).toBe("Word-synced lyrics shared with LRCLIB.");
    expect(contributionStatus(contribution({ status: "failed", message: "LRCLIB is busy (HTTP 503)" }))).toBe("Sharing failed: LRCLIB is busy (HTTP 503)");
    expect(contributionStatus(contribution({ kind: "report", status: "working" }))).toBe("Sending the report to LRCLIB…");
  });
});
