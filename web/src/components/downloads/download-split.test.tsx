import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import type { CompilationImport } from "@/lib/api/types";
import { PlacementReport, ReviewNotice } from "@/components/compilations/split-notices";
import { DownloadSplitLine } from "./download-split";

describe("split downloads in the list and the editor (Phase 35)", () => {
  it("links a split waiting for review to its import", () => {
    render(<DownloadSplitLine split={{ state: "review", replace_in_playlist: true, same_artist: false, import_id: "imp-1", message: "Check it." }} state="completed" />);
    expect(screen.getByTestId("download-split-state")).toHaveTextContent("Review the tracks to split.");
    expect(screen.getByRole("link", { name: "Review the tracks" })).toHaveAttribute("href", "/compilations/imp-1");
  });

  it("says why a download stays one track, without a link when there is no import", () => {
    render(<DownloadSplitLine split={{ state: "skipped", replace_in_playlist: false, same_artist: false, import_id: null, message: "Compilation imports are turned off in the server settings, so it stays one track." }} state="completed" />);
    expect(screen.getByTestId("download-split-state")).toHaveTextContent("turned off");
    expect(screen.queryByRole("link")).toBeNull();
  });

  it("asks for a review in the editor and reports where the tracks went", () => {
    const imp = {
      status: "draft",
      options: { review: "Its chapters come from timestamps in the description, which may be start times or track lengths." },
      report: { playlists: [{ playlist_id: "p1", name: "Road trip", replaced: true, added: 3, reason: null }, { playlist_id: "p2", name: "Shared", replaced: false, added: 0, reason: "You can only remove tracks you added to this playlist." }] },
    } as unknown as CompilationImport;
    render(
      <>
        <ReviewNotice imp={imp} />
        <PlacementReport imp={imp} />
      </>,
    );
    expect(screen.getByTestId("split-review")).toHaveTextContent("nothing was cut yet. Its chapters come from timestamps in the description");
    expect(screen.getByRole("link", { name: "Road trip" })).toHaveAttribute("href", "/playlists/p1");
    expect(screen.getByTestId("report-placements")).toHaveTextContent("“Shared” keeps the recording. You can only remove tracks you added to this playlist.");
  });
});
