import { devicesApi } from "@/lib/api/endpoints";
import { isApiError } from "@/lib/api/errors";
import type { DeviceCreateRequest } from "@/lib/api/types";
import { setConnectSender, useConnectStore, type ConnectData, type LinkStatus } from "@/stores/connect-store";
import { readStoredDeviceId, readStoredDeviceType, storeDeviceId, storeDeviceType } from "./device-info";
import { electLeader, type Election } from "./leader";
import {
  CLOSE_FORBIDDEN,
  CLOSE_UNAUTHENTICATED,
  CLOSE_UNKNOWN_DEVICE,
  PING_INTERVAL_MS,
  RateGuard,
  connectSocketUrl,
  parseServerEvent,
  reconnectDelay,
  type ClientMessage,
  type ServerEvent,
} from "./protocol";

export interface ConnectHandlers {
  /** Every server event, in every tab of this browser (the leader relays them). */
  onEvent: (event: ServerEvent) => void;
  /** The socket was closed because the session ended. */
  onSignedOut: () => void;
}

type RelayMessage =
  | { kind: "event"; event: ServerEvent }
  | { kind: "link"; status: LinkStatus; retryAt: number | null; problem: string | null }
  | { kind: "device"; id: string | null }
  | { kind: "send"; message: ClientMessage }
  | { kind: "sync-request" }
  | { kind: "snapshot"; data: Partial<ConnectData> }
  | { kind: "owner"; tabId: string | null }
  | { kind: "reregister" };

const randomId = () =>
  typeof crypto !== "undefined" && "randomUUID" in crypto ? crypto.randomUUID() : `${Date.now().toString(36)}-${Math.random().toString(36).slice(2)}`;

/**
 * This browser's Sonara Connect link: registers the device, and in the tab elected leader holds the
 * WebSocket (ping, reconnect with backoff, close codes). Other tabs get every event and send through the
 * leader over a BroadcastChannel. State goes into the Connect store; player actions are the caller's.
 */
export class ConnectClient {
  /** The one this tab runs: the Visualizer's live link asks it whether this tab plays for the device (Phase 44). */
  static current: ConnectClient | null = null;
  readonly tabId = randomId();
  private channel: BroadcastChannel | null = null;
  private election: Election | null = null;
  private leader = false;
  private socket: WebSocket | null = null;
  private attempt = 0;
  private retryTimer: ReturnType<typeof setTimeout> | null = null;
  private pingTimer: ReturnType<typeof setInterval> | null = null;
  private stopped = false;
  private guard = new RateGuard();
  private lastRegisteredAt = 0;
  private registering = false;

  constructor(
    private readonly userId: string,
    private readonly handlers: ConnectHandlers,
    private readonly describe: () => DeviceCreateRequest,
  ) {}

  private get store() {
    return useConnectStore.getState();
  }

  start(): void {
    ConnectClient.current = this;
    this.store.reset();
    this.store.setDeviceId(readStoredDeviceId(this.userId));
    this.store.setLink("connecting");
    if (typeof BroadcastChannel !== "undefined") {
      this.channel = new BroadcastChannel(`sonara-connect:${this.userId}`);
      this.channel.onmessage = (event: MessageEvent<RelayMessage>) => this.onRelay(event.data);
      this.post({ kind: "sync-request" });
    }
    setConnectSender((message) => this.send(message));
    this.election = electLeader(`sonara-connect:${this.userId}`, this.tabId, (leader) => this.setLeader(leader));
    window.addEventListener("online", this.onOnline);
    window.addEventListener("pagehide", this.onPageHide);
  }

  stop(): void {
    this.stopped = true;
    window.removeEventListener("online", this.onOnline);
    window.removeEventListener("pagehide", this.onPageHide);
    this.onPageHide();
    this.election?.stop();
    this.closeSocket();
    this.channel?.close();
    this.channel = null;
    setConnectSender(null);
    this.store.reset();
  }

  get isLeader(): boolean {
    return this.leader;
  }

  /** The tab that executes commands and transfers: the one that last started playback, else the leader. */
  isPlaybackTab(): boolean {
    const owner = this.store.ownerTabId;
    return owner === this.tabId || (owner === null && this.leader);
  }

  /** This tab started playing: it now plays for the device. */
  claimPlayback(): void {
    if (this.store.ownerTabId === this.tabId) return;
    this.store.setOwnerTab(this.tabId);
    this.post({ kind: "owner", tabId: this.tabId });
  }

  /** Sends a message on the socket (directly in the leader, relayed from other tabs). */
  send(message: ClientMessage): boolean {
    if (this.leader) return this.sendOnSocket(message);
    if (!this.channel || this.store.status !== "connected") return false;
    this.post({ kind: "send", message });
    return true;
  }

  /** The stored device id was rejected (a stream or API call said it doesn't exist): register again. */
  forgetDevice(): void {
    storeDeviceId(this.userId, null);
    storeDeviceType(this.userId, null);
    this.store.setDeviceId(null);
    this.post({ kind: "device", id: null });
  }

  /** Forget the device id and register again (the leader does it; other tabs ask the leader). */
  reregister(): void {
    if (!this.leader) {
      this.post({ kind: "reregister" });
      return;
    }
    if (Date.now() - this.lastRegisteredAt < 10_000) return;
    this.forgetDevice();
    this.closeSocket();
    this.attempt = 0;
    void this.connect();
  }

  // --- leader: registration and socket ----------------------------------------------------------------

  private setLeader(leader: boolean): void {
    if (this.stopped && leader) return;
    this.leader = leader;
    if (leader) {
      this.attempt = 0;
      void this.connect();
    } else {
      this.closeSocket();
    }
  }

  private link(status: LinkStatus, extra: { retryAt?: number | null; problem?: string | null } = {}): void {
    this.store.setLink(status, extra);
    this.post({ kind: "link", status, retryAt: extra.retryAt ?? null, problem: extra.problem ?? null });
  }

  private async ensureDevice(): Promise<string | null> {
    const known = this.store.deviceId ?? readStoredDeviceId(this.userId);
    // The desktop app connected before this server's web UI knew it, so it was registered as a browser ("Chrome on
    // Windows"): replace that device with one for the app.
    const outdated = Boolean(known) && this.describe().device_type === "desktop" && readStoredDeviceType(this.userId) !== "desktop";
    if (known && !outdated) {
      if (known !== this.store.deviceId) this.store.setDeviceId(known);
      return known;
    }
    if (this.registering) return null;
    this.registering = true;
    this.link("registering");
    try {
      if (known && outdated) {
        await devicesApi.remove(known).catch(() => undefined);
        this.forgetDevice();
      }
      const device = await devicesApi.create(this.describe());
      this.lastRegisteredAt = Date.now();
      storeDeviceId(this.userId, device.id);
      storeDeviceType(this.userId, device.device_type);
      this.store.setDeviceId(device.id);
      this.post({ kind: "device", id: device.id });
      return device.id;
    } catch (error) {
      if (isApiError(error) && error.status === 403) {
        this.link("unavailable", { problem: "Your account isn’t allowed to stream, so Connect is off." });
        return null;
      }
      if (isApiError(error) && error.status === 401) {
        this.link("unavailable", { problem: "Signed out." });
        return null;
      }
      this.scheduleRetry();
      return null;
    } finally {
      this.registering = false;
    }
  }

  private async connect(): Promise<void> {
    if (this.stopped || !this.leader || this.socket) return;
    this.clearRetry();
    const deviceId = await this.ensureDevice();
    if (!deviceId || this.stopped || !this.leader || this.socket) return;
    this.link("connecting");
    let ws: WebSocket;
    try {
      ws = new WebSocket(connectSocketUrl(window.location, deviceId));
    } catch {
      this.scheduleRetry();
      return;
    }
    this.socket = ws;
    ws.onopen = () => {
      if (this.socket !== ws) return;
      this.attempt = 0;
      this.link("connected");
      this.pingTimer = setInterval(() => this.sendOnSocket({ type: "ping" }), PING_INTERVAL_MS);
    };
    ws.onmessage = (message: MessageEvent) => {
      if (this.socket !== ws) return;
      const event = parseServerEvent(message.data);
      if (!event || event.type === "pong") return;
      this.dispatch(event);
      this.post({ kind: "event", event });
    };
    ws.onclose = (close: CloseEvent) => {
      if (this.socket !== ws) return;
      this.socket = null;
      this.stopPing();
      this.onClosed(close.code);
    };
  }

  private onClosed(code: number): void {
    if (this.stopped || !this.leader) return;
    if (code === CLOSE_UNAUTHENTICATED) {
      this.link("unavailable", { problem: "Signed out." });
      this.handlers.onSignedOut();
      return;
    }
    if (code === CLOSE_FORBIDDEN) {
      this.link("unavailable", { problem: "This account can’t use Connect." });
      return;
    }
    if (code === CLOSE_UNKNOWN_DEVICE) {
      // The device was removed (here or elsewhere) or never existed on this server: register again,
      // but don't loop if a fresh registration is rejected straight away.
      this.forgetDevice();
      if (Date.now() - this.lastRegisteredAt < 10_000) this.scheduleRetry();
      else void this.connect();
      return;
    }
    this.scheduleRetry();
  }

  private scheduleRetry(): void {
    if (this.stopped || !this.leader) return;
    this.clearRetry();
    const delay = reconnectDelay(this.attempt++);
    this.link("retrying", { retryAt: Date.now() + delay });
    this.retryTimer = setTimeout(() => {
      this.retryTimer = null;
      void this.connect();
    }, delay);
  }

  private clearRetry(): void {
    if (this.retryTimer) clearTimeout(this.retryTimer);
    this.retryTimer = null;
  }

  private stopPing(): void {
    if (this.pingTimer) clearInterval(this.pingTimer);
    this.pingTimer = null;
  }

  private closeSocket(): void {
    this.clearRetry();
    this.stopPing();
    const ws = this.socket;
    this.socket = null;
    if (ws && ws.readyState <= WebSocket.OPEN) ws.close(1000);
  }

  private sendOnSocket(message: ClientMessage): boolean {
    const ws = this.socket;
    if (!ws || ws.readyState !== WebSocket.OPEN) return false;
    if (message.type !== "ping" && !this.guard.take(Date.now())) return false;
    ws.send(JSON.stringify(message));
    return true;
  }

  private onOnline = () => {
    if (this.leader && !this.socket && !this.stopped) {
      this.attempt = 0;
      void this.connect();
    }
  };

  private onPageHide = () => {
    if (this.store.ownerTabId === this.tabId) this.post({ kind: "owner", tabId: null });
  };

  // --- events and the tab relay -----------------------------------------------------------------------

  private dispatch(event: ServerEvent): void {
    const store = this.store;
    switch (event.type) {
      case "hello":
      case "devices":
        store.applySnapshot(event);
        break;
      case "active":
        store.setActive(event.device_id);
        break;
      case "state":
        store.applyState(event.state, true);
        break;
      case "transfer":
        store.setActive(event.device_id);
        if (event.state) store.applyState(event.state, false);
        break;
      default:
        break;
    }
    this.handlers.onEvent(event);
  }

  private post(message: RelayMessage): void {
    try {
      this.channel?.postMessage(message);
    } catch {
      // Channel closed.
    }
  }

  private onRelay(message: RelayMessage): void {
    if (!message || typeof message !== "object" || this.stopped) return;
    switch (message.kind) {
      case "event":
        if (!this.leader) this.dispatch(message.event);
        break;
      case "link":
        if (!this.leader) this.store.setLink(message.status, { retryAt: message.retryAt, problem: message.problem });
        break;
      case "device":
        if (!this.leader) this.store.setDeviceId(message.id);
        break;
      case "send":
        if (this.leader) this.sendOnSocket(message.message);
        break;
      case "sync-request":
        if (this.leader) {
          const { deviceId, status, retryAt, problem, devices, activeDeviceId, state, stateAt, ownerTabId } = this.store;
          this.post({ kind: "snapshot", data: { deviceId, status, retryAt, problem, devices, activeDeviceId, state, stateAt, ownerTabId } });
        }
        break;
      case "snapshot":
        if (!this.leader) this.store.hydrate(message.data);
        break;
      case "reregister":
        if (this.leader) this.reregister();
        break;
      case "owner":
        // A tab that closes only gives up the role if it still holds it.
        if (message.tabId !== null || this.store.ownerTabId !== null) this.store.setOwnerTab(message.tabId);
        break;
    }
  }
}
