import { describe, expect, it } from "vitest";
import type { VideoHardware } from "@/lib/api/types";
import {
  captionSourceLabel,
  captionTitle,
  embedStartUrl,
  hardwareNotices,
  hardwareOptionLabel,
  HARDWARE_OPTIONS,
  isCaptionFile,
  isCaptionLanguage,
  lastProblemText,
  parseCaptionPreference,
  pickCaption,
  serializeCaptionPreference,
  VIDEO_SOURCE_LABELS,
  videoLinkSource,
  youtubeEmbedUrl,
} from "./videos";

describe("starting embedded players at a position", () => {
  it("adds #t=<s>s to Vimeo with autoplay and no tracking", () => {
    const url = embedStartUrl({ type: "vimeo", embed_url: "https://player.vimeo.com/video/123456?dnt=1" }, 61.8);
    expect(url).toBe("https://player.vimeo.com/video/123456?dnt=1&autoplay=1#t=61s");
    expect(embedStartUrl({ type: "vimeo", embed_url: "https://player.vimeo.com/video/123456" }, 0)).toBe("https://player.vimeo.com/video/123456?dnt=1&autoplay=1");
  });

  it("adds start=<s> to Dailymotion with autoplay", () => {
    expect(embedStartUrl({ type: "dailymotion", embed_url: "https://www.dailymotion.com/embed/video/x8abc12" }, 12.4)).toBe(
      "https://www.dailymotion.com/embed/video/x8abc12?autoplay=1&start=12",
    );
    expect(embedStartUrl({ type: "dailymotion", embed_url: "https://www.dailymotion.com/embed/video/x8abc12" }, 0.5)).toBe(
      "https://www.dailymotion.com/embed/video/x8abc12?autoplay=1",
    );
  });

  it("refuses other hosts, plain http and unknown types", () => {
    expect(embedStartUrl({ type: "vimeo", embed_url: "https://evil.example/video/1" }, 5)).toBeNull();
    expect(embedStartUrl({ type: "vimeo", embed_url: "http://player.vimeo.com/video/1" }, 5)).toBeNull();
    expect(embedStartUrl({ type: "dailymotion", embed_url: "https://www.dailymotion.com/video/x8abc12" }, 5)).toBeNull();
    expect(embedStartUrl({ type: "file", embed_url: "https://player.vimeo.com/video/1" }, 5)).toBeNull();
    expect(embedStartUrl({ type: "vimeo", embed_url: "nonsense" }, 5)).toBeNull();
  });

  it("keeps YouTube's start parameter", () => {
    const url = new URL(youtubeEmbedUrl("https://www.youtube-nocookie.com/embed/abcdefghijk", 42.9, "https://music.example")!);
    expect(url.hostname).toBe("www.youtube-nocookie.com");
    expect(url.searchParams.get("start")).toBe("42");
    expect(url.searchParams.get("autoplay")).toBe("1");
    expect(new URL(youtubeEmbedUrl("https://www.youtube-nocookie.com/embed/abcdefghijk", 0.4, "https://music.example")!).searchParams.has("start")).toBe(false);
  });
});

describe("video links", () => {
  it("accepts YouTube, Vimeo and Dailymotion addresses like the server", () => {
    expect(videoLinkSource("https://www.youtube.com/watch?v=abcdefghijk")).toBe("youtube");
    expect(videoLinkSource("https://youtu.be/abcdefghijk")).toBe("youtube");
    expect(videoLinkSource("https://vimeo.com/76979871")).toBe("vimeo");
    expect(videoLinkSource("https://player.vimeo.com/video/76979871")).toBe("vimeo");
    expect(videoLinkSource("https://vimeo.com/channels/staffpicks/76979871")).toBe("vimeo");
    expect(videoLinkSource("https://www.dailymotion.com/video/x8abc12")).toBe("dailymotion");
    expect(videoLinkSource("https://dai.ly/x8abc12")).toBe("dailymotion");
    expect(videoLinkSource("  https://dai.ly/x8abc12  ")).toBe("dailymotion");
  });

  it("refuses everything else", () => {
    expect(videoLinkSource("https://vimeo.com/about")).toBeNull();
    expect(videoLinkSource("https://example.com/video")).toBeNull();
    expect(videoLinkSource("https://www.dailymotion.com/user/someone")).toBeNull();
    expect(videoLinkSource("ftp://vimeo.com/76979871")).toBeNull();
    expect(videoLinkSource("")).toBeNull();
  });

  it("labels every source", () => {
    expect(VIDEO_SOURCE_LABELS.vimeo).toBe("Vimeo");
    expect(VIDEO_SOURCE_LABELS.dailymotion).toBe("Dailymotion");
    expect(VIDEO_SOURCE_LABELS.upload).toBe("Uploaded");
  });
});

describe("captions", () => {
  const captions = [
    { id: "a", language: "en", label: "English", source: "sidecar", url: "/a.vtt" },
    { id: "b", language: "pt-BR", label: "Portuguese", source: "upload", url: "/b.vtt" },
    { id: "c", language: null, label: "Commentary", source: "embedded", url: "/c.vtt" },
  ];

  it("says where captions come from", () => {
    expect(captionSourceLabel("sidecar")).toBe("From a file next to the video");
    expect(captionSourceLabel("embedded")).toBe("Inside the video file");
    expect(captionSourceLabel("upload")).toBe("Uploaded");
    expect(captionSourceLabel("other")).toBe("other");
    expect(captionTitle(captions[1])).toBe("Portuguese (pt-BR)");
    expect(captionTitle(captions[2])).toBe("Commentary");
    expect(captionTitle({ label: "English (en)", language: "en" })).toBe("English (en)");
    expect(captionTitle(captions[0])).toBe("English (en)");
    expect(captionTitle({ label: "en", language: "en" })).toBe("en");
  });

  it("remembers the choice by language or label and finds it again", () => {
    expect(serializeCaptionPreference(null)).toBe("off");
    expect(serializeCaptionPreference(captions[0])).toBe("lang:en");
    expect(serializeCaptionPreference(captions[2])).toBe("label:Commentary");
    expect(parseCaptionPreference(null)).toEqual({ kind: "off" });
    expect(parseCaptionPreference("off")).toEqual({ kind: "off" });
    expect(parseCaptionPreference("lang:en")).toEqual({ kind: "language", value: "en" });
    expect(parseCaptionPreference("label:Commentary")).toEqual({ kind: "label", value: "Commentary" });
    expect(pickCaption(captions, { kind: "off" })).toBeNull();
    expect(pickCaption(captions, { kind: "language", value: "EN" })?.id).toBe("a");
    expect(pickCaption(captions, { kind: "language", value: "pt" })?.id).toBe("b");
    expect(pickCaption(captions, { kind: "language", value: "pt-PT" })?.id).toBe("b");
    expect(pickCaption(captions, { kind: "language", value: "de" })).toBeNull();
    expect(pickCaption(captions, { kind: "label", value: "Commentary" })?.id).toBe("c");
  });

  it("checks uploads like the server", () => {
    expect(isCaptionLanguage("en")).toBe(true);
    expect(isCaptionLanguage("pt-BR")).toBe(true);
    expect(isCaptionLanguage("english")).toBe(false);
    expect(isCaptionLanguage("en_US")).toBe(false);
    expect(isCaptionFile("song.en.vtt")).toBe(true);
    expect(isCaptionFile("SONG.SRT")).toBe(true);
    expect(isCaptionFile("song.ass")).toBe(false);
  });
});

describe("hardware transcoding", () => {
  const hw = (over: Partial<VideoHardware> = {}): VideoHardware => ({
    ffmpeg: true,
    encoders: { nvenc: true, qsv: false, vaapi: true, videotoolbox: false },
    selected: "none",
    vaapi_device: "/dev/dri/renderD128",
    vaapi_device_present: true,
    last_problem: null,
    ...over,
  });

  it("marks encoders this FFmpeg lacks", () => {
    const label = (value: string) => hardwareOptionLabel(HARDWARE_OPTIONS.find((o) => o.value === value)!, hw());
    expect(label("none")).toBe("None (software, libx264)");
    expect(label("nvenc")).toBe("NVIDIA NVENC");
    expect(label("qsv")).toBe("Intel Quick Sync (not in this FFmpeg)");
    expect(label("videotoolbox")).toBe("Apple VideoToolbox (not in this FFmpeg)");
    expect(hardwareOptionLabel(HARDWARE_OPTIONS[1], hw({ ffmpeg: false }))).toBe("NVIDIA NVENC (no FFmpeg)");
    expect(hardwareOptionLabel(HARDWARE_OPTIONS[1], undefined)).toBe("NVIDIA NVENC");
  });

  it("warns about a missing encoder, a missing VA-API device and FFmpeg itself", () => {
    expect(hardwareNotices("none", hw())).toEqual([]);
    expect(hardwareNotices("nvenc", hw())).toEqual([]);
    expect(hardwareNotices("qsv", hw()).map((n) => n.text)).toEqual(["This FFmpeg build has no Intel Quick Sync encoder, so conversions use software instead."]);
    expect(hardwareNotices("vaapi", hw({ vaapi_device_present: false }))[0].text).toMatch(/\/dev\/dri\/renderD128 isn’t there/);
    expect(hardwareNotices("none", hw({ ffmpeg: false }))[0].text).toMatch(/FFmpeg isn’t installed/);
    expect(hardwareNotices("nvenc", undefined)).toEqual([]);
  });

  it("reports the last fallback to software", () => {
    const problem = { at: "2026-11-28T14:03:00Z", message: "nvenc: no capable devices found" };
    expect(lastProblemText(problem, () => "28 Nov 2026, 14:03")).toBe("Fell back to software at 28 Nov 2026, 14:03: nvenc: no capable devices found");
    expect(lastProblemText({ at: null, message: "boom" })).toBe("Fell back to software: boom");
    expect(lastProblemText(null)).toBeNull();
    const notices = hardwareNotices("nvenc", hw({ last_problem: problem }));
    expect(notices.at(-1)).toMatchObject({ tone: "error" });
    expect(notices.at(-1)!.text).toMatch(/^Fell back to software at .*: nvenc: no capable devices found$/);
  });
});
