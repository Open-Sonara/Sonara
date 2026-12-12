/**
 * Sonara Vault (Phase 40): saving text the server answered as a file in the browser (an exported policy, the recovery
 * kit). Nothing is kept: the object URL is revoked right after the download starts.
 * Not desktop-synced; no `next/*` imports.
 */

/** A safe file name from a title: "Nightly backups" → "nightly-backups". */
export function fileSlug(name: string, fallback = "policy"): string {
  const slug = name
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, "-")
    .replace(/^-+|-+$/g, "")
    .slice(0, 80);
  return slug || fallback;
}

export function saveTextFile(filename: string, text: string, type = "text/plain"): void {
  const url = URL.createObjectURL(new Blob([text], { type }));
  const link = document.createElement("a");
  link.href = url;
  link.download = filename;
  document.body.appendChild(link);
  link.click();
  link.remove();
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
}

/** The policy file's content from what was opened: an export (`{kind: "backup_policy", content}`) or the bare content. */
export function policyFileContent(parsed: unknown): unknown {
  if (parsed && typeof parsed === "object" && !Array.isArray(parsed)) {
    const record = parsed as Record<string, unknown>;
    if (record.kind === "backup_policy" && record.content && typeof record.content === "object") return record.content;
  }
  return parsed;
}
