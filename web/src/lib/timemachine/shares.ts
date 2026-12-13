/**
 * Sonara Time Machine (Phase 41), W3: sharing with people on this server (`/timemachine/shares`,
 * `/timemachine/shared-with-me`). A share is a frozen snapshot of one subject (a soundtrack snapshot, On This Day, an
 * era, a memory, a comparison, an artist journey, a historical Rewind) made for a person or everyone with a role. The
 * preview (`POST /timemachine/shares/preview`) is exactly what is stored, so the dialog shows it before anything is
 * sent. Redaction switches are true (left out) unless the person turns one off. There are no public links: recipients
 * open shares here, signed in, through their own library restrictions. Sharing is hidden while the server's
 * `allow_sharing` is off (`GET /timemachine/shares` says so) and for demo guests (`public_sharing`).
 * Not desktop-synced; no `next/*` imports.
 */
import { api } from "@/lib/api/client";
import { isApiError } from "@/lib/api/errors";
import type { ISODateTime, UUID } from "@/lib/api/types";
import { timeMachineKeys } from "./realtime";

export type ShareSubjectKind = "mix_snapshot" | "on_this_day" | "era" | "memory" | "comparison" | "artist_journey" | "rewind";
export type Redaction = "exact_timestamps" | "notes" | "chapter_names" | "source_names" | "device_labels" | "durations";
export type Redactions = Record<Redaction, boolean>;

export const REDACTIONS: readonly Redaction[] = ["exact_timestamps", "notes", "chapter_names", "source_names", "device_labels", "durations"];

/** Every switch on: what the server does when none is sent. */
export const ALL_REDACTED: Redactions = { exact_timestamps: true, notes: true, chapter_names: true, source_names: true, device_labels: true, durations: true };

/** What each switch leaves out, as the dialog's checkboxes say it ("Leave out: Exact dates and times"). */
export const REDACTION_LABELS: Record<Redaction, { label: string; description: string }> = {
  exact_timestamps: { label: "Exact dates and times", description: "They see the month instead of the day and time." },
  notes: { label: "Your notes, descriptions and tags", description: "What you wrote yourself stays with you." },
  chapter_names: { label: "Life chapter names", description: "Chapters read “A life chapter”." },
  source_names: { label: "Names of imported sources", description: "They see that plays were imported, not where from." },
  device_labels: { label: "Device names", description: "Which device played what stays with you." },
  durations: { label: "Listening times and track lengths", description: "Counts of plays stay; minutes and lengths go." },
};

/** The switches that change something for a subject (the others stay on). */
export const SUBJECT_REDACTIONS: Record<ShareSubjectKind, readonly Redaction[]> = {
  memory: ["exact_timestamps", "notes", "chapter_names", "durations"],
  era: ["exact_timestamps", "notes", "durations"],
  comparison: ["exact_timestamps", "chapter_names", "durations", "source_names"],
  mix_snapshot: ["exact_timestamps", "chapter_names", "durations", "source_names", "device_labels"],
  on_this_day: ["exact_timestamps", "durations", "source_names", "device_labels"],
  artist_journey: ["exact_timestamps", "durations"],
  rewind: ["exact_timestamps", "chapter_names", "durations", "source_names"],
};

/** What a subject is, in words ("Memory"). */
export const SUBJECT_LABELS: Record<ShareSubjectKind, string> = {
  mix_snapshot: "Soundtrack",
  on_this_day: "On This Day",
  era: "Listening era",
  memory: "Memory",
  comparison: "Taste comparison",
  artist_journey: "Artist journey",
  rewind: "Historical Rewind",
};

export function subjectLabel(kind: string): string {
  return (SUBJECT_LABELS as Record<string, string>)[kind] ?? "Shared from Time Machine";
}

export type ShareRecipientInput = { user_id: UUID } | { role: string };

export interface ShareRecipient {
  kind: "user" | "role";
  user_id: UUID | null;
  role: string | null;
  name: string | null;
}

/** A share as its owner sees it. */
export interface Share {
  id: UUID;
  subject_kind: ShareSubjectKind;
  subject_id: UUID | null;
  title: string;
  recipient: ShareRecipient;
  redactions: Redactions;
  created_at: ISODateTime;
  revoked_at: ISODateTime | null;
  active: boolean;
  /** On `GET /timemachine/shares/{id}` (null once revoked). */
  snapshot?: Snapshot | null;
}

export type Snapshot = Record<string, unknown> & { kind?: string };

export interface SharePreview {
  subject_kind: ShareSubjectKind;
  subject_id: UUID | null;
  title: string;
  redactions: Redactions;
  snapshot: Snapshot;
  bytes: number;
}

export interface SharePage {
  items: Share[];
  next_cursor: string | null;
  /** Whether this server allows sharing now. */
  allow_sharing: boolean;
}

/** A share someone made with you. */
export interface SharedItem {
  id: UUID;
  subject_kind: string;
  title: string;
  owner: { id: UUID; name: string | null };
  created_at: ISODateTime;
}

export interface SharedView extends SharedItem {
  redactions: Partial<Redactions>;
  snapshot: Snapshot;
  /** How many recordings, albums or artists your own restrictions hide in it. */
  hidden: number;
}

export interface ShareSubject {
  kind: ShareSubjectKind;
  /** None for today's On This Day. */
  id: UUID | null;
}

const BASE = "/timemachine";

export const shareKeys = {
  all: [...timeMachineKeys.all, "shares"] as const,
  allowed: [...timeMachineKeys.all, "shares", "allowed"] as const,
  mine: (subject: ShareSubject) => [...timeMachineKeys.all, "shares", "mine", subject.kind, subject.id ?? ""] as const,
  preview: (subject: ShareSubject, redactions: Redactions, title: string) =>
    [...timeMachineKeys.all, "shares", "preview", subject.kind, subject.id ?? "", REDACTIONS.map((r) => (redactions[r] ? 1 : 0)).join(""), title] as const,
  received: [...timeMachineKeys.all, "shared-with-me"] as const,
  receivedOne: (id: string) => [...timeMachineKeys.all, "shared-with-me", id] as const,
};

function subjectBody(subject: ShareSubject, redactions: Redactions, title: string | null) {
  return { subject_kind: subject.kind, ...(subject.id ? { subject_id: subject.id } : {}), redactions, ...(title?.trim() ? { title: title.trim() } : {}) };
}

export const sharesApi = {
  preview: (subject: ShareSubject, redactions: Redactions, title: string | null = null) =>
    api.post<SharePreview>(`${BASE}/shares/preview`, subjectBody(subject, redactions, title)),
  create: (subject: ShareSubject, redactions: Redactions, recipients: ShareRecipientInput[], title: string | null = null) =>
    api.post<{ items: Share[] }>(`${BASE}/shares`, { ...subjectBody(subject, redactions, title), recipients }),
  list: (filters: { subject?: ShareSubject | null; active?: boolean; limit?: number; cursor?: string | null } = {}) =>
    api.get<SharePage>(`${BASE}/shares`, {
      query: {
        subject_kind: filters.subject?.kind,
        subject_id: filters.subject?.id ?? undefined,
        active: filters.active,
        limit: filters.limit,
        cursor: filters.cursor ?? undefined,
      },
    }),
  get: (id: UUID) => api.get<Share>(`${BASE}/shares/${id}`),
  revoke: (id: UUID) => api.delete<void>(`${BASE}/shares/${id}`),
  received: (cursor: string | null = null, limit = 50) =>
    api.get<{ items: SharedItem[]; next_cursor: string | null }>(`${BASE}/shared-with-me`, { query: { limit, cursor: cursor ?? undefined } }),
  receivedOne: (id: UUID) => api.get<SharedView>(`${BASE}/shared-with-me/${id}`),
};

/** True for the server refusing because sharing is turned off (`403`, `details.reason: "sharing_off"`). */
export function isSharingOff(error: unknown): boolean {
  return isApiError(error) && error.status === 403 && error.details?.reason === "sharing_off";
}

/** The switches to send for a subject: the person's choices for the switches that matter, every other one on. */
export function subjectRedactions(kind: ShareSubjectKind, chosen: Partial<Redactions>): Redactions {
  const out = { ...ALL_REDACTED };
  for (const r of SUBJECT_REDACTIONS[kind]) if (typeof chosen[r] === "boolean") out[r] = chosen[r] as boolean;
  return out;
}

/** Who a share went to, in words ("Alex", "Everyone with the role User"). */
export function recipientText(recipient: ShareRecipient, roleName: (code: string) => string): string {
  if (recipient.kind === "role") return `Everyone with the role ${recipient.name || roleName(recipient.role ?? "")}`;
  return recipient.name || "A person on this server";
}

/** The size of a snapshot in words ("12 KB"). */
export function bytesText(bytes: number): string {
  if (bytes < 1024) return `${bytes.toLocaleString("en-US")} bytes`;
  if (bytes < 1024 * 1024) return `${Math.ceil(bytes / 1024).toLocaleString("en-US")} KB`;
  return `${(bytes / 1024 / 1024).toFixed(1)} MB`;
}

export const MAX_RECIPIENTS = 20;
