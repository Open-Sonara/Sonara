/**
 * Tabs of one person in one browser talk over a BroadcastChannel: a display next to the player gets its frames without
 * the way through the server (contracts-live.md §9). Typed arrays travel as they are; `at` is `Date.now()`.
 */
import type { LiveFrame } from "./frames";
import { channelName, envelopeOf, type Envelope, type Message } from "./protocol";

export interface ChannelLike {
  postMessage(data: unknown): void;
  close(): void;
  onmessage: ((event: { data: unknown }) => void) | null;
}

export type ChannelFactory = (name: string) => ChannelLike | null;

export function browserChannel(name: string): ChannelLike | null {
  if (typeof BroadcastChannel === "undefined") return null;
  try {
    return new BroadcastChannel(name) as unknown as ChannelLike;
  } catch {
    return null;
  }
}

export class TabChannel {
  private readonly channel: ChannelLike | null;
  private readonly listeners = new Set<(envelope: Envelope) => void>();

  /** `self`: this page's id; its own messages and those for somebody else don't reach its listeners. */
  constructor(
    userId: string,
    readonly self: string,
    factory: ChannelFactory | null = browserChannel,
  ) {
    this.channel = factory ? factory(channelName(userId)) : null;
    if (this.channel)
      this.channel.onmessage = (event) => {
        const envelope = envelopeOf(event.data);
        if (!envelope || envelope.from === this.self || (envelope.to !== null && envelope.to !== this.self)) return;
        for (const listener of [...this.listeners]) {
          try {
            listener(envelope);
          } catch {
            // one listener's mistake isn't the others'
          }
        }
      };
  }

  get available(): boolean {
    return this.channel !== null;
  }

  /** `m`: a message, or a frame with its typed arrays (they travel as they are). */
  post(to: string | null, session: string | null, m: Message | LiveFrame): void {
    if (!this.channel) return;
    try {
      this.channel.postMessage({ v: 1, from: this.self, to, session, m: m as Message } satisfies Envelope);
    } catch {
      // closed, or something in it can't be cloned: the next one goes
    }
  }

  listen(listener: (envelope: Envelope) => void): () => void {
    this.listeners.add(listener);
    return () => {
      this.listeners.delete(listener);
    };
  }

  close(): void {
    this.listeners.clear();
    if (!this.channel) return;
    this.channel.onmessage = null;
    try {
      this.channel.close();
    } catch {
      // closed already
    }
  }
}
