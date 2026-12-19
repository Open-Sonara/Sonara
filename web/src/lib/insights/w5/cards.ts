/**
 * Sonara Insights (Phase 43), W5: a card while somebody is making it: what it asks, and the two lists a card can be about (an
 * achievement, a Blend). Not desktop-synced; no `next/*` imports.
 */
import { api } from "@/lib/api/client";
import { blendsApi } from "@/lib/blend/api";
import { parsePeriod, type AddressReader } from "../period";
import { outsidePeriod, type CardAsk, type CardDesign, type CardKind, type CardKindInfo, type KeptCard } from "./types";
import { CARD_KINDS } from "./words";

export const FIRST_CARD: CardAsk = { kind: "top_artists", period: { preset: "last_month" }, limit: 5, unit: "plays", hide: true, include_imported: false };

/** The card an address asks for: `/insights/shared?make=achievement&subject=<id>`, `?make=top_tracks&period=last_year`. */
export function askFromAddress(address: AddressReader): CardAsk | null {
  const kind = address.get("make");
  if (!kind || !Object.prototype.hasOwnProperty.call(CARD_KINDS, kind)) return null;
  const subject = address.get("subject");
  return { ...FIRST_CARD, kind: kind as CardKind, period: outsidePeriod(parsePeriod(address)) ?? FIRST_CARD.period, ...(subject ? { subject_id: subject } : {}) };
}

/** Only what this kind uses: a subject where there is one to name, and nothing that would be refused. */
export function askFor(ask: CardAsk, info: CardKindInfo | undefined): CardAsk {
  const { subject_id, ...rest } = ask;
  return info?.about ? { ...rest, subject_id } : rest;
}

/** A kept card asked again for exactly its days, so a preset like "last month" doesn't move on when it is shared. */
export function askAgain(card: Pick<KeptCard, "ask" | "first_day" | "last_day">): CardAsk {
  return { ...card.ask, period: card.first_day && card.last_day ? { from: card.first_day, to: card.last_day } : card.ask.period };
}

export interface CardSubject {
  id: string;
  label: string;
  detail: string;
  /** Others can be shown it. */
  outside: boolean;
}

export async function achievementSubjects(): Promise<CardSubject[]> {
  const list = await api.get<{ items: { id: string; title: string; detail: string; outside: boolean }[] }>("/insights/achievements", { query: { limit: 100 } });
  return list.items.map(({ id, title, detail, outside }) => ({ id, label: title, detail, outside }));
}

export async function blendSubjects(): Promise<CardSubject[]> {
  const list = await blendsApi.list({ status: "open", limit: 100 });
  return list.items.map((b) => ({ id: b.id, label: b.name, detail: "", outside: false }));
}

const HEX = /^#[0-9a-f]{6}$/;

/** "#ABC" and "abcdef" as `#rrggbb`; null when it isn't a color. */
export function readColor(text: string): string | null {
  const hex = `#${text.trim().replace(/^#/, "").toLowerCase()}`;
  if (HEX.test(hex)) return hex;
  return /^#[0-9a-f]{3}$/.test(hex) ? `#${[...hex.slice(1)].map((c) => c + c).join("")}` : null;
}

/** The background of a design as CSS, for swatches. */
export function backgroundCss({ colors }: Pick<CardDesign, "colors">): string {
  return colors.background.length > 1 ? `linear-gradient(${colors.angle}deg, ${colors.background.join(", ")})` : (colors.background[0] ?? "#000000");
}

export const sameDesign = (a: CardDesign, b: CardDesign): boolean => JSON.stringify([a.format, a.layout, a.align, a.artwork, a.show_name, a.show_period, a.show_mark, a.colors.angle, a.colors.accent, a.colors.text, ...a.colors.background]) === JSON.stringify([b.format, b.layout, b.align, b.artwork, b.show_name, b.show_period, b.show_mark, b.colors.angle, b.colors.accent, b.colors.text, ...b.colors.background]);
