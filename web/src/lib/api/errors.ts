import { fieldErrorsFromApi, type FieldErrors } from "@/lib/utils/validation";

export interface ApiErrorInit {
  status: number;
  code: string;
  message: string;
  details?: Record<string, unknown> | null;
  requestId?: string | null;
  retryAfterSeconds?: number | null;
}

/** A failed API call, parsed from the `{ error: {...} }` envelope. */
export class ApiError extends Error {
  readonly status: number;
  readonly code: string;
  readonly details: Record<string, unknown> | null;
  /** Field → messages from `details.fields` (validation errors). */
  readonly fields: Record<string, string[]>;
  readonly requestId: string | null;
  /** Seconds from the `Retry-After` header (429 responses). */
  readonly retryAfterSeconds: number | null;

  constructor(init: ApiErrorInit) {
    super(init.message);
    this.name = "ApiError";
    this.status = init.status;
    this.code = init.code;
    this.details = init.details ?? null;
    this.requestId = init.requestId ?? null;
    this.retryAfterSeconds = init.retryAfterSeconds ?? null;
    const fields = (init.details as { fields?: unknown } | null)?.fields;
    this.fields = isFieldMap(fields) ? fields : {};
  }

  /** One message per field, with server paths normalised to form field names. */
  get fieldErrors(): FieldErrors {
    return fieldErrorsFromApi(this.fields);
  }

  get isNetworkError(): boolean {
    return this.status === 0;
  }
}

function isFieldMap(value: unknown): value is Record<string, string[]> {
  if (!value || typeof value !== "object" || Array.isArray(value)) return false;
  return Object.values(value).every(
    (messages) => Array.isArray(messages) && messages.every((m) => typeof m === "string"),
  );
}

export function isApiError(error: unknown): error is ApiError {
  return error instanceof ApiError;
}

/** Parses `Retry-After` (delta-seconds or HTTP date) into seconds. */
export function parseRetryAfter(header: string | null, now: number = Date.now()): number | null {
  if (!header) return null;
  const trimmed = header.trim();
  if (/^\d+$/.test(trimmed)) return Number.parseInt(trimmed, 10);
  const date = Date.parse(trimmed);
  if (Number.isNaN(date)) return null;
  return Math.max(0, Math.ceil((date - now) / 1000));
}

const STATUS_FALLBACK_CODES: Record<number, string> = {
  400: "bad_request",
  401: "unauthenticated",
  403: "forbidden",
  404: "not_found",
  409: "conflict",
  422: "validation_error",
  429: "rate_limited",
  500: "internal_error",
  502: "service_unavailable",
  503: "service_unavailable",
  504: "service_unavailable",
};

/** Builds an ApiError from a non-2xx response body (parsed JSON or raw text). */
export function apiErrorFromResponse(
  status: number,
  body: unknown,
  headers: { get(name: string): string | null },
): ApiError {
  const retryAfterSeconds = parseRetryAfter(headers.get("Retry-After"));
  const headerRequestId = headers.get("X-Request-ID");
  const envelope = (body as { error?: unknown } | null)?.error;
  if (envelope && typeof envelope === "object") {
    const e = envelope as Record<string, unknown>;
    return new ApiError({
      status,
      code: typeof e.code === "string" ? e.code : (STATUS_FALLBACK_CODES[status] ?? "http_error"),
      message: typeof e.message === "string" && e.message ? e.message : defaultMessage(status),
      details: e.details && typeof e.details === "object" ? (e.details as Record<string, unknown>) : null,
      requestId: typeof e.request_id === "string" ? e.request_id : headerRequestId,
      retryAfterSeconds,
    });
  }
  return new ApiError({
    status,
    code: STATUS_FALLBACK_CODES[status] ?? "http_error",
    message: defaultMessage(status),
    requestId: headerRequestId,
    retryAfterSeconds,
  });
}

function defaultMessage(status: number): string {
  if (status === 401) return "You are not signed in.";
  if (status === 403) return "You do not have permission to do that.";
  if (status === 404) return "Not found.";
  if (status === 429) return "Too many attempts. Please wait and try again.";
  if (status === 502 || status === 503 || status === 504) {
    return "The Sonara server is not reachable right now.";
  }
  if (status >= 500) return "The server ran into an unexpected error.";
  return `Request failed (HTTP ${status}).`;
}

/** Best human-readable message for any thrown value. */
export function errorMessage(error: unknown, fallback = "Something went wrong."): string {
  if (error instanceof ApiError) {
    if (error.code === "rate_limited") return rateLimitMessage(error.retryAfterSeconds);
    return error.message || fallback;
  }
  if (error instanceof Error && error.message) return error.message;
  return fallback;
}

export function rateLimitMessage(retryAfterSeconds: number | null): string {
  if (!retryAfterSeconds) return "Too many attempts. Please wait a moment and try again.";
  if (retryAfterSeconds < 60) {
    return `Too many attempts. Try again in ${retryAfterSeconds} second${retryAfterSeconds === 1 ? "" : "s"}.`;
  }
  const minutes = Math.ceil(retryAfterSeconds / 60);
  return `Too many attempts. Try again in ${minutes} minute${minutes === 1 ? "" : "s"}.`;
}
