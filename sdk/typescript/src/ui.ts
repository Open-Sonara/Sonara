/** Declarative interface blocks: the only content Sonara shows for modules (no HTML, no script). */

export type Block =
  | { type: "heading"; text: string }
  | { type: "text"; text: string }
  | { type: "stats"; items: { type: "stat"; label: string; value: string; hint?: string }[] }
  | { type: "list"; items: ListItem[] }
  | { type: "table"; columns: string[]; rows: string[][] }
  | { type: "tracks"; track_ids: string[] }
  | { type: "badge"; text: string; tone: Tone }
  | { type: "link"; text: string; href: string }
  | { type: "button"; text: string; action: string }
  | { type: "divider" };

export type Tone = "neutral" | "good" | "warning" | "bad";

export interface ListItem {
  title: string;
  subtitle?: string;
  href?: string;
  track_id?: string;
  badge?: string;
}

export interface Page {
  title?: string;
  blocks: Block[];
  refresh_s?: number;
}

export interface ActionResult {
  message: string;
  blocks: Block[];
}

export function page(title: string | null, blocks: Block[], refreshS?: number): Page {
  const out: Page = { blocks };
  if (title) out.title = title;
  if (refreshS) out.refresh_s = refreshS;
  return out;
}

export const heading = (text: string): Block => ({ type: "heading", text: text.slice(0, 120) });
export const text = (value: string): Block => ({ type: "text", text: value.slice(0, 2000) });

/** `stats(["Files", "42"], ["Errors", "0", "since noon"])` */
export function stats(...items: [string, string, string?][]): Block {
  return {
    type: "stats",
    items: items.slice(0, 8).map(([label, value, hint]) => ({
      type: "stat" as const,
      label: label.slice(0, 60),
      value: value.slice(0, 40),
      ...(hint ? { hint: hint.slice(0, 120) } : {}),
    })),
  };
}

export const list = (...items: ListItem[]): Block => ({ type: "list", items: items.slice(0, 50) });

export function item(title: string, subtitle?: string, extra: Omit<ListItem, "title" | "subtitle"> = {}): ListItem {
  const out: ListItem = { title: title.slice(0, 120) };
  if (subtitle !== undefined) out.subtitle = subtitle;
  for (const [key, value] of Object.entries(extra)) if (value !== undefined) (out as unknown as Record<string, string>)[key] = value;
  return out;
}

export const table = (columns: string[], rows: string[][]): Block => ({
  type: "table",
  columns: columns.slice(0, 8),
  rows: rows.slice(0, 100).map((row) => row.slice(0, 8).map((cell) => String(cell).slice(0, 200))),
});

export const tracks = (...trackIds: string[]): Block => ({ type: "tracks", track_ids: trackIds.slice(0, 100) });
export const badge = (value: string, tone: Tone = "neutral"): Block => ({ type: "badge", text: value.slice(0, 30), tone });

export function link(value: string, href: string): Block {
  if (!(href.startsWith("https://") || href.startsWith("/"))) throw new Error("links must be https:// addresses or Sonara paths");
  return { type: "link", text: value.slice(0, 120), href };
}

export const button = (value: string, action: string): Block => ({ type: "button", text: value.slice(0, 60), action });
export const divider = (): Block => ({ type: "divider" });

/** An action's answer. */
export const result = (message: string, ...blocks: Block[]): ActionResult => ({ message: message.slice(0, 300), blocks });
