import { act, render } from "@testing-library/react";
import { beforeEach, describe, expect, it } from "vitest";
import type { PlaybackContext, PlaySource } from "@/lib/player/types";
import { PlaySourceScope, usePlaySource } from "./play-source-scope";

let ask: (context?: PlaybackContext | null) => PlaySource | null;
function Menu() {
  const source = usePlaySource();
  return <button type="button" onClick={() => undefined} ref={() => void (ask = source)} />;
}

describe("PlaySourceScope", () => {
  beforeEach(() => window.history.replaceState(null, "", "/library/tracks"));

  it("tells menus and toolbars what the list around them is played from", () => {
    render(
      <PlaySourceScope source={{ kind: "shared_playlist", ref: "p1" }}>
        <Menu />
      </PlaySourceScope>,
    );
    expect(ask()).toEqual({ kind: "shared_playlist", ref: "p1" });
    expect(ask({ type: "playlist", id: "p1" })).toEqual({ kind: "shared_playlist", ref: "p1" });
    expect(ask({ type: "mix", id: "daily-1" })).toEqual({ kind: "mix", ref: "daily-1" }); // a list that says it itself
  });

  it("keeps what is around it where a list says nothing, and the page without either", () => {
    render(
      <PlaySourceScope source={{ kind: "module" }}>
        <PlaySourceScope context={{ type: "album", id: "a1" }}>
          <Menu />
        </PlaySourceScope>
      </PlaySourceScope>,
    );
    expect(ask()).toEqual({ kind: "module" });
    render(
      <PlaySourceScope context={{ type: "album", id: "a1" }}>
        <Menu />
      </PlaySourceScope>,
    );
    expect(ask()).toEqual({ kind: "library" });
    act(() => window.history.replaceState(null, "", "/discover"));
    expect(ask()).toEqual({ kind: "discover" }); // asked when it starts, not when it was drawn
  });
});
