/** BCP 47 language helpers for the editor and browsing. */

export const SPECIAL_LANGUAGES: Record<string, string> = {
  zxx: "Instrumental",
  und: "Unknown",
  mul: "Mixed languages",
};

/** Offered as one-click suggestions in the editor. */
export const COMMON_LANGUAGES = ["en", "es", "fr", "de", "it", "pt", "ja", "ko", "zh", "zxx"] as const;

const CODE = /^[A-Za-z]{2,3}(-[A-Za-z0-9]{2,8})*$/;

export function isLanguageCode(value: string): boolean {
  return CODE.test(value.trim());
}

/** "PT-br" → "pt-BR", "zh_hant" → "zh-Hant": lower-case language, title-case script, upper-case region. */
export function normalizeLanguageCode(value: string): string | null {
  const raw = value.trim().replace(/_/g, "-");
  if (!isLanguageCode(raw)) return null;
  const [base, ...rest] = raw.split("-");
  const parts = rest.map((part) => {
    if (part.length === 4 && /^[A-Za-z]+$/.test(part)) return part[0].toUpperCase() + part.slice(1).toLowerCase();
    if (part.length === 2 && /^[A-Za-z]+$/.test(part)) return part.toUpperCase();
    return part.toLowerCase();
  });
  return [base.toLowerCase(), ...parts].join("-");
}

let displayNames: Intl.DisplayNames | null | undefined;

function names(): Intl.DisplayNames | null {
  if (displayNames === undefined) {
    try {
      displayNames = new Intl.DisplayNames(["en"], { type: "language", fallback: "none" });
    } catch {
      displayNames = null;
    }
  }
  return displayNames;
}

/** A readable name: "Japanese", "Portuguese (Brazil)", "Instrumental"; the code itself when unknown. */
export function languageLabel(code: string): string {
  const normalized = normalizeLanguageCode(code) ?? code;
  const special = SPECIAL_LANGUAGES[normalized.toLowerCase()];
  if (special) return special;
  try {
    const name = names()?.of(normalized);
    if (name && name.toLowerCase() !== normalized.toLowerCase()) return name;
  } catch {
    // Invalid tags throw a RangeError; fall back to the code.
  }
  return normalized;
}

/** "und" (no language) can't be browsed: the API has no filter for it. */
export function languageHasFilter(code: string): boolean {
  return code.toLowerCase() !== "und" && isLanguageCode(code);
}

export const LANGUAGE_STATUS: Record<string, string> = {
  known: "From tags",
  inferred: "Inferred",
  user: "Edited",
};

/** Where a language came from, in words ("From tags", "Inferred from MusicBrainz"). */
export function languageOrigin(value: { status: string; source: string }): string {
  if (value.source === "user") return "Edited";
  if (value.status === "inferred") {
    const from: Record<string, string> = { musicbrainz: "MusicBrainz", title: "the title", rules: "the genre" };
    return from[value.source] ? `Inferred from ${from[value.source]}` : "Inferred";
  }
  return LANGUAGE_STATUS[value.status] ?? value.status;
}
