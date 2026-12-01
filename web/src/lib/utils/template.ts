/** Organization template helpers (LibrarySettings.organization_template). */

export const TEMPLATE_PLACEHOLDERS = [
  "artist",
  "album_artist",
  "album",
  "year",
  "disc",
  "track",
  "disc_track",
  "genre",
  "title",
  "recording_id",
  "version_type",
  "original_artist",
  "original_title",
  "performing_artist",
  "remix_artist",
  "editor",
  "composition_id",
] as const;

export type TemplatePlaceholder = (typeof TEMPLATE_PLACEHOLDERS)[number];

export const TEMPLATE_PLACEHOLDER_HELP: Record<TemplatePlaceholder, string> = {
  artist: "Track artist",
  album_artist: "Album artist (falls back to the track artist)",
  album: "Album title",
  year: "Release year",
  disc: "Disc number",
  track: "Track number, zero-padded",
  disc_track: "Track number, prefixed with the disc on multi-disc releases",
  genre: "Primary genre",
  title: "Track title (required)",
  recording_id: "MusicBrainz recording ID",
  version_type: "Version type, like Nightcore or Live (empty for originals, so a {version_type}/ folder disappears)",
  original_artist: "The original artist of a cover or edit (from its song, or the recording it was made from)",
  original_title: "The original song title of a cover or edit",
  performing_artist: "Who performs this recording (for a nightcore or sped-up edit, the original performers)",
  remix_artist: "The remixer",
  editor: "Who made the edit (nightcore, sped up…)",
  composition_id: "The song’s MusicBrainz work id (else Sonara’s song id), shared by every version with a confirmed link",
};

export interface TemplateSample {
  artist: string;
  album_artist: string;
  album: string;
  year: string;
  disc: string;
  track: string;
  disc_track: string;
  genre: string;
  title: string;
  recording_id: string;
  version_type: string;
  original_artist: string;
  original_title: string;
  performing_artist: string;
  remix_artist: string;
  editor: string;
  composition_id: string;
  extension: string;
}

export const DEFAULT_TEMPLATE_SAMPLE: TemplateSample = {
  artist: "Artist",
  album_artist: "Artist",
  album: "Album",
  year: "2024",
  disc: "1",
  track: "01",
  disc_track: "01",
  genre: "Electronic",
  title: "Title",
  recording_id: "8f3471b5-7e6a-48da-86a9-c1c07a0f47ae",
  version_type: "",
  original_artist: "",
  original_title: "",
  performing_artist: "Artist",
  remix_artist: "",
  editor: "",
  composition_id: "0b9e6f52-2c55-4c1e-9d0a-5d1f4a7c2e10",
  extension: "flac",
};

/** A sample version (a nightcore edit) for previewing the templates of version types. */
export const VERSION_TEMPLATE_SAMPLE: TemplateSample = {
  ...DEFAULT_TEMPLATE_SAMPLE,
  artist: "Edit Channel",
  title: "Title (Nightcore)",
  version_type: "Nightcore",
  original_artist: "Original Artist",
  original_title: "Title",
  performing_artist: "Original Artist",
  editor: "Edit Channel",
};

const PLACEHOLDER_RE = /\{([^{}]*)\}/g;

export function validateOrganizationTemplate(template: string): string | null {
  const value = template.trim();
  if (!value) return "Enter a template.";
  if (/^([\\/]|[a-z]:)/i.test(value)) return "Use a relative path; absolute paths are not allowed.";
  if (value.split(/[\\/]/).some((segment) => segment === ".." || segment === ".")) {
    return "Path segments “..” and “.” are not allowed.";
  }
  if (value.includes("..")) return "“..” is not allowed in the template.";
  const stripped = value.replace(PLACEHOLDER_RE, "");
  if (stripped.includes("{") || stripped.includes("}")) return "Check the braces: every { needs a matching }.";
  const unknown = new Set<string>();
  for (const match of value.matchAll(PLACEHOLDER_RE)) {
    const name = match[1];
    if (!(TEMPLATE_PLACEHOLDERS as readonly string[]).includes(name)) unknown.add(name);
  }
  if (unknown.size > 0) {
    return `Unknown placeholder${unknown.size > 1 ? "s" : ""}: ${[...unknown].map((n) => `{${n}}`).join(", ")}.`;
  }
  if (!value.includes("{title}")) return "The template must include {title}.";
  return null;
}

/** Renders an example path, e.g. `Artist/Album/01 - Title.flac`. */
export function renderTemplatePreview(template: string, sample: TemplateSample = DEFAULT_TEMPLATE_SAMPLE): string {
  const body = template.trim().replace(PLACEHOLDER_RE, (whole, name: string) => {
    if ((TEMPLATE_PLACEHOLDERS as readonly string[]).includes(name)) {
      return sample[name as TemplatePlaceholder];
    }
    return whole;
  });
  const normalized = body.replace(/\\/g, "/").replace(/\/{2,}/g, "/").replace(/^\//, "");
  return normalized ? `${normalized}.${sample.extension}` : "";
}
