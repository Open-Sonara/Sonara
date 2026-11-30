import type { FieldErrors } from "@/lib/utils/validation";
import type { MusicProvider, ServiceKeyField, ServiceKeyService } from "@/lib/api/types";
import { isConfigurable, limitedNote } from "@/lib/services/services";

/** Where administrators add the API keys of other services: Settings → Integrations → API keys. */
const PAGE = "/settings/integrations";
export const SERVICE_KEYS_SECTION = "api-keys";
export const SERVICE_KEYS_HREF = `${PAGE}#${SERVICE_KEYS_SECTION}`;

/** The element id of one service's keys (`service-keys-jamendo`), also a link target on the integrations page. */
export function serviceKeysAnchor(id: string): string {
  return `service-keys-${id}`;
}

/** One service's keys on the integrations page. */
export function serviceKeysHref(id: string): string {
  return `${PAGE}#${serviceKeysAnchor(id)}`;
}

/** Music services that are "Not set up" or "Limited" only until an administrator adds their keys, by provider id. */
const PROVIDER_KEYS: Record<string, string> = { jamendo: "jamendo", soundcloud: "soundcloud", tidal: "tidal" };

/** The keys a music service waits for, when that's why it's "Not set up" or "Limited"; null otherwise. */
export function providerKeysId(provider: Pick<MusicProvider, "id" | "available" | "capabilities" | "requires">): string | null {
  const id = PROVIDER_KEYS[provider.id];
  if (!id) return null;
  return isConfigurable(provider) || limitedNote(provider) !== null ? id : null;
}

/** 422 errors from PUT /settings/service-keys (`values.acrcloud_host`) by field name, as sentences. */
export function keyFieldErrors(fields: FieldErrors): FieldErrors {
  const errors: FieldErrors = {};
  for (const [path, message] of Object.entries(fields)) errors[path.replace(/^values\./, "")] = upperFirst(message);
  return errors;
}

/** "A free client ID…" → "a free client ID…"; names and acronyms ("TIDAL", "API key", "SONARA_…") stay as they are. */
export function lowerFirst(text: string): string {
  return /^[A-Z](?:[a-z]|\s|$)/.test(text) ? text[0].toLowerCase() + text.slice(1) : text;
}

export function upperFirst(text: string): string {
  return text ? text[0].toUpperCase() + text.slice(1) : text;
}

/** Keys set by the server's environment win, and the page can't change them. */
export function isEditable(field: Pick<ServiceKeyField, "source">): boolean {
  return field.source !== "environment";
}

/** A secret saved on the page: shown as "Saved", never as its value (the server doesn't send it). */
export function isSavedSecret(field: Pick<ServiceKeyField, "secret" | "source">): boolean {
  return field.secret && field.source === "settings";
}

/** "Set up", "Not set up", or "Optional" for a service whose keys are all optional (MusicBrainz, single sign-on). */
export function serviceKeysStatus(service: Pick<ServiceKeyService, "configured" | "fields">): { text: string; tone: "good" | "neutral" } {
  if (service.configured) return { text: "Set up", tone: "good" };
  return { text: service.fields.some((f) => f.required) ? "Not set up" : "Optional", tone: "neutral" };
}

/** What a service's form holds, by field name: only fields someone typed in. */
export type KeyDraft = Record<string, string>;

/**
 * What Save sends for one service: only the fields that changed. A secret changes when something is typed (removing one
 * is its own action); any other key when its text differs from the saved value, and emptying it removes it (null).
 */
export function changedKeys(service: Pick<ServiceKeyService, "fields">, draft: KeyDraft): Record<string, string | null> {
  const values: Record<string, string | null> = {};
  for (const field of service.fields) {
    if (!isEditable(field) || !Object.hasOwn(draft, field.name)) continue;
    const text = draft[field.name].trim();
    if (field.secret) {
      if (text) values[field.name] = text;
    } else if (text !== (field.value ?? "")) {
      values[field.name] = text || null;
    }
  }
  return values;
}

/** "AudD API token saved", "TIDAL client secret removed", "ACRCloud keys saved". */
export function savedKeysText(service: Pick<ServiceKeyService, "name" | "fields">, values: Record<string, string | null>): string {
  const names = Object.keys(values);
  const verb = names.length > 0 && names.every((n) => values[n] === null) ? "removed" : "saved";
  const field = names.length === 1 ? service.fields.find((f) => f.name === names[0]) : undefined;
  return field ? `${service.name} ${lowerFirst(field.label)} ${verb}` : `${service.name} keys ${verb}`;
}

/** "SONARA_A", "SONARA_A and SONARA_B", "SONARA_A, SONARA_B and SONARA_C". */
export function listNames(names: string[]): string {
  return names.length <= 1 ? (names[0] ?? "") : `${names.slice(0, -1).join(", ")} and ${names[names.length - 1]}`;
}
