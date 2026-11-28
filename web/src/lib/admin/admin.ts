import type { UserRestrictions } from "@/lib/api/types";

export const NO_RESTRICTIONS: UserRestrictions = { hide_explicit: false, library_root_ids: [] };

/** True when either rule limits what the user can see. */
export function isRestricted(r: UserRestrictions | null | undefined): boolean {
  return Boolean(r && (r.hide_explicit || r.library_root_ids.length > 0));
}

/** The restrictions to save from the form: chosen folders that still exist, in the server's root order. */
export function restrictionsFromForm(hideExplicit: boolean, chosenRootIds: string[], knownRootIds: string[]): UserRestrictions {
  const chosen = new Set(chosenRootIds);
  return { hide_explicit: hideExplicit, library_root_ids: knownRootIds.filter((id) => chosen.has(id)) };
}

export function restrictionsEqual(a: UserRestrictions | null | undefined, b: UserRestrictions | null | undefined): boolean {
  const x = a ?? NO_RESTRICTIONS;
  const y = b ?? NO_RESTRICTIONS;
  return x.hide_explicit === y.hide_explicit && [...x.library_root_ids].sort().join(",") === [...y.library_root_ids].sort().join(",");
}

/** "Explicit tracks hidden · 2 folders" for the users list. */
export function restrictionsSummary(r: UserRestrictions | null | undefined, rootNames: Record<string, string> = {}): string {
  if (!isRestricted(r)) return "";
  const parts: string[] = [];
  if (r!.hide_explicit) parts.push("explicit tracks hidden");
  if (r!.library_root_ids.length > 0) {
    const names = r!.library_root_ids.map((id) => rootNames[id]).filter(Boolean);
    parts.push(names.length === r!.library_root_ids.length && names.length <= 2 ? `only ${names.join(" and ")}` : `${r!.library_root_ids.length} folder${r!.library_root_ids.length === 1 ? "" : "s"} only`);
  }
  const text = parts.join(" · ");
  return text.charAt(0).toUpperCase() + text.slice(1);
}

// ----- overview formatting --------------------------------------------------------------------------------

/** "1.2 TB", "512 MB", "0 B" (powers of 1024, one decimal under 10). */
export function formatStorage(bytes: number | null | undefined): string {
  if (!bytes || !Number.isFinite(bytes) || bytes <= 0) return "0 B";
  const units = ["B", "KB", "MB", "GB", "TB", "PB"];
  const exp = Math.min(units.length - 1, Math.floor(Math.log(bytes) / Math.log(1024)));
  const value = bytes / 1024 ** exp;
  const text = value < 10 && exp > 0 ? value.toFixed(1).replace(/\.0$/, "") : Math.round(value).toLocaleString("en-US");
  return `${text} ${units[exp]}`;
}

/** Compact counts for tiles: 950, 12,400, 1.2M. */
export function formatTileCount(n: number | null | undefined): string {
  if (n === null || n === undefined || !Number.isFinite(n)) return "—";
  if (Math.abs(n) >= 1_000_000) return `${(n / 1_000_000).toFixed(1).replace(/\.0$/, "")}M`;
  return Math.round(n).toLocaleString("en-US");
}

/** "3 of 12" with a sensible zero. */
export function ofTotal(part: number, total: number): string {
  return `${formatTileCount(part)} of ${formatTileCount(total)}`;
}

/** Task names like "library.scan_roots" as "Library · scan roots". */
export function taskLabel(task: string): string {
  const [area, ...rest] = task.split(".");
  const name = rest.join(".").replace(/_/g, " ");
  const head = area ? area.charAt(0).toUpperCase() + area.slice(1) : task;
  return name ? `${head} · ${name}` : head;
}
