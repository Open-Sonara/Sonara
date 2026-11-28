/**
 * Phase 20: virtual tracks are spans of another track's file. The player plays the original's stream from the
 * span's start, treats the span's end as the end of the track, and shows time relative to the span.
 */

export interface PlayerSegment {
  source_track_id: string;
  start_ms: number;
  end_ms: number;
  source_stream_url: string;
}

/** Seconds in the source file. */
export interface Span {
  start: number;
  end: number;
}

export function spanOf(segment: PlayerSegment | null | undefined): Span | null {
  if (!segment || !(segment.end_ms > segment.start_ms)) return null;
  return { start: segment.start_ms / 1000, end: segment.end_ms / 1000 };
}

export function spanLength(span: Span): number {
  return span.end - span.start;
}

/** Source time → time within the span (0 … length). */
export function toSpanTime(sourceTime: number, span: Span | null): number {
  if (!span) return sourceTime;
  return Math.min(spanLength(span), Math.max(0, sourceTime - span.start));
}

/** Time within the span → source time. */
export function toSourceTime(spanTime: number, span: Span | null): number {
  if (!span) return spanTime;
  return span.start + Math.min(spanLength(span), Math.max(0, spanTime));
}

/** The span is over (a little early, so the next part starts without hearing the following song). */
export function spanEnded(sourceTime: number, span: Span | null, lead = 0.05): boolean {
  return Boolean(span) && sourceTime >= span!.end - lead;
}

/** The position to show and the length to show, for a deck playing `span` (or a whole file). */
export function displayTimes(sourceTime: number, fileDuration: number, span: Span | null): { position: number; duration: number } {
  if (!span) return { position: sourceTime, duration: fileDuration };
  return { position: toSpanTime(sourceTime, span), duration: spanLength(span) };
}
