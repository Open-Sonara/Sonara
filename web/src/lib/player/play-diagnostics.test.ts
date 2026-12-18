import { describe, expect, it, vi } from "vitest";
import { mediaErrorCode, PlayDiagnostics } from "./play-diagnostics";

/** Phase 43: how playing went, told once per song without naming it. */

function setup({ recorded = true, about = { client: "web", delivery: "stream" as const } as { client: string; delivery: "stream" } | null } = {}) {
  let now = 0;
  const send = vi.fn(async () => ({ recorded }));
  const diagnostics = new PlayDiagnostics({ send, now: () => now, describe: () => about });
  return { diagnostics, send, wait: (ms: number) => void (now += ms) };
}

describe("how playing went", () => {
  it("tells how long a song took to start, its stalls and errors", () => {
    const { diagnostics, send, wait } = setup();
    diagnostics.asked();
    wait(400);
    diagnostics.asked(); // pressed again: still the same wait
    wait(20);
    diagnostics.playing();
    wait(60_000);
    diagnostics.waiting();
    wait(1_500);
    diagnostics.waiting();
    wait(500);
    diagnostics.playing();
    diagnostics.waiting();
    wait(1_000);
    diagnostics.stopped(); // paused while it loaded: the rest isn't the connection's fault
    wait(60_000);
    diagnostics.playing();
    for (let i = 0; i < 3; i += 1) diagnostics.error("network");
    diagnostics.error("decode");
    diagnostics.finish({ keepalive: true });
    expect(send).toHaveBeenCalledExactlyOnceWith(
      { client: "web", delivery: "stream", startup_ms: 420, stalls: 2, stalled_ms: 3_000, errors: ["network", "decode"] },
      { keepalive: true },
    );
    diagnostics.finish();
    expect(send).toHaveBeenCalledTimes(1);
  });

  it("says nothing about a song that was loaded ahead and played through, or one the listener gave up on", () => {
    const { diagnostics, send, wait } = setup();
    diagnostics.playing();
    diagnostics.finish();
    diagnostics.asked();
    wait(900);
    diagnostics.stopped();
    diagnostics.finish();
    expect(send).not.toHaveBeenCalled();
  });

  it("stops once the server says it's off, until someone else signs in", async () => {
    const { diagnostics, send } = setup({ recorded: false });
    const failed = async () => {
      diagnostics.error("other");
      diagnostics.finish();
      await Promise.resolve();
      await Promise.resolve();
    };
    await failed();
    await failed();
    expect(send).toHaveBeenCalledTimes(1);
    diagnostics.reset();
    await failed();
    expect(send).toHaveBeenCalledTimes(2);
  });

  it("sends nothing to servers that don't take it", () => {
    const { diagnostics, send } = setup({ about: null });
    diagnostics.error("decode");
    diagnostics.finish();
    expect(send).not.toHaveBeenCalled();
  });

  it("names media errors", () => {
    expect([2, 3, 4, 1, undefined].map(mediaErrorCode)).toEqual(["network", "decode", "not_supported", "other", "other"]);
  });
});
