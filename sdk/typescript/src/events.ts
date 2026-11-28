/**
 * Sonara events from `/api/v1/events` (server-sent events) as an async iterator. It reconnects with `since`, so
 * no events are missed in between. Works with any fetch that streams response bodies (Node 20+, browsers).
 *
 * ```ts
 * for await (const event of events("https://music.example.org", "snr_…", { channels: ["playback"] })) {
 *   console.log(event.type, event.payload);
 * }
 * ```
 */

import { SonaraAPIError, apiRoot, query } from "./client.js";

export interface SonaraEvent {
  id: string;
  type: string;
  version: number;
  ts: string;
  seq: number;
  session_id: string | null;
  payload: Record<string, unknown>;
}

export interface EventOptions {
  since?: number;
  channels?: string[];
  reconnect?: boolean;
  signal?: AbortSignal;
  fetch?: typeof fetch;
}

/** Split a server-sent event stream into the `data:` payloads of complete events. */
export class EventParser {
  private buffer = "";
  private data: string[] = [];

  push(chunk: string): string[] {
    this.buffer += chunk;
    const out: string[] = [];
    let index: number;
    while ((index = this.buffer.indexOf("\n")) >= 0) {
      const line = this.buffer.slice(0, index).replace(/\r$/, "");
      this.buffer = this.buffer.slice(index + 1);
      if (line.startsWith("data:")) this.data.push(line.slice(5).replace(/^ /, ""));
      else if (line === "" && this.data.length) {
        out.push(this.data.join("\n"));
        this.data = [];
      }
    }
    return out;
  }
}

const sleep = (ms: number, signal?: AbortSignal) =>
  new Promise<void>((resolve) => {
    const timer = setTimeout(resolve, ms);
    signal?.addEventListener("abort", () => {
      clearTimeout(timer);
      resolve();
    });
  });

export async function* events(baseUrl: string, apiKey: string, options: EventOptions = {}): AsyncGenerator<SonaraEvent> {
  const doFetch = options.fetch ?? globalThis.fetch.bind(globalThis);
  const reconnect = options.reconnect ?? true;
  let last = options.since;
  let delay = 1000;
  while (!options.signal?.aborted) {
    try {
      const url = `${apiRoot(baseUrl)}/events${query({ since: last, channels: options.channels?.join(",") })}`;
      const response = await doFetch(url, {
        headers: { Authorization: `Bearer ${apiKey}`, Accept: "text/event-stream" },
        signal: options.signal,
      });
      if (response.status === 401 || response.status === 403) {
        throw new SonaraAPIError(response.status, "unauthorized", "the key can't read events");
      }
      if (!response.body) throw new Error("the response has no body");
      const parser = new EventParser();
      const decoder = new TextDecoder();
      const reader = response.body.getReader();
      for (;;) {
        const { value, done } = await reader.read();
        if (done) break;
        for (const data of parser.push(decoder.decode(value, { stream: true }))) {
          const event = JSON.parse(data) as SonaraEvent;
          if (event.type === "ping" || event.type === "hello") continue;
          last = event.seq ?? last;
          delay = 1000;
          yield event;
        }
      }
    } catch (error) {
      if (error instanceof SonaraAPIError || options.signal?.aborted || !reconnect) {
        if (options.signal?.aborted) return;
        throw error;
      }
    }
    if (!reconnect) return;
    await sleep(delay, options.signal);
    delay = Math.min(delay * 2, 60_000);
  }
}
