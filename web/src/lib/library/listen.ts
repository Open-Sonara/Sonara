import { isApiError } from "@/lib/api/errors";

/** How long "Identify a song" records (the server accepts up to 20 seconds). */
export const LISTEN_SECONDS = 10;

/** Recording formats in order of preference: Opus in WebM (Chrome, Firefox, Edge), then MP4/AAC for Safari. */
export const RECORDING_TYPES = ["audio/webm;codecs=opus", "audio/webm", "audio/mp4", "audio/ogg;codecs=opus"] as const;

/** The first recording type this browser supports, or null to let the browser choose. */
export function pickRecordingType(isTypeSupported: (type: string) => boolean): string | null {
  for (const type of RECORDING_TYPES) {
    try {
      if (isTypeSupported(type)) return type;
    } catch {
      // Some browsers throw for types they don't know.
    }
  }
  return null;
}

/** The file extension the server recognizes for a recorded MIME type (`audio/mp4` → `m4a`). */
export function recordingExtension(mimeType: string | null | undefined): string {
  const type = (mimeType ?? "").split(";")[0].trim().toLowerCase();
  switch (type) {
    case "audio/mp4":
    case "audio/x-m4a":
    case "audio/aac":
      return "m4a";
    case "audio/ogg":
      return "ogg";
    case "audio/mpeg":
      return "mp3";
    case "audio/wav":
    case "audio/x-wav":
      return "wav";
    default:
      return "webm";
  }
}

export function recordingFilename(mimeType: string | null | undefined): string {
  return `recording.${recordingExtension(mimeType)}`;
}

/** "AudD", "AudD and ACRCloud", "A, B and C". */
export function joinNames(names: string[]): string {
  if (names.length <= 1) return names[0] ?? "";
  return `${names.slice(0, -1).join(", ")} and ${names[names.length - 1]}`;
}

/** The one-line explanation shown before recording. */
export function listenExplanation(services: string[]): string {
  const to = services.length > 0 ? joinNames(services) : "the recognition service";
  return `Records about ${LISTEN_SECONDS} seconds with your microphone and sends them to ${to} to identify. The recording isn’t kept.`;
}

/** Why the microphone couldn't be used, from getUserMedia's error (a DOMException name) or a missing API. */
export function microphoneProblem(error: unknown): string {
  const name = error && typeof error === "object" && "name" in error ? String((error as { name: unknown }).name) : "";
  switch (name) {
    case "NotAllowedError":
    case "PermissionDeniedError":
      return "Microphone access was blocked. Allow it for this site in your browser’s settings, then try again.";
    case "SecurityError":
      return "The browser doesn’t allow the microphone on this page. It needs a secure (https) address.";
    case "NotFoundError":
    case "DevicesNotFoundError":
    case "OverconstrainedError":
      return "No microphone was found. Connect one and try again.";
    case "NotReadableError":
    case "TrackStartError":
    case "AbortError":
      return "The microphone couldn’t be started. Another app may be using it.";
    default:
      return "The microphone couldn’t be used.";
  }
}

export type RecordingSupport = { ok: true } | { ok: false; message: string };

/** Whether this page can record at all: a secure context, getUserMedia and MediaRecorder. */
export function recordingSupport(env: { isSecureContext: boolean; hasGetUserMedia: boolean; hasMediaRecorder: boolean; desktop?: boolean }): RecordingSupport {
  if (!env.isSecureContext) {
    return env.desktop
      ? { ok: false, message: "The microphone only works over a secure connection. Connect the app to your server’s https:// address to use it." }
      : { ok: false, message: "Browsers only allow the microphone on secure pages. Open Sonara through an https:// address (or on this computer as localhost) to use it." };
  }
  const subject = env.desktop ? "This app" : "This browser";
  if (!env.hasGetUserMedia) return { ok: false, message: `${subject} can’t use a microphone here.` };
  if (!env.hasMediaRecorder) return { ok: false, message: `${subject} can’t record audio.` };
  return { ok: true };
}

/** What went wrong with `POST /recognition/listen`, in plain words. */
export function listenErrorMessage(error: unknown): string {
  if (!isApiError(error)) return "Couldn’t identify the recording.";
  if (error.status === 0) return error.message || "The recording couldn’t be sent. Check your connection and try again.";
  if (error.status === 403) return error.message || "Identifying songs with the microphone is turned off.";
  if (error.status === 409) return error.message || "No recognition service is available right now.";
  if (error.status === 422) {
    const field = error.fields.audio?.[0];
    return field ? `The recording couldn’t be used: ${field}. Try again.` : "The recording couldn’t be used. Try again.";
  }
  if (error.status === 429) {
    const minutes = error.retryAfterSeconds ? Math.max(1, Math.ceil(error.retryAfterSeconds / 60)) : null;
    return `You’ve reached the limit of 30 songs an hour.${minutes ? ` Try again in ${minutes} minute${minutes === 1 ? "" : "s"}.` : " Try again later."}`;
  }
  return error.message || "Couldn’t identify the recording.";
}

/** A link that may be opened from a recognition result: https only. */
export function safeHttpsUrl(url: string | null | undefined): string | null {
  if (!url) return null;
  try {
    const parsed = new URL(url);
    return parsed.protocol === "https:" ? parsed.toString() : null;
  } catch {
    return null;
  }
}

/** 0–1 loudness from an analyser's time-domain bytes (128 = silence), boosted so speech and music show. */
export function levelFromSamples(samples: ArrayLike<number>): number {
  if (samples.length === 0) return 0;
  let sum = 0;
  for (let i = 0; i < samples.length; i++) {
    const v = (samples[i] - 128) / 128;
    sum += v * v;
  }
  const rms = Math.sqrt(sum / samples.length);
  return Math.min(1, rms * 3);
}
