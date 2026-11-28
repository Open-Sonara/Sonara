import { describe, expect, it } from "vitest";
import { ApiError } from "@/lib/api/errors";
import {
  LISTEN_SECONDS,
  joinNames,
  levelFromSamples,
  listenErrorMessage,
  listenExplanation,
  microphoneProblem,
  pickRecordingType,
  recordingExtension,
  recordingFilename,
  recordingSupport,
  safeHttpsUrl,
} from "./listen";

const supports = (...types: string[]) => (type: string) => types.includes(type);

describe("recording format", () => {
  it("prefers Opus in WebM, then MP4 for Safari, then Ogg", () => {
    expect(pickRecordingType(supports("audio/webm;codecs=opus", "audio/webm", "audio/mp4"))).toBe("audio/webm;codecs=opus");
    expect(pickRecordingType(supports("audio/webm"))).toBe("audio/webm");
    expect(pickRecordingType(supports("audio/mp4"))).toBe("audio/mp4");
    expect(pickRecordingType(supports("audio/ogg;codecs=opus"))).toBe("audio/ogg;codecs=opus");
  });

  it("lets the browser choose when it supports none of them, and survives a throwing check", () => {
    expect(pickRecordingType(supports())).toBeNull();
    expect(
      pickRecordingType((type) => {
        if (type.startsWith("audio/webm")) throw new Error("unknown");
        return type === "audio/mp4";
      }),
    ).toBe("audio/mp4");
  });

  it("names the upload with an extension the server knows", () => {
    expect(recordingExtension("audio/webm;codecs=opus")).toBe("webm");
    expect(recordingExtension("audio/mp4")).toBe("m4a");
    expect(recordingExtension("audio/mp4;codecs=mp4a.40.2")).toBe("m4a");
    expect(recordingExtension("audio/ogg; codecs=opus")).toBe("ogg");
    expect(recordingExtension("audio/mpeg")).toBe("mp3");
    expect(recordingExtension("audio/wav")).toBe("wav");
    expect(recordingExtension("")).toBe("webm");
    expect(recordingExtension(null)).toBe("webm");
    expect(recordingFilename("audio/mp4")).toBe("recording.m4a");
    expect(recordingFilename("audio/webm")).toBe("recording.webm");
  });
});

describe("explanations", () => {
  it("joins service names and says the recording isn't kept", () => {
    expect(joinNames([])).toBe("");
    expect(joinNames(["AudD"])).toBe("AudD");
    expect(joinNames(["AudD", "ACRCloud"])).toBe("AudD and ACRCloud");
    expect(joinNames(["A", "B", "C"])).toBe("A, B and C");
    const text = listenExplanation(["AudD", "ACRCloud"]);
    expect(text).toContain(`${LISTEN_SECONDS} seconds`);
    expect(text).toContain("AudD and ACRCloud");
    expect(text).toContain("isn’t kept");
    expect(listenExplanation([])).toContain("the recognition service");
  });

  it("explains why the microphone can't be used", () => {
    expect(microphoneProblem({ name: "NotAllowedError" })).toMatch(/blocked/);
    expect(microphoneProblem({ name: "NotFoundError" })).toMatch(/No microphone/);
    expect(microphoneProblem({ name: "OverconstrainedError" })).toMatch(/No microphone/);
    expect(microphoneProblem({ name: "NotReadableError" })).toMatch(/Another app/);
    expect(microphoneProblem({ name: "SecurityError" })).toMatch(/https/);
    expect(microphoneProblem(new Error("x"))).toBe("The microphone couldn’t be used.");
    expect(microphoneProblem(null)).toBe("The microphone couldn’t be used.");
  });

  it("checks for a secure page, getUserMedia and MediaRecorder", () => {
    expect(recordingSupport({ isSecureContext: true, hasGetUserMedia: true, hasMediaRecorder: true })).toEqual({ ok: true });
    const insecure = recordingSupport({ isSecureContext: false, hasGetUserMedia: true, hasMediaRecorder: true });
    expect(insecure.ok).toBe(false);
    expect(!insecure.ok && insecure.message).toMatch(/secure/);
    const noGum = recordingSupport({ isSecureContext: true, hasGetUserMedia: false, hasMediaRecorder: true });
    expect(!noGum.ok && noGum.message).toMatch(/microphone/);
    const noRecorder = recordingSupport({ isSecureContext: true, hasGetUserMedia: true, hasMediaRecorder: false });
    expect(!noRecorder.ok && noRecorder.message).toMatch(/record audio/);
  });
});

describe("listen errors", () => {
  const error = (status: number, message = "", details: Record<string, unknown> | null = null, retryAfterSeconds: number | null = null) =>
    new ApiError({ status, code: "x", message, details, retryAfterSeconds });

  it("shows the server's reason when it's switched off or unavailable", () => {
    expect(listenErrorMessage(error(403, "Recognizing what the microphone hears is turned off."))).toBe("Recognizing what the microphone hears is turned off.");
    expect(listenErrorMessage(error(409, "Today's limit of paid recognition requests is reached.", { reason: "unavailable" }))).toBe(
      "Today's limit of paid recognition requests is reached.",
    );
  });

  it("explains a recording problem and the hourly limit", () => {
    expect(listenErrorMessage(error(422, "Invalid", { fields: { audio: ["the recording is empty"] } }))).toBe("The recording couldn’t be used: the recording is empty. Try again.");
    expect(listenErrorMessage(error(422, "Invalid"))).toBe("The recording couldn’t be used. Try again.");
    expect(listenErrorMessage(error(429, "Too many", null, 600))).toBe("You’ve reached the limit of 30 songs an hour. Try again in 10 minutes.");
    expect(listenErrorMessage(error(429, "Too many", null, 30))).toBe("You’ve reached the limit of 30 songs an hour. Try again in 1 minute.");
    expect(listenErrorMessage(error(429, "Too many"))).toBe("You’ve reached the limit of 30 songs an hour. Try again later.");
    expect(listenErrorMessage(new Error("boom"))).toBe("Couldn’t identify the recording.");
  });
});

describe("links and levels", () => {
  it("only opens https links", () => {
    expect(safeHttpsUrl("https://lis.tn/abc")).toBe("https://lis.tn/abc");
    expect(safeHttpsUrl("http://lis.tn/abc")).toBeNull();
    expect(safeHttpsUrl("javascript:alert(1)")).toBeNull();
    expect(safeHttpsUrl("not a url")).toBeNull();
    expect(safeHttpsUrl(null)).toBeNull();
  });

  it("turns analyser samples into a 0–1 level", () => {
    expect(levelFromSamples([])).toBe(0);
    expect(levelFromSamples(new Uint8Array(64).fill(128))).toBe(0);
    expect(levelFromSamples(new Uint8Array(64).fill(255))).toBe(1);
    const quiet = levelFromSamples(Uint8Array.from({ length: 64 }, (_, i) => (i % 2 ? 136 : 120)));
    expect(quiet).toBeGreaterThan(0);
    expect(quiet).toBeLessThan(1);
  });
});
