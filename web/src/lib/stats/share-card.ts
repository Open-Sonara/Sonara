import type { Wrapped } from "@/lib/api/types";
import { formatCount, formatHourRange, weekdayName } from "./stats";

/**
 * A Wrapped share card: only the listener's own figures, names and artwork, plus the Sonara wordmark.
 * Never the server's address and never other people. The display name appears only when the
 * listener chooses it.
 */
export interface CardContent {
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

export const CARD_WIDTH = 1080;
export const CARD_HEIGHT = 1350;

export function composeCard(w: Wrapped, opts: { periodTitle: string; isYear: boolean; displayName?: string | null }): CardContent {
  const name = opts.displayName?.trim();
  const span = opts.isYear ? "year" : "month";
  const footerParts = [
    `${formatCount(w.plays)} plays`,
    `${formatCount(w.artists)} artists`,
    w.longest_streak.days > 1 ? `${w.longest_streak.days}-day streak` : null,
    w.top_hour !== null ? `peak ${formatHourRange(w.top_hour, "en-US")}` : null,
    w.top_weekday !== null ? `${weekdayName(w.top_weekday)}s` : null,
  ].filter((p): p is string => Boolean(p));
  const art = w.top_artists[0]?.artist.artwork_url ?? w.top_albums[0]?.album.artwork_url ?? w.top_tracks[0]?.track.artwork_url ?? null;
  return {
    wordmark: "Sonara",
    eyebrow: "Wrapped",
    title: opts.periodTitle,
    owner: name ? `${name}’s ${span} in music` : `My ${span} in music`,
    headline: { value: formatCount(w.minutes), label: "minutes listened" },
    topArtist: w.top_artists[0]?.artist.name ?? null,
    listTitle: "Top tracks",
    list: w.top_tracks.slice(0, 5).map((t, i) => `${i + 1}. ${t.track.title} — ${t.track.artists.map((a) => a.name).join(", ")}`),
    footer: footerParts.slice(0, 3).join(" · "),
    artworkUrl: art ? artworkAt(art, 512) : null,
  };
}

/** Every string the card draws (for checks and for the accessible description). */
export function cardStrings(c: CardContent): string[] {
  return [c.wordmark, c.eyebrow, c.title, c.owner, c.headline.value, c.headline.label, ...(c.topArtist ? ["Top artist", c.topArtist] : []), c.listTitle, ...c.list, c.footer].filter(Boolean);
}

export function cardFileName(periodKey: string): string {
  return `sonara-wrapped-${periodKey.replace(/[^0-9a-z-]/gi, "")}.png`;
}

/** A relative artwork URL at a given size (same origin, so the canvas stays exportable). */
function artworkAt(url: string, size: number): string | null {
  if (!url.startsWith("/")) return null;
  const [path, query = ""] = url.split("?");
  const params = new URLSearchParams(query);
  params.set("size", String(size));
  return `${path}?${params.toString()}`;
}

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

/** Draws the card onto a 1080 × 1350 canvas, in the listener's accent colour and the app's font. */
export async function drawCard(canvas: HTMLCanvasElement, c: CardContent, style: { accent: string; fontFamily: string }): Promise<void> {
  const accent = style.accent;
  canvas.width = CARD_WIDTH;
  canvas.height = CARD_HEIGHT;
  const ctx = canvas.getContext("2d");
  if (!ctx) return;
  const art = c.artworkUrl ? await loadImage(c.artworkUrl) : null;
  const font = (weight: number, size: number) => `${weight} ${size}px ${style.fontFamily || "ui-sans-serif, system-ui, sans-serif"}`;
  const pad = 88;
  const inner = CARD_WIDTH - pad * 2;

  // The accent as the canvas understands it (an unparseable value leaves Sonara orange).
  ctx.fillStyle = "#ff7a45";
  ctx.fillStyle = accent;
  const accentColor = String(ctx.fillStyle);
  ctx.fillStyle = "#0e1014";
  ctx.fillRect(0, 0, CARD_WIDTH, CARD_HEIGHT);
  const glow = ctx.createRadialGradient(CARD_WIDTH * 0.85, 0, 40, CARD_WIDTH * 0.85, 0, 900);
  glow.addColorStop(0, accentColor);
  glow.addColorStop(1, "rgba(14,16,20,0)");
  ctx.globalAlpha = 0.45;
  ctx.fillStyle = glow;
  ctx.fillRect(0, 0, CARD_WIDTH, CARD_HEIGHT);
  ctx.globalAlpha = 1;

  // Wordmark
  ctx.fillStyle = accentColor;
  ctx.beginPath();
  ctx.arc(pad + 18, pad + 18, 18, 0, Math.PI * 2);
  ctx.fill();
  ctx.fillStyle = "#f4f6f8";
  ctx.font = font(700, 40);
  ctx.textBaseline = "middle";
  ctx.fillText(c.wordmark, pad + 52, pad + 20);

  // Artwork
  const artSize = 300;
  const artX = CARD_WIDTH - pad - artSize;
  const artY = pad + 90;
  if (art) {
    ctx.save();
    ctx.beginPath();
    if (typeof ctx.roundRect === "function") ctx.roundRect(artX, artY, artSize, artSize, 28);
    else ctx.rect(artX, artY, artSize, artSize);
    ctx.clip();
    ctx.drawImage(art, artX, artY, artSize, artSize);
    ctx.restore();
  }

  ctx.textBaseline = "alphabetic";
  const textWidth = art ? artX - pad - 40 : inner;
  ctx.fillStyle = "#a9b1bc";
  ctx.font = font(600, 34);
  ctx.fillText(fit(ctx, c.eyebrow.toUpperCase(), textWidth), pad, pad + 150);
  ctx.fillStyle = "#f4f6f8";
  ctx.font = font(800, c.title.length > 6 ? 96 : 150);
  ctx.fillText(fit(ctx, c.title, textWidth), pad, pad + (c.title.length > 6 ? 260 : 290));
  ctx.fillStyle = "#c9d0d8";
  ctx.font = font(500, 38);
  ctx.fillText(fit(ctx, c.owner, textWidth), pad, pad + 350);

  // Headline figure
  let y = 640;
  ctx.fillStyle = accentColor;
  ctx.font = font(800, 140);
  ctx.fillText(fit(ctx, c.headline.value, inner), pad, y);
  y += 56;
  ctx.fillStyle = "#c9d0d8";
  ctx.font = font(500, 40);
  ctx.fillText(c.headline.label, pad, y);

  // Top artist
  if (c.topArtist) {
    y += 96;
    ctx.fillStyle = "#a9b1bc";
    ctx.font = font(600, 30);
    ctx.fillText("TOP ARTIST", pad, y);
    y += 56;
    ctx.fillStyle = "#f4f6f8";
    ctx.font = font(700, 52);
    ctx.fillText(fit(ctx, c.topArtist, inner), pad, y);
  }

  // Top tracks
  if (c.list.length > 0) {
    y += 84;
    ctx.fillStyle = "#a9b1bc";
    ctx.font = font(600, 30);
    ctx.fillText(c.listTitle.toUpperCase(), pad, y);
    ctx.font = font(500, 36);
    ctx.fillStyle = "#e8ecf1";
    for (const line of c.list) {
      y += 52;
      if (y > CARD_HEIGHT - 150) break;
      ctx.fillText(fit(ctx, line, inner), pad, y);
    }
  }

  // Footer
  ctx.fillStyle = "#a9b1bc";
  ctx.font = font(500, 32);
  ctx.fillText(fit(ctx, c.footer, inner), pad, CARD_HEIGHT - pad);
}

export function canvasToBlob(canvas: HTMLCanvasElement): Promise<Blob | null> {
  return new Promise((resolve) => canvas.toBlob((b) => resolve(b), "image/png"));
}
