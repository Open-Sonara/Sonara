import type { RewindCard, RewindKind, RewindReport } from "@/lib/api/types";
import { artworkSrc, plural } from "./rewind";

/**
 * Rewind share cards: only the listener's own figures, names and artwork, plus the Sonara wordmark.
 * Never the server's address, usernames, file paths or keys. The display name appears only when the
 * listener asks for it. Artwork is loaded from a same-origin relative URL so the canvas stays exportable,
 * and no URL is ever drawn.
 */

export type ShareFormat = "story" | "square" | "wide";

export const SHARE_FORMATS: Record<ShareFormat, { width: number; height: number; label: string; hint: string }> = {
  story: { width: 1080, height: 1920, label: "Story", hint: "1080 × 1920, for Instagram and other stories" },
  square: { width: 1080, height: 1080, label: "Square", hint: "1080 × 1080, for posts" },
  wide: { width: 1200, height: 630, label: "Wide", hint: "1200 × 630, for Discord, social links and websites" },
};

export interface ShareContent {
  wordmark: "Sonara";
  eyebrow: string;
  title: string;
  owner: string;
  headline: { value: string; label: string };
  topArtist: string | null;
  listTitle: string;
  list: string[];
  footer: string;
  artworkUrl: string | null;
}

function card<T extends RewindCard["type"]>(report: Pick<RewindReport, "cards">, type: T): Extract<RewindCard, { type: T }> | undefined {
  return report.cards.find((c) => c.type === type) as Extract<RewindCard, { type: T }> | undefined;
}

function ownerText(kind: RewindKind, name: string | null, about: string | null): string {
  const who = name ? `${name}’s` : "My";
  if (about) {
    const span = { year: "year", month: "month", quarter: "quarter", week: "week" }[kind as string];
    return span ? `${who} ${span} with ${about}` : kind === "lifetime" ? `${who} time with ${about}` : `${who} music`;
  }
  switch (kind) {
    case "year":
      return `${who} year in music`;
    case "month":
      return `${who} month in music`;
    case "quarter":
      return `${who} quarter in music`;
    case "week":
      return `${who} week in music`;
    case "lifetime":
      return `${who} music, all time`;
    default:
      return `${who} music`;
  }
}

export function composeShare(report: Pick<RewindReport, "kind" | "cards" | "totals" | "personality" | "scope">, opts: { periodTitle: string; displayName?: string | null }): ShareContent {
  const name = opts.displayName?.trim() || null;
  const scope = report.scope ?? null;
  const ofArtist = scope?.kind === "artist";
  const listening = card(report, "listening_time");
  const minutes = listening ? listening.minutes : Math.floor(report.totals.listening_ms / 60_000);
  const topTrack = card(report, "top_track");
  const topArtist = card(report, "top_artist");
  const topAlbum = card(report, "top_album");
  const streak = card(report, "longest_streak");
  const tracks = topTrack ? [{ track: topTrack.track, plays: topTrack.plays }, ...topTrack.runners_up] : [];
  const art = (ofArtist ? scope.artwork_id : null) ?? topAlbum?.album.artwork_id ?? topTrack?.track?.artwork_id ?? topArtist?.artist.artwork_id ?? null;
  const footer = [
    plural(report.totals.plays, "play"),
    ofArtist ? plural(report.totals.tracks, "track") : plural(report.totals.artists, "artist"),
    report.personality ? report.personality.name : streak ? `${streak.days}-day streak` : null,
  ].filter((p): p is string => Boolean(p));
  return {
    wordmark: "Sonara",
    eyebrow: "Rewind",
    title: opts.periodTitle,
    owner: ownerText(report.kind, name, scope?.name ?? null),
    headline: { value: minutes.toLocaleString("en-US"), label: minutes === 1 ? "minute listened" : "minutes listened" },
    topArtist: topArtist?.artist.name ?? null,
    listTitle: "Top tracks",
    list: tracks
      .filter((t) => t.track)
      .slice(0, 5)
      .map((t, i) => `${i + 1}. ${t.track!.title}${t.track!.artists.length ? ` — ${t.track!.artists.join(", ")}` : ""}`),
    footer: footer.slice(0, 3).join(" · "),
    artworkUrl: artworkSrc(art, 512),
  };
}

/** Every string the card draws (for checks and the accessible description). */
export function shareStrings(c: ShareContent): string[] {
  return [c.wordmark, c.eyebrow, c.title, c.owner, c.headline.value, c.headline.label, ...(c.topArtist ? ["Top artist", c.topArtist] : []), ...(c.list.length ? [c.listTitle, ...c.list] : []), c.footer].filter(Boolean);
}

export function shareFileName(periodKey: string, format: ShareFormat, about?: string | null): string {
  const name = (about ?? "")
    .normalize("NFD")
    .toLowerCase()
    .replace(/\p{Diacritic}/gu, "")
    .replace(/[^0-9a-z]+/g, "-")
    .replace(/^-+|-+$/g, "")
    .slice(0, 40);
  return `sonara-rewind-${periodKey.replace("..", "-to-").replace(/[^0-9a-z-]/gi, "")}${name ? `-${name}` : ""}-${format}.png`;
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

function loadImage(url: string): Promise<HTMLImageElement | null> {
  return new Promise((resolve) => {
    const img = new Image();
    img.onload = () => resolve(img);
    img.onerror = () => resolve(null);
    img.src = url;
  });
}

interface Pen {
  ctx: CanvasRenderingContext2D;
  font: (weight: number, size: number) => string;
  accent: string;
}

function text(p: Pen, value: string, x: number, y: number, o: { size: number; weight?: number; color?: string; max: number; upper?: boolean }) {
  p.ctx.font = p.font(o.weight ?? 500, o.size);
  p.ctx.fillStyle = o.color ?? "#f4f6f8";
  p.ctx.fillText(fit(p.ctx, o.upper ? value.toUpperCase() : value, o.max), x, y);
}

function artwork(p: Pen, img: HTMLImageElement | null, x: number, y: number, size: number) {
  const { ctx } = p;
  ctx.save();
  ctx.beginPath();
  if (typeof ctx.roundRect === "function") ctx.roundRect(x, y, size, size, Math.round(size * 0.08));
  else ctx.rect(x, y, size, size);
  ctx.clip();
  if (img) ctx.drawImage(img, x, y, size, size);
  else {
    ctx.fillStyle = "#1b1f26";
    ctx.fillRect(x, y, size, size);
  }
  ctx.restore();
}

/** Draws the card in the chosen format, in the listener's accent colour and the app's font. */
export async function drawShare(canvas: HTMLCanvasElement, c: ShareContent, format: ShareFormat, style: { accent: string; fontFamily: string }): Promise<void> {
  const { width: W, height: H } = SHARE_FORMATS[format];
  canvas.width = W;
  canvas.height = H;
  const ctx = canvas.getContext("2d");
  if (!ctx) return;
  const img = c.artworkUrl ? await loadImage(c.artworkUrl) : null;
  // The accent as the canvas understands it (an unparseable value leaves Sonara orange).
  ctx.fillStyle = "#ff7a45";
  ctx.fillStyle = style.accent;
  const accent = String(ctx.fillStyle);
  const p: Pen = { ctx, accent, font: (weight, size) => `${weight} ${size}px ${style.fontFamily || "ui-sans-serif, system-ui, sans-serif"}` };

  ctx.fillStyle = "#0e1014";
  ctx.fillRect(0, 0, W, H);
  const glow = ctx.createRadialGradient(W * 0.85, 0, 40, W * 0.85, 0, Math.max(W, H) * 0.8);
  glow.addColorStop(0, accent);
  glow.addColorStop(1, "rgba(14,16,20,0)");
  ctx.globalAlpha = 0.45;
  ctx.fillStyle = glow;
  ctx.fillRect(0, 0, W, H);
  ctx.globalAlpha = 1;

  const pad = format === "wide" ? 56 : 88;
  // Wordmark
  ctx.fillStyle = accent;
  ctx.beginPath();
  ctx.arc(pad + 16, pad + 16, 16, 0, Math.PI * 2);
  ctx.fill();
  ctx.textBaseline = "middle";
  text(p, c.wordmark, pad + 46, pad + 18, { size: 36, weight: 700, max: 400 });
  ctx.textBaseline = "alphabetic";

  if (format === "wide") {
    const art = H - pad * 2 - 40;
    artwork(p, img, pad, pad + 40, art);
    const x = pad + art + 48;
    const max = W - x - pad;
    let y = pad + 80;
    text(p, c.eyebrow, x, y, { size: 26, weight: 600, color: "#a9b1bc", max, upper: true });
    y += 64;
    text(p, c.title, x, y, { size: 56, weight: 800, max });
    y += 44;
    text(p, c.owner, x, y, { size: 28, color: "#c9d0d8", max });
    y += 96;
    text(p, c.headline.value, x, y, { size: 84, weight: 800, color: accent, max });
    y += 40;
    text(p, c.headline.label, x, y, { size: 26, color: "#c9d0d8", max });
    if (c.topArtist) {
      y += 56;
      text(p, `Top artist: ${c.topArtist}`, x, y, { size: 28, weight: 600, max });
    }
    text(p, c.footer, x, H - pad, { size: 24, color: "#a9b1bc", max });
    return;
  }

  const inner = W - pad * 2;
  let y: number;
  if (format === "story") {
    const art = 640;
    artwork(p, img, (W - art) / 2, pad + 110, art);
    y = pad + 110 + art + 110;
    text(p, c.eyebrow, pad, y, { size: 36, weight: 600, color: "#a9b1bc", max: inner, upper: true });
    y += 110;
    text(p, c.title, pad, y, { size: c.title.length > 8 ? 88 : 120, weight: 800, max: inner });
    y += 64;
    text(p, c.owner, pad, y, { size: 40, color: "#c9d0d8", max: inner });
    y += 170;
    text(p, c.headline.value, pad, y, { size: 150, weight: 800, color: accent, max: inner });
    y += 60;
    text(p, c.headline.label, pad, y, { size: 40, color: "#c9d0d8", max: inner });
  } else {
    const art = 280;
    const artX = W - pad - art;
    artwork(p, img, artX, pad + 70, art);
    const max = artX - pad - 40;
    y = pad + 150;
    text(p, c.eyebrow, pad, y, { size: 30, weight: 600, color: "#a9b1bc", max, upper: true });
    y += 100;
    text(p, c.title, pad, y, { size: c.title.length > 6 ? 80 : 120, weight: 800, max });
    y += 56;
    text(p, c.owner, pad, y, { size: 34, color: "#c9d0d8", max });
    y = pad + 470;
    text(p, c.headline.value, pad, y, { size: 120, weight: 800, color: accent, max: inner });
    y += 50;
    text(p, c.headline.label, pad, y, { size: 36, color: "#c9d0d8", max: inner });
  }
  if (c.topArtist) {
    y += 90;
    text(p, "Top artist", pad, y, { size: 28, weight: 600, color: "#a9b1bc", max: inner, upper: true });
    y += 54;
    text(p, c.topArtist, pad, y, { size: 48, weight: 700, max: inner });
  }
  const rows = format === "story" ? 5 : 2;
  if (c.list.length > 0) {
    y += 80;
    text(p, c.listTitle, pad, y, { size: 28, weight: 600, color: "#a9b1bc", max: inner, upper: true });
    for (const line of c.list.slice(0, rows)) {
      y += 50;
      if (y > H - pad - 90) break;
      text(p, line, pad, y, { size: 34, color: "#e8ecf1", max: inner });
    }
  }
  text(p, c.footer, pad, H - pad, { size: 30, color: "#a9b1bc", max: inner });
}

// --- sharing -------------------------------------------------------------------------------------------------------

interface ShareEnvironment {
  navigator?: { share?: unknown; canShare?: (data: ShareData) => boolean; clipboard?: { write?: unknown } };
  ClipboardItem?: unknown;
}

/** What this browser can do with the card besides downloading it: the system share sheet (with the image file) and copying the image. */
export function shareSupport(env: ShareEnvironment, file: File | null): { share: boolean; copy: boolean } {
  const nav = env.navigator;
  let share = false;
  if (file && typeof nav?.share === "function" && typeof nav.canShare === "function") {
    try {
      share = nav.canShare({ files: [file] });
    } catch {
      share = false;
    }
  }
  const copy = typeof nav?.clipboard?.write === "function" && typeof env.ClipboardItem === "function";
  return { share, copy };
}

/** What the share sheet gets: the image and a title. No link, server address, username, path or key. */
export function shareData(file: File, periodTitle: string): ShareData {
  return { files: [file], title: `My Sonara Rewind: ${periodTitle}` };
}

export function canvasToBlob(canvas: HTMLCanvasElement): Promise<Blob | null> {
  return new Promise((resolve) => canvas.toBlob((b) => resolve(b), "image/png"));
}
