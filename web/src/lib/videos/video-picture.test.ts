import { afterEach, describe, expect, it } from "vitest";
import { embedShown, onVideoPicture, releaseVideoPicture, setVideoPicture, stageVideo, videoPicture, type VideoPicture } from "./video-picture";

afterEach(() => setVideoPicture(null));

describe("the video on the page", () => {
  it("is told to whoever listens, once per change", () => {
    const seen: VideoPicture[] = [];
    const stop = onVideoPicture((p) => seen.push(p));
    const element = document.createElement("video");
    setVideoPicture({ kind: "file", element });
    setVideoPicture({ kind: "file", element });
    expect(videoPicture()).toEqual({ kind: "file", element });
    const box = document.createElement("div");
    setVideoPicture({ kind: "embed", service: "YouTube", element: box });
    stop();
    setVideoPicture(null);
    expect(seen.map((p) => p?.kind ?? null)).toEqual(["file", "embed"]);
  });

  it("gives the picture a file video's element, never an embed", () => {
    const element = document.createElement("video");
    expect(stageVideo({ kind: "file", element })).toBe(element);
    expect(stageVideo({ kind: "embed", service: "Vimeo", element: document.createElement("div") })).toBeNull();
    expect(embedShown({ kind: "embed", service: "Dailymotion", element: document.createElement("div") })).toBe(true);
    expect(embedShown(null)).toBe(false);
  });

  it("isn't taken away by a video that goes after the next one came", () => {
    const old = document.createElement("video");
    const next = document.createElement("video");
    setVideoPicture({ kind: "file", element: old });
    setVideoPicture({ kind: "file", element: next });
    releaseVideoPicture(old);
    expect(videoPicture()?.element).toBe(next);
    releaseVideoPicture(next);
    expect(videoPicture()).toBeNull();
  });
});
