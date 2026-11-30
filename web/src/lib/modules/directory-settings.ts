/** Where the module directories are, set by administrators in Settings → Modules → Directory (`/modules/directories`). */
import { api } from "@/lib/api/client";

export type DirectoryKind = "registry" | "official" | "community";
export type DirectoryField = "url" | "public_key" | "official_public_key";

export interface DirectorySetting {
  kind: DirectoryKind;
  title: string;
  /** "settings": set on this page, replacing the environment variables; "environment": follows them. */
  source: "settings" | "environment";
  url: string | null;
  public_key: string | null;
  /** The Sonara registry only. */
  official_public_key?: string | null;
  environment: Partial<Record<DirectoryField, string | null>>;
  env: Partial<Record<DirectoryField, string>>;
  problems: Partial<Record<DirectoryField, string>>;
}

export interface DirectorySettings {
  directories: DirectorySetting[];
  project_registry: { url: string; public_key: string; official_public_key: string };
}

export type DirectoryDraft = Partial<Record<DirectoryField, string>>;

export const directorySettingsKey = ["modules", "directories"] as const;

export const directorySettingsApi = {
  get: () => api.get<DirectorySettings>("/modules/directories"),
  save: (kind: DirectoryKind, body: DirectoryDraft) => api.put<DirectorySettings>(`/modules/directories/${kind}`, body),
  reset: (kind: DirectoryKind) => api.delete<DirectorySettings>(`/modules/directories/${kind}`),
};

/** The settings a directory has, in the order the form shows them. */
export function fieldsOf(kind: DirectoryKind): DirectoryField[] {
  return kind === "registry" ? ["url", "public_key", "official_public_key"] : ["url", "public_key"];
}

export const FIELD_LABELS: Record<DirectoryField, string> = {
  url: "Address",
  public_key: "Signing key",
  official_public_key: "Official signing key",
};

export const FIELD_HINTS: Record<DirectoryField, string> = {
  url: "The address of its registry.json. Empty turns the directory off.",
  public_key: "The Ed25519 public key its index is signed with (base64, or a PEM block). Empty: the index isn’t checked, and nothing in it counts as official.",
  official_public_key: "Entries signed with this key count as Official. Without it, nothing in the registry does.",
};

/** The form's starting values: what the directory uses now. */
export function draftOf(setting: DirectorySetting): DirectoryDraft {
  return Object.fromEntries(fieldsOf(setting.kind).map((f) => [f, setting[f] ?? ""]));
}

/** What the form sends: every field of the directory, trimmed (empty means none). */
export function bodyOf(kind: DirectoryKind, draft: DirectoryDraft): DirectoryDraft {
  return Object.fromEntries(fieldsOf(kind).map((f) => [f, (draft[f] ?? "").trim()]));
}

/** A problem with a typed address, or null. The server checks keys. */
export function addressProblem(value: string | undefined): string | null {
  const text = (value ?? "").trim();
  if (!text) return null;
  let url: URL;
  try {
    url = new URL(text);
  } catch {
    return "Enter an address like https://example.org/registry.json.";
  }
  if (url.protocol !== "https:" && url.protocol !== "http:") return "The address must start with https:// (or http://).";
  if (url.username || url.password) return "Leave the user name and password out of the address.";
  return null;
}

/** A short description of what the directory uses now. */
export function summaryOf(setting: DirectorySetting): string {
  if (!setting.url) return "Off";
  const signed = setting.public_key ? "signed" : "not signed";
  return `${setting.url} (${signed})`;
}
