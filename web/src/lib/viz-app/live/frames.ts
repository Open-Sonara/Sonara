/**
 * Frames on the live wire: the engine's `FrameMessage` (`analysis/codec.ts`) plus `at`, when the frame was heard on the
 * server's clock. Only the links load this file (it brings the codec), never the shell.
 */
import { encodeFrame, parseFrame, toText, type Bytes, type FrameMessage, type FrameStreams } from "@/lib/visualizer/analysis/codec";
import type { AnalysisFrame } from "@/lib/visualizer/analysis/frame";
import type { Stream } from "./protocol";

export type LiveFrame = FrameMessage<Bytes> & { at?: number };

/** Where frames go on a receiving page: the engine's remote source (`createRemoteSource()`) fits. */
export interface FrameSink {
  /** `arrived`: `performance.now()` when it came. */
  push(message: LiveFrame, arrived?: number): void;
  /** No more frames from this player (another one is followed, the connection is gone): `reason` for people. */
  end(reason: string | null): void;
}

export function frameStreams(streams: Iterable<Stream>): FrameStreams {
  const set = new Set(streams);
  return { levels: set.has("levels"), bands: set.has("bands"), beats: set.has("beats"), waveform: set.has("waveform") };
}

export function wantsFrames(streams: FrameStreams): boolean {
  return Boolean(streams.levels || streams.bands || streams.beats || streams.waveform);
}

/** For a socket: base64 text. `at` is left out before the server's clock is known (the server then stamps it). */
export function socketFrame(frame: AnalysisFrame, streams: FrameStreams, at: number | null): string {
  const message: FrameMessage<string> & { at?: number } = toText(encodeFrame(frame, streams));
  if (at !== null) message.at = Math.round(at);
  return JSON.stringify(message);
}

/** For tabs of this browser: typed arrays (structured clone), `at` on `Date.now()`. */
export function channelFrame(frame: AnalysisFrame, streams: FrameStreams, at: number): LiveFrame {
  const message: LiveFrame = encodeFrame(frame, streams);
  message.at = Math.round(at);
  return message;
}

/** Checks a frame from outside. Null when it isn't one. */
export function readFrame(data: unknown): LiveFrame | null {
  const message: LiveFrame | null = parseFrame(data);
  if (!message) return null;
  const at = (data as { at?: unknown }).at;
  if (typeof at === "number" && Number.isFinite(at)) message.at = at;
  return message;
}
