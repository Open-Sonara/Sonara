import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { ServerEvent } from "./protocol";

vi.mock("@/lib/api/endpoints", () => ({
  devicesApi: { create: vi.fn(async () => ({ id: "11111111-2222-3333-4444-555555555555" })) },
}));

/** A WebSocket stand-in: opens at once and lets the test push server messages. */
class FakeSocket {
  static readonly OPEN = 1;
  static instances: FakeSocket[] = [];
  readyState = 0;
  sent: string[] = [];
  onopen: (() => void) | null = null;
  onmessage: ((e: { data: string }) => void) | null = null;
  onclose: ((e: { code: number }) => void) | null = null;
  constructor(public url: string) {
    FakeSocket.instances.push(this);
    setTimeout(() => {
      this.readyState = 1;
      this.onopen?.();
    }, 0);
  }
  send(text: string) {
    this.sent.push(text);
  }
  close() {
    this.readyState = 3;
  }
  receive(event: unknown) {
    this.onmessage?.({ data: JSON.stringify(event) });
  }
}

describe("Connect events reach every tab", () => {
  beforeEach(() => {
    FakeSocket.instances = [];
    vi.stubGlobal("WebSocket", FakeSocket);
    window.localStorage.clear();
  });
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("relays a notification from the tab holding the socket to the other tabs", async () => {
    expect(typeof BroadcastChannel).toBe("function");
    const { ConnectClient } = await import("./connect-client");
    const describe = () => ({ name: "Test browser" });
    const leaderEvents: ServerEvent[] = [];
    const followerEvents: ServerEvent[] = [];
    const first = new ConnectClient("user-1", { onEvent: (e) => leaderEvents.push(e), onSignedOut: () => {} }, describe);
    first.start();
    // The first tab claims the socket (BroadcastChannel election: no Web Locks in the test environment).
    await vi.waitFor(() => expect(FakeSocket.instances).toHaveLength(1), { timeout: 3000 });
    const second = new ConnectClient("user-1", { onEvent: (e) => followerEvents.push(e), onSignedOut: () => {} }, describe);
    second.start();
    await new Promise((r) => setTimeout(r, 900));
    expect(FakeSocket.instances).toHaveLength(1); // still one socket for the browser
    expect(first.isLeader).toBe(true);
    expect(second.isLeader).toBe(false);

    const notification = {
      type: "notification",
      notification: { id: "n1", category: "playlists", title: "Sam added 2 tracks to “Road Trip”", body: "", data: {}, count: 1, read: false, created_at: "", updated_at: "" },
      unread: 3,
    };
    FakeSocket.instances[0].receive(notification);
    expect(leaderEvents.at(-1)).toMatchObject({ type: "notification", unread: 3 });
    await vi.waitFor(() => expect(followerEvents.at(-1)).toMatchObject({ type: "notification", unread: 3, notification: { id: "n1" } }), { timeout: 2000 });

    second.stop();
    first.stop();
  });
});
