/**
 * Sonara Time Machine (Phase 41), W3: image cards of something shared, drawn in the browser from the redacted preview
 * (`snapshotModel`), so a card never says more than recipients see. Nothing is uploaded and there are no links: the
 * PNG is downloaded, copied or handed to the system share sheet by the person. Never the server's address, a username,
 * a path or a key; the owner's name only through what the snapshot itself says. Formats, the share sheet check and
 * the PNG conversion are the Rewind share card's (`lib/rewind/share-card.ts`).
 * Not desktop-synced; no `next/*` imports.
 */
import { SHARE_FORMATS, type ShareFormat } from "@/lib/rewind/share-card";
import type { SnapshotModel } from "./snapshots";

export interface CardContent {
  eyebrow: string;
  title: string;
  subtitle: string | null;
  /** A quote of the owner's own words (a memory's note), when they chose to include it. */
  quote: string | null;
  listTitle: string | null;
  list: string[];
  footer: string;
}

/** What a card says, from the model the preview shows (hidden rows never appear on a card). */
export function cardContent(model: SnapshotModel): CardContent {
  const listSection = model.sections.find((s) => s.rows.some((r) => !r.hidden)) ?? null;
  const list = (listSection?.rows ?? [])
    .filter((r) => !r.hidden)
    .slice(0, 8)
    .map((r) => (r.detail ? `${r.label} · ${r.detail}` : r.label));
  const quote = model.note ? model.note.replace(/\s+/g, " ").trim().slice(0, 200) : null;
  const facts = model.facts
    .slice(0, 2)
    .map((f) => `${f.label}: ${f.value}`)
    .join(" · ");
  return {
    eyebrow: model.kindLabel,
    title: model.title,
    subtitle: model.subtitle,
    quote: quote || null,
    listTitle: listSection?.title ?? null,
    list,
    footer: facts ? `Sonara Time Machine · ${facts}` : "Sonara Time Machine",
  };
}

/** The card's lines in reading order (the image's text alternative). */
export function cardStrings(c: CardContent): string[] {
  return [c.eyebrow, c.title, c.subtitle, c.quote ? `“${c.quote}”` : null, c.listTitle, ...c.list, c.footer].filter((x): x is string => Boolean(x));
}

export function cardFileName(title: string, format: ShareFormat): string {
  const slug = title.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "").slice(0, 40) || "time-machine";
  return `sonara-${slug}-${format}.png`;
}

// --- drawing ------------------------------------------------------------------------------------------------------

function fit(ctx: CanvasRenderingContext2D, text: string, maxWidth: number): string {
  if (ctx.measureText(text).width <= maxWidth) return text;
  let lo = 0;
  let hi = text.length;
  while (lo < hi) {
    const mid = Math.ceil((lo + hi) / 2);
    if (ctx.measureText(`${text.slice(0, mid)}…`).width <= maxWidth) lo = mid;
    else hi = mid - 1;
  }
  return `${text.slice(0, lo).trimEnd()}…`;
}

/** Words of `text` broken into at most `lines` lines of `maxWidth` (the last one cut with "…"). */
function wrap(ctx: CanvasRenderingContext2D, text: string, maxWidth: number, lines: number): string[] {
  const out: string[] = [];
  let current = "";
  const words = text.split(/\s+/).filter(Boolean);
  for (let i = 0; i < words.length; i++) {
    const next = current ? `${current} ${words[i]}` : words[i];
    if (ctx.measureText(next).width <= maxWidth || !current) {
      current = next;
      continue;
    }
    out.push(current);
    current = words[i];
    if (out.length === lines - 1) {
      out.push(fit(ctx, [current, ...words.slice(i + 1)].join(" "), maxWidth));
      return out;
    }
  }
  if (current) out.push(fit(ctx, current, maxWidth));
  return out.slice(0, lines);
}

/** Draws the card on a dark ground in the person's accent colour and the app's font. */
export function drawCard(canvas: HTMLCanvasElement, c: CardContent, format: ShareFormat, style: { accent: string; fontFamily: string }): void {
  const { width: W, height: H } = SHARE_FORMATS[format];
  canvas.width = W;
  canvas.height = H;
  const ctx = canvas.getContext("2d");
  if (!ctx) return;
  ctx.fillStyle = "#ff7a45";
  ctx.fillStyle = style.accent;
  const accent = String(ctx.fillStyle);
  const font = (weight: number, size: number) => `${weight} ${size}px ${style.fontFamily || "ui-sans-serif, system-ui, sans-serif"}`;
  const put = (value: string, x: number, y: number, o: { size: number; weight?: number; color?: string; max: number; upper?: boolean }) => {
    ctx.font = font(o.weight ?? 500, o.size);
    ctx.fillStyle = o.color ?? "#f4f6f8";
    ctx.fillText(fit(ctx, o.upper ? value.toUpperCase() : value, o.max), x, y);
  };

  ctx.fillStyle = "#0e1014";
  ctx.fillRect(0, 0, W, H);
  const glow = ctx.createRadialGradient(W * 0.15, H, 40, W * 0.15, H, Math.max(W, H) * 0.8);
  glow.addColorStop(0, accent);
  glow.addColorStop(1, "rgba(14,16,20,0)");
  ctx.globalAlpha = 0.35;
  ctx.fillStyle = glow;
  ctx.fillRect(0, 0, W, H);
  ctx.globalAlpha = 1;

  const wide = format === "wide";
  const story = format === "story";
  const pad = wide ? 56 : 88;
  const inner = W - pad * 2;
  ctx.fillStyle = accent;
  ctx.beginPath();
  ctx.arc(pad + 16, pad + 16, 16, 0, Math.PI * 2);
  ctx.fill();
  ctx.textBaseline = "middle";
  put("Sonara", pad + 46, pad + 18, { size: 36, weight: 700, max: 400 });
  ctx.textBaseline = "alphabetic";

  const scale = wide ? 0.62 : story ? 1.15 : 1;
  let y = pad + (wide ? 110 : story ? 260 : 170);
  put(c.eyebrow, pad, y, { size: Math.round(30 * scale), weight: 600, color: "#a9b1bc", max: inner, upper: true });
  y += Math.round(92 * scale);
  ctx.font = font(800, Math.round(76 * scale));
  ctx.fillStyle = "#f4f6f8";
  for (const line of wrap(ctx, c.title, inner, wide ? 1 : 2)) {
    ctx.fillText(line, pad, y);
    y += Math.round(86 * scale);
  }
  if (c.subtitle) {
    put(c.subtitle, pad, y - Math.round(20 * scale), { size: Math.round(36 * scale), color: accent, weight: 600, max: inner });
    y += Math.round(50 * scale);
  }
  if (c.quote && !wide) {
    y += Math.round(30 * scale);
    ctx.font = font(500, Math.round(34 * scale));
    ctx.fillStyle = "#e8ecf1";
    for (const line of wrap(ctx, `“${c.quote}”`, inner, story ? 5 : 3)) {
      ctx.fillText(line, pad, y);
      y += Math.round(48 * scale);
    }
  }
  const room = H - pad - 80;
  if (c.listTitle && c.list.length) {
    y += Math.round(44 * scale);
    if (y < room) put(c.listTitle, pad, y, { size: Math.round(26 * scale), weight: 600, color: "#a9b1bc", max: inner, upper: true });
    for (const line of c.list) {
      y += Math.round(52 * scale);
      if (y > room) break;
      put(line, pad, y, { size: Math.round(32 * scale), color: "#e8ecf1", max: inner });
    }
  }
  put(c.footer, pad, H - pad, { size: wide ? 22 : 28, color: "#a9b1bc", max: inner });
}
