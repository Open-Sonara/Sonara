import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { addMarker, addTrack, emptyTimeline, setKey } from "@/lib/viz-app/timelines/edit";
import { TimeField } from "./entry-form";
import { type LaneInfo, TimelineStrip, type StripProps } from "./strip";

function doc() {
  let d = emptyTimeline("Night", { duration: 120 });
  d = addMarker(d, { time: 10, kind: "chorus", label: "" })!.doc;
  const t = addTrack(d, "preset")!;
  d = setKey(t.doc, t.id, { time: 20, value: "builtin:halo", ease: "hold" })!.doc;
  return d;
}

function setup(overrides: Partial<StripProps> = {}) {
  const d = doc();
  const lanes: LaneInfo[] = d.tracks.map((track) => ({ track, name: "Preset", valueText: (v) => String(v), norm: null, sample: null, header: <span>Preset</span> }));
  const props: StripProps = {
    doc: d,
    length: 120,
    pxPerSec: 10,
    loudness: null,
    proposals: [{ id: "p1", time: 30, end: 40, kind: "verse", label: "Verse", basis: "estimated" }],
    beats: [],
    snap: false,
    selection: null,
    loop: null,
    position: () => 0,
    lanes,
    readOnly: false,
    markerLabel: () => "Chorus",
    onSelect: vi.fn(),
    onSeek: vi.fn(),
    onMove: vi.fn(),
    onMoveEnd: vi.fn(),
    onNudge: vi.fn(),
    onDelete: vi.fn(),
    onRegion: vi.fn(),
    onAddKey: vi.fn(),
    ...overrides,
  };
  render(<TimelineStrip {...props} />);
  return props;
}

describe("TimelineStrip", () => {
  it("names every marker, key and proposal for screen readers", () => {
    setup();
    expect(screen.getByRole("button", { name: "Chorus at 0:10" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Preset at 0:20: builtin:halo" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Estimated: Verse, 0:30 to 0:40" })).toBeInTheDocument();
  });

  it("moves with the arrow keys, removes with Delete and selects with Enter", () => {
    const props = setup();
    const marker = screen.getByRole("button", { name: "Chorus at 0:10" });
    fireEvent.keyDown(marker, { key: "ArrowRight" });
    expect(props.onNudge).toHaveBeenCalledWith({ kind: "marker", id: "chorus" }, 1, false);
    fireEvent.keyDown(marker, { key: "ArrowLeft", shiftKey: true });
    expect(props.onNudge).toHaveBeenLastCalledWith({ kind: "marker", id: "chorus" }, -1, true);
    fireEvent.keyDown(marker, { key: "Delete" });
    expect(props.onDelete).toHaveBeenCalledWith({ kind: "marker", id: "chorus" });
    // A click from the keyboard (detail 0) selects.
    fireEvent.click(marker, { detail: 0 });
    expect(props.onSelect).toHaveBeenCalledWith({ kind: "marker", id: "chorus" });
  });

  it("doesn't move or remove anything when it can only be looked at", () => {
    const props = setup({ readOnly: true });
    const key = screen.getByRole("button", { name: "Preset at 0:20: builtin:halo" });
    fireEvent.keyDown(key, { key: "ArrowRight" });
    fireEvent.keyDown(key, { key: "Delete" });
    expect(props.onNudge).not.toHaveBeenCalled();
    expect(props.onDelete).not.toHaveBeenCalled();
    // A click still chooses it, to be looked at exactly.
    fireEvent.pointerDown(screen.getByRole("button", { name: "Chorus at 0:10" }), { button: 0, pointerId: 1 });
    expect(props.onSelect).toHaveBeenCalledWith({ kind: "marker", id: props.doc.markers[0].id });
    expect(props.onMove).not.toHaveBeenCalled();
  });
});

describe("TimeField", () => {
  it("takes a time typed exactly and refuses what isn't one", () => {
    const commit = vi.fn();
    render(<TimeField label="Starts at" value={10} max={120} onCommit={commit} />);
    const input = screen.getByLabelText("Starts at");
    fireEvent.change(input, { target: { value: "1:05.2" } });
    fireEvent.keyDown(input, { key: "Enter" });
    expect(commit).toHaveBeenCalledWith(65.2);
    fireEvent.change(input, { target: { value: "soon" } });
    fireEvent.blur(input);
    expect(screen.getByRole("alert")).toHaveTextContent("Write a time like 1:05.2 or 65.2.");
    fireEvent.change(input, { target: { value: "3:00" } });
    fireEvent.keyDown(input, { key: "Enter" });
    expect(screen.getByRole("alert")).toHaveTextContent("Between 0:00 and 2:00.");
    expect(commit).toHaveBeenCalledTimes(1);
  });
});
