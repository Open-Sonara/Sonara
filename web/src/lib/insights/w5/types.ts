/**
 * Sonara Insights (Phase 43), W5: the shapes of cards, shares, links, the public profile and embeds
 * (`server/sonara/schemas/insights_sharing.py`; docs/API.md, "Sharing, public pages and achievements").
 * Not desktop-synced; no `next/*` imports.
 */
import type { ISODateTime, UUID } from "@/lib/api/types";
import type { InsightsResult, Period, Preset } from "../types";

/** What others see is about a preset or dates, never a named period (an era's name would go along). */
export type OutsidePeriod = { preset: Preset } | { from: string; to: string };

// --- a card -------------------------------------------------------------------------------------------------------------

export type CardKind =
  | "favorite_track"
  | "favorite_artist"
  | "top_tracks"
  | "top_artists"
  | "listening_time"
  | "genres"
  | "heatmap"
  | "discovery"
  | "achievement"
  | "taste_profile"
  | "blend";

export interface CardAsk {
  kind: CardKind;
  period?: OutsidePeriod;
  limit?: number;
  unit?: "plays" | "listened_ms";
  /** Without what the person hides from others. `false` is for themselves: it can't be shared. */
  hide?: boolean;
  include_imported?: boolean | null;
  /** The achievement or the Blend a card is about. */
  subject_id?: UUID | null;
}

export type CardFormat = "story" | "square" | "wide";

export interface CardDesign {
  format: CardFormat;
  layout: "stack" | "poster";
  align: "left" | "center";
  artwork: "none" | "tile" | "backdrop";
  colors: { background: string[]; angle: number; text: string; accent: string };
  show_period: boolean;
  show_name: boolean;
  show_mark: boolean;
}

/** A design's `ref`, the look itself, or null for the person's usual one. */
export type DesignChoice = string | CardDesign | null;

export interface CardDesignSummary {
  ref: string;
  name: string;
  description: string;
  own: boolean;
  is_default: boolean;
  design: CardDesign;
}

export interface CardDesignFile {
  format: string;
  version: number;
  name: string;
  description: string;
  design: CardDesign;
}

export interface CardKindInfo {
  key: CardKind;
  label: string;
  description: string;
  about: "achievement" | "blend" | null;
  outside: boolean;
  ranking: boolean;
}

export interface CardOptions {
  kinds: CardKindInfo[];
  designs: CardDesignSummary[];
}

/** A chart as texts and numbers (`render/spec.py`). `null` in values: not known, never 0. */
export interface ChartOut {
  kind: "stat" | "list" | "line" | "area" | "bars" | "stacked" | "donut" | "heatmap" | "calendar" | "histogram" | "progress" | "table";
  title: string;
  subtitle: string;
  unit: string;
  labels: string[];
  series: { label: string; values: (number | null)[]; unit: string | null; unknown: string | null }[];
  ranks: (number | null)[];
  details: string[];
  pictures: (string | null)[];
  moves: (number | "new" | null)[];
  previous: (number | null)[];
  compared: string;
  trend: (number | null)[];
  ordered: boolean;
  estimated: boolean | number[];
  target: number | null;
  target_label: string;
  whole: number | null;
  unknown: string;
  percentages: boolean;
  week_start: number;
  header: string;
  notes: string[];
}

export interface CardFact {
  value: string;
  label: string;
}

export interface CardEntry {
  title: string;
  detail: string;
  value: string;
  /** A name in the card's `pictures`. */
  picture: string | null;
  /** 0 to 1, for a bar. */
  part: number | null;
}

export interface CardContent {
  kind: string;
  heading: string;
  period: string;
  name: string;
  lead: CardEntry | null;
  number: CardFact | null;
  entries: CardEntry[];
  facts: CardFact[];
  chart: ChartOut | null;
  backdrop: string | null;
  notes: string[];
}

export type CardPictures = Record<string, string>;

export interface CardBasis {
  plays: number | null;
  listened_ms: number | null;
  imported_plays: number | null;
  unknown_length: number | null;
  coverage: number | null;
  estimated: boolean;
}

export interface CardPreview {
  content: CardContent | null;
  pictures: CardPictures;
  /** With colors that can be read; `changed` says what was moved for that. */
  design: CardDesign;
  changed: string[];
  reason: string | null;
  message: string | null;
  first_day: string | null;
  last_day: string | null;
  basis: CardBasis;
  hidden: string[];
  notes: string[];
}

export interface KeptCard {
  id: UUID;
  kind: CardKind;
  title: string;
  created_at: ISODateTime;
  origin: "user" | "flow";
  first_day: string | null;
  last_day: string | null;
  ask: CardAsk;
  content: CardContent;
  basis: CardBasis;
  design: CardDesign;
}

export interface KeptCardDetail extends KeptCard {
  pictures: CardPictures;
  notes: string[];
}

export interface Paged<T> {
  items: T[];
  next_cursor: string | null;
}

/** A card to draw, as others get it. */
export interface CardPicture {
  content: CardContent | null;
  pictures: CardPictures;
  design: CardDesign;
  name: string | null;
}

// --- shares in the server --------------------------------------------------------------------------------------------------

export type ShareKind = "report" | "dashboard" | "setup" | "card";

export interface ShareAsk {
  kind: ShareKind;
  run_id?: UUID;
  dashboard_id?: UUID;
  report_id?: UUID;
  card?: CardAsk;
  design?: DesignChoice;
  title?: string;
}

export interface LeftOut {
  widget: string;
  title: string;
  code: string;
  message: string;
}

/** A widget as a report's run keeps it (`GET /insights/reports/runs/{id}`). */
export interface SharedWidget {
  id: string;
  type: string;
  title: string;
  state: string;
  result: InsightsResult | null;
  error: { code?: string; message?: string } | null;
  notes?: string[];
  reasons?: string[];
  size?: { w: number; h: number } | null;
  text?: string | null;
  note?: string | null;
  metric?: string | null;
}

export interface SharedPage {
  sections: { title: string; widgets: string[] }[];
  widgets: SharedWidget[];
  as_of: ISODateTime;
  first: string | null;
  last: string | null;
}

export interface SharedSetup {
  kind: "dashboard" | "report";
  name: string;
  description: string;
  file: Record<string, unknown>;
}

/** One of the three, after `kind`. */
export interface ShareContent {
  page?: SharedPage | null;
  setup?: SharedSetup | null;
  card?: CardPicture | null;
}

export interface SharePreview {
  kind: ShareKind;
  title: string;
  content: ShareContent;
  digest: string;
  permissions: string[];
  left_out: LeftOut[];
  problems: string[];
  hidden: string[];
}

export interface Person {
  id: UUID;
  username: string;
  display_name: string | null;
}

export type ShareState = "active" | "outdated" | "expired" | "revoked" | "off";

export interface Share {
  id: UUID;
  kind: ShareKind;
  title: string;
  state: ShareState;
  role: string | null;
  people: Person[];
  permissions: string[];
  created_at: ISODateTime;
  expires_at: ISODateTime | null;
  revoked_at: ISODateTime | null;
}

export interface ShareList extends Paged<Share> {
  roles: { code: string; name: string }[];
}

export interface SharedWithMe {
  id: UUID;
  kind: ShareKind;
  title: string;
  owner: Person;
  created_at: ISODateTime;
  expires_at: ISODateTime | null;
}

export interface SharedWithMeDetail extends SharedWithMe {
  content: ShareContent;
}

export interface SetupUsed {
  kind: "dashboard" | "report";
  id: UUID | null;
  name: string;
  widgets: number;
  /** Things its filters name that aren't here; `private`: they belong to whoever made it. */
  unmatched: { widget: string | null; title: string | null; field: string | null; kind: string | null; name: string | null; reason: "missing" | "several" | "private" }[];
  /** Widgets that can't show anything here. */
  problems: { widget: string; title: string; reason: string }[];
}

// --- links -------------------------------------------------------------------------------------------------------------------

export type LinkKind = "profile" | "card" | "report";
export type LinkMode = "snapshot" | "live";
export type LinkState = ShareState | "private";

export interface LinkAsk {
  kind: LinkKind;
  mode: LinkMode;
  delay_days: number;
  card?: CardAsk;
  design?: DesignChoice;
  run_id?: UUID;
  dashboard_id?: UUID;
  include_imported?: boolean;
  show_name?: boolean;
}

export interface PublicStatistic {
  key: string;
  label: string;
  content: CardContent | null;
  pictures: CardPictures;
  achievements: { title: string; reached: string }[];
  through: string | null;
  message: string | null;
}

export interface SharedProfile {
  name: string | null;
  statistics: PublicStatistic[];
}

export interface SharedBlock {
  title: string;
  text: string | null;
  chart: ChartOut | null;
}

export interface SharedReport {
  title: string;
  period: string;
  sections: { title: string; blocks: SharedBlock[] }[];
}

/** What a link shows (`GET /public/insights/link`): one of the three, after `kind`. */
export interface SharedLinkPage {
  kind: LinkKind;
  name: string | null;
  through: string | null;
  card: CardPicture | null;
  report: SharedReport | null;
  profile: SharedProfile | null;
}

export interface LinkPreview {
  page: SharedLinkPage;
  digest: string;
  left_out: LeftOut[];
  problems: string[];
  hidden: string[];
}

export interface InsightsLink {
  id: UUID;
  kind: LinkKind;
  label: string;
  mode: LinkMode;
  delay_days: number | null;
  card: CardKind | null;
  title: string | null;
  state: LinkState;
  created_at: ISODateTime;
  expires_at: ISODateTime | null;
  revoked_at: ISODateTime | null;
  last_used_on: string | null;
  uses: number;
}

export interface LinkList extends Paged<InsightsLink> {
  available: boolean;
  reason: string | null;
  limit: number;
  max_days: number;
}

// --- the public profile ----------------------------------------------------------------------------------------------------------

export type Visibility = "private" | "unlisted" | "public";

export interface ProfileStatistic {
  on: boolean;
  period?: OutsidePeriod | null;
  delay_days?: number | null;
  limit: number;
}

export interface ProfileConfig {
  period: OutsidePeriod;
  delay_days: number;
  include_imported: boolean;
  show_name: boolean;
  statistics: Record<string, ProfileStatistic>;
}

export interface InsightsProfile {
  visibility: Visibility;
  config: ProfileConfig;
  statistics: { key: string; label: string; description: string }[];
  handle: string | null;
  available: boolean;
  reason: string | null;
  left_out: string[];
}

export interface ProfilePreview extends SharedProfile {
  left_out: string[];
  problems: string[];
}

// --- cards on other websites -----------------------------------------------------------------------------------------------------------

export interface EmbedOptions {
  card: CardAsk;
  design: DesignChoice;
  delay_days: number;
  show_name: boolean;
}

export interface EmbedCode {
  svg: string;
  png: string;
  page: string;
  json: string;
  iframe: string;
  script: string;
  image: string;
  markdown: string;
}

export interface Embed {
  id: UUID;
  name: string;
  state: "active" | "expired" | "revoked" | "off";
  options: (Omit<EmbedOptions, "design"> & { design: CardDesign }) | null;
  allowed_domains: string[];
  created_at: ISODateTime;
  expires_at: ISODateTime | null;
  last_used_on: string | null;
  code: EmbedCode | null;
}

export interface EmbedPreview {
  card: CardPicture & { through: string | null; message: string | null };
  problems: string[];
  hidden: string[];
}

export interface EmbedInput {
  name: string;
  options: EmbedOptions;
  allowed_domains: string[];
  expires_at?: ISODateTime | null;
}

/** Whether a period can be about something others see. */
export function outsidePeriod(period: Period | null | undefined): OutsidePeriod | null {
  return !period || "spec" in period ? null : period;
}
