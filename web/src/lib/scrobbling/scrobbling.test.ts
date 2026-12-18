import { describe, expect, it } from "vitest";
import { ApiError } from "@/lib/api/errors";
import {
  accountLabel,
  activityText,
  fieldMessage,
  lastfmCallbackResult,
  refetchWhileWaiting,
  retriedText,
  unavailableText,
  type ScrobbleAccount,
  type Scrobbling,
} from "./scrobbling";

const NOW = new Date("2026-12-18T12:00:00Z");

describe("scrobbling texts", () => {
  it("says what was sent, when, and what waits; never a 0 as if it had been counted", () => {
    expect(activityText({ sent: 0, last_sent_at: null, waiting: 0 }, NOW)).toBe("Nothing sent yet");
    expect(activityText({ sent: 0, last_sent_at: null, waiting: 3 }, NOW)).toBe("Nothing sent yet · 3 waiting");
    const sent = activityText({ sent: 1, last_sent_at: "2026-12-18T11:55:00Z", waiting: 0 }, NOW);
    expect(sent).toMatch(/^1 play sent, the last one .*5/);
    expect(activityText({ sent: 1200, last_sent_at: null, waiting: 1 }, NOW)).toBe("1,200 plays sent · 1 waiting");
  });

  it("names an account by person and service", () => {
    expect(accountLabel({ external_user: "ana", name: "Last.fm" })).toBe("ana on Last.fm");
  });

  it("explains why a service can't be connected, with what an administrator can do", () => {
    const lastfm = { id: "lastfm", name: "Last.fm", available: false, reason: "no_server_key" } as const;
    expect(unavailableText({ ...lastfm, available: true, reason: null }, true)).toBeNull();
    expect(unavailableText(lastfm, true)).toContain("shared secret");
    expect(unavailableText(lastfm, false)).toContain("administrator");
    expect(unavailableText({ ...lastfm, reason: "off" }, false)).toBe("An administrator turned this off.");
  });

  it("counts what a retry put back and what can't go anymore", () => {
    expect(retriedText({ retried: 2, left: 0 })).toBe("Sending 2 again");
    expect(retriedText({ retried: 2, left: 1 })).toBe("Sending 2 again. 1 can’t be sent anymore.");
    expect(retriedText({ retried: 0, left: 0 })).toBe("There was nothing to send again.");
    expect(retriedText({ retried: 0, left: 4 })).toContain("None of them");
  });

  it("shows the server's reason for a field as a sentence, else the message", () => {
    const refused = new ApiError({ status: 422, code: "validation_error", message: "Some fields are wrong.", details: { fields: { token: ["ListenBrainz doesn't know this token"] } } });
    expect(fieldMessage(refused, "token", "x")).toBe("ListenBrainz doesn't know this token.");
    expect(fieldMessage(refused, "address", "x")).toBe("Some fields are wrong.");
  });
});

describe("the way back from Last.fm", () => {
  it("reads the result the server put in the address", () => {
    expect(lastfmCallbackResult(new URLSearchParams("lastfm=connected"))).toEqual({ kind: "connected" });
    expect(lastfmCallbackResult(new URLSearchParams("lastfm=error&message=Start+again."))).toEqual({ kind: "error", message: "Start again." });
    expect(lastfmCallbackResult(new URLSearchParams("lastfm=error"))?.kind).toBe("error");
    expect(lastfmCallbackResult(new URLSearchParams("lastfm=other"))).toBeNull();
    expect(lastfmCallbackResult(new URLSearchParams(""))).toBeNull();
  });
});

describe("refetching", () => {
  const data = (account: Partial<ScrobbleAccount>) => ({ accounts: [account] }) as unknown as Scrobbling;
  it("asks again only while an account that works has something waiting", () => {
    expect(refetchWhileWaiting(undefined)).toBe(false);
    expect(refetchWhileWaiting(data({ waiting: 0, state: "ok" }))).toBe(false);
    expect(refetchWhileWaiting(data({ waiting: 2, state: "ok" }))).toBe(5_000);
    expect(refetchWhileWaiting(data({ waiting: 2, state: "retrying" }))).toBe(false);
    expect(refetchWhileWaiting(data({ waiting: 2, state: "paused" }))).toBe(false);
  });
});
