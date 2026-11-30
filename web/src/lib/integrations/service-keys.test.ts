import { describe, expect, it } from "vitest";
import type { MusicProvider, ServiceKeyField, ServiceKeyService } from "@/lib/api/types";
import {
  SERVICE_KEYS_HREF,
  changedKeys,
  isEditable,
  isSavedSecret,
  keyFieldErrors,
  listNames,
  lowerFirst,
  providerKeysId,
  savedKeysText,
  serviceKeysHref,
  serviceKeysStatus,
} from "./service-keys";

function field(over: Partial<ServiceKeyField> & Pick<ServiceKeyField, "name">): ServiceKeyField {
  return {
    label: "Key",
    secret: false,
    required: true,
    env: `SONARA_${over.name.toUpperCase()}`,
    source: null,
    value: null,
    hint: null,
    placeholder: null,
    max_length: 100,
    error: null,
    ...over,
  };
}

const acrcloud: ServiceKeyService = {
  id: "acrcloud",
  name: "ACRCloud",
  description: "Paid recognition.",
  url: "https://console.acrcloud.com",
  configured: false,
  fields: [
    field({ name: "acrcloud_host", label: "Host", source: "settings", value: "identify-eu-west-1.acrcloud.com" }),
    field({ name: "acrcloud_access_key", label: "Access key", source: "environment", value: "from-env" }),
    field({ name: "acrcloud_access_secret", label: "Access secret", secret: true, source: "settings" }),
  ],
};

describe("service keys", () => {
  it("links to the API keys on the integrations page", () => {
    expect(SERVICE_KEYS_HREF).toBe("/settings/integrations#api-keys");
    expect(serviceKeysHref("jamendo")).toBe("/settings/integrations#service-keys-jamendo");
  });

  it("sends only what changed: typed secrets, edited keys, and null for an emptied one", () => {
    expect(changedKeys(acrcloud, {})).toEqual({});
    // The same host (spaces trimmed) isn't a change; an empty secret input isn't either (Remove is its own action).
    expect(changedKeys(acrcloud, { acrcloud_host: " identify-eu-west-1.acrcloud.com ", acrcloud_access_secret: "  " })).toEqual({});
    expect(changedKeys(acrcloud, { acrcloud_host: "identify-us-west-2.acrcloud.com" })).toEqual({ acrcloud_host: "identify-us-west-2.acrcloud.com" });
    expect(changedKeys(acrcloud, { acrcloud_host: "" })).toEqual({ acrcloud_host: null });
    expect(changedKeys(acrcloud, { acrcloud_access_secret: " s3cret " })).toEqual({ acrcloud_access_secret: "s3cret" });
    // Keys the environment sets are never sent.
    expect(changedKeys(acrcloud, { acrcloud_access_key: "other" })).toEqual({});
  });

  it("tells saved secrets and environment keys apart", () => {
    expect(isSavedSecret(acrcloud.fields[2])).toBe(true);
    expect(isSavedSecret(acrcloud.fields[0])).toBe(false);
    expect(isSavedSecret({ secret: true, source: "environment" })).toBe(false);
    expect(isEditable(acrcloud.fields[1])).toBe(false);
    expect(isEditable(acrcloud.fields[0])).toBe(true);
  });

  it("says what was saved or removed", () => {
    const audd = { name: "AudD", fields: [field({ name: "audd_api_token", label: "API token", secret: true })] };
    expect(savedKeysText(audd, { audd_api_token: "x" })).toBe("AudD API token saved");
    expect(savedKeysText(audd, { audd_api_token: null })).toBe("AudD API token removed");
    expect(savedKeysText(acrcloud, { acrcloud_host: "h", acrcloud_access_secret: "s" })).toBe("ACRCloud keys saved");
    expect(savedKeysText(acrcloud, { acrcloud_access_secret: null })).toBe("ACRCloud access secret removed");
  });

  it("says whether a service is set up, and that keys nobody requires are optional", () => {
    expect(serviceKeysStatus({ configured: true, fields: acrcloud.fields })).toEqual({ text: "Set up", tone: "good" });
    expect(serviceKeysStatus({ configured: false, fields: acrcloud.fields })).toEqual({ text: "Not set up", tone: "neutral" });
    expect(serviceKeysStatus({ configured: false, fields: [field({ name: "musicbrainz_contact", required: false })] }).text).toBe("Optional");
  });

  it("knows which music services wait for keys", () => {
    const provider = (over: Partial<MusicProvider>) => ({ id: "x", available: true, capabilities: [] as string[], requires: null as string | null, ...over });
    expect(providerKeysId(provider({ id: "jamendo", available: false, capabilities: ["track_search"] }))).toBe("jamendo");
    expect(providerKeysId(provider({ id: "tidal", available: false, capabilities: ["track_search"] }))).toBe("tidal");
    expect(providerKeysId(provider({ id: "tidal", available: true, capabilities: ["track_search"] }))).toBeNull();
    // SoundCloud without app credentials still describes single tracks: "Limited".
    const limited = provider({ id: "soundcloud", capabilities: ["artwork", "catalog_metadata"], requires: "For search, playlists and downloads: app credentials" });
    expect(providerKeysId(limited)).toBe("soundcloud");
    // With its credentials SoundCloud searches; its `requires` stays the same.
    expect(providerKeysId({ ...limited, capabilities: ["artwork", "catalog_metadata", "track_search"] })).toBeNull();
    expect(providerKeysId({ ...limited, requires: null })).toBeNull();
    expect(providerKeysId(provider({ id: "deezer", available: false, capabilities: ["track_search"] }))).toBeNull();
  });

  it("puts the server's field errors on the fields, as sentences", () => {
    expect(keyFieldErrors({ "values.acrcloud_host": "a host name like identify-eu-west-1.acrcloud.com" })).toEqual({
      acrcloud_host: "A host name like identify-eu-west-1.acrcloud.com",
    });
  });

  it("writes labels and names into sentences", () => {
    expect(lowerFirst("Client secret")).toBe("client secret");
    expect(lowerFirst("API token")).toBe("API token");
    expect(lowerFirst("TIDAL")).toBe("TIDAL");
    expect(listNames(["A"])).toBe("A");
    expect(listNames(["A", "B"])).toBe("A and B");
    expect(listNames(["A", "B", "C"])).toBe("A, B and C");
    expect(listNames([])).toBe("");
  });
});
