import { describe, expect, it, vi } from "vitest";
import { audioOutputs, routeToOutput } from "./output-device";

describe("audioOutputs", () => {
  it("keeps named outputs, without the system's aliases or other kinds", () => {
    const outputs = audioOutputs([
      { kind: "audioinput", deviceId: "mic", label: "Microphone" },
      { kind: "audiooutput", deviceId: "default", label: "Default - Speakers" },
      { kind: "audiooutput", deviceId: "communications", label: "Communications - Headset" },
      { kind: "audiooutput", deviceId: "abc", label: "Speakers" },
      { kind: "audiooutput", deviceId: "def", label: "" },
      { kind: "audiooutput", deviceId: "", label: "Hidden" },
      { kind: "audiooutput", deviceId: "ghi", label: "Headphones" },
    ]);
    expect(outputs).toEqual([
      { id: "abc", label: "Speakers" },
      { id: "ghi", label: "Headphones" },
    ]);
  });
});

describe("routeToOutput", () => {
  it("sends every target that can be routed to the output, and skips the rest", async () => {
    const a = { setSinkId: vi.fn().mockResolvedValue(undefined) };
    const b = { setSinkId: vi.fn().mockResolvedValue(undefined) };
    expect(await routeToOutput([a, null, {}, b], "abc")).toBe(true);
    expect(a.setSinkId).toHaveBeenCalledWith("abc");
    expect(b.setSinkId).toHaveBeenCalledWith("abc");
  });

  it("uses the default output for no choice", async () => {
    const a = { setSinkId: vi.fn().mockResolvedValue(undefined) };
    await routeToOutput([a], null);
    expect(a.setSinkId).toHaveBeenCalledWith("");
  });

  it("falls back to the default output when the chosen one can't be used", async () => {
    const a = { setSinkId: vi.fn((id: string) => (id ? Promise.reject(new DOMException("gone", "NotFoundError")) : Promise.resolve())) };
    expect(await routeToOutput([a], "unplugged")).toBe(false);
    expect(a.setSinkId).toHaveBeenLastCalledWith("");
  });
});
