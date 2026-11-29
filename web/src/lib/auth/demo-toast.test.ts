import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "@/lib/api/errors";

const sonner = vi.hoisted(() => ({ shown: [] as { title: string }[], error: vi.fn() }));
vi.mock("sonner", () => ({
  toast: {
    error: (message: string, options?: unknown) => {
      sonner.error(message, options);
      sonner.shown.push({ title: message });
    },
    getToasts: () => sonner.shown,
  },
}));

import { announceDemoRestricted, DEMO_TOAST_ID } from "./demo-toast";

const refused = new ApiError({ status: 403, code: "demo_restricted", message: "Not available in the demo: Uploading files (playlist covers).", details: { feature: "uploads" } });

beforeEach(() => {
  vi.useFakeTimers();
  sonner.shown = [];
  sonner.error.mockReset();
});

afterEach(() => {
  vi.useRealTimers();
});

describe("announceDemoRestricted", () => {
  it("shows the server's message for an unhandled refusal", () => {
    announceDemoRestricted(refused, false);
    vi.runAllTimers();
    expect(sonner.error).toHaveBeenCalledWith("Not available in the demo: Uploading files (playlist covers).", { id: DEMO_TOAST_ID });
  });

  it("stays quiet when the mutation shows its own errors, or for other errors", () => {
    announceDemoRestricted(refused, true);
    announceDemoRestricted(new ApiError({ status: 403, code: "forbidden", message: "No." }), false);
    vi.runAllTimers();
    expect(sonner.error).not.toHaveBeenCalled();
  });

  it("doesn't repeat a toast the caller already showed", () => {
    announceDemoRestricted(refused, false);
    // the caller's catch runs before the deferred check
    sonner.shown.push({ title: refused.message });
    vi.runAllTimers();
    expect(sonner.error).not.toHaveBeenCalled();
  });
});
