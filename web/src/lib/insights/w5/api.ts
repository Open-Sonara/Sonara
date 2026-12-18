/**
 * Sonara Insights (Phase 43), W5: the calls for cards, shares, links, the public profile and embeds. What people without an
 * account ask is in `./public-link.ts`, on purpose apart from this.
 * Not desktop-synced; no `next/*` imports.
 */
import { api, API_BASE } from "@/lib/api/client";
import { CSRF_HEADER, getCsrfToken } from "@/lib/api/csrf";
import { ApiError, apiErrorFromResponse } from "@/lib/api/errors";
import type { UUID } from "@/lib/api/types";
import { isPreset } from "../period";
import type {
  CardAsk,
  CardDesign,
  CardDesignFile,
  CardDesignSummary,
  CardOptions,
  CardPreview,
  DesignChoice,
  Embed,
  EmbedInput,
  EmbedOptions,
  EmbedPreview,
  InsightsLink,
  InsightsProfile,
  KeptCard,
  KeptCardDetail,
  LinkAsk,
  LinkList,
  LinkPreview,
  OutsidePeriod,
  Paged,
  ProfileConfig,
  ProfilePreview,
  SetupUsed,
  Share,
  ShareAsk,
  SharedWithMe,
  SharedWithMeDetail,
  ShareList,
  SharePreview,
  Visibility,
} from "./types";

const BASE = "/insights";
const PAGE = 50;

/** The server writes a period with all its forms, those that aren't meant as null. Sent back like that it would be refused. */
interface WrittenPeriod {
  preset?: string | null;
  from?: string | null;
  to?: string | null;
}

export function readPeriod(written: WrittenPeriod | null | undefined): OutsidePeriod {
  if (written?.from && written.to) return { from: written.from, to: written.to };
  return { preset: isPreset(written?.preset) ? written.preset : "last_month" };
}

/** A card's question without what isn't set in it. */
export function readAsk(written: CardAsk): CardAsk {
  const { include_imported, subject_id, ...ask } = written;
  return {
    ...ask,
    period: readPeriod(written.period),
    ...(typeof include_imported === "boolean" ? { include_imported } : {}),
    ...(subject_id ? { subject_id } : {}),
  };
}

const readCard = <T extends KeptCard>(card: T): T => ({ ...card, ask: readAsk(card.ask) });
const readEmbed = (embed: Embed): Embed => ({ ...embed, options: embed.options && { ...embed.options, card: readAsk(embed.options.card) } });

export function readConfig(config: ProfileConfig): ProfileConfig {
  const statistics = Object.entries(config.statistics).map(([key, one]): [string, ProfileConfig["statistics"][string]] => [
    key,
    {
      on: one.on,
      limit: one.limit,
      ...(one.period ? { period: readPeriod(one.period) } : {}),
      ...(typeof one.delay_days === "number" ? { delay_days: one.delay_days } : {}),
    },
  ]);
  return { ...config, period: readPeriod(config.period), statistics: Object.fromEntries(statistics) };
}

const readProfile = (profile: InsightsProfile): InsightsProfile => ({ ...profile, config: readConfig(profile.config) });

export type PictureType = "png" | "svg";

/** The notes of a picture: what its drawing couldn't do ("Some letters can't be drawn"). */
function notesOf(response: Response): string[] {
  const header = response.headers.get("X-Insights-Notes");
  if (!header) return [];
  try {
    const notes: unknown = JSON.parse(decodeURIComponent(header));
    return Array.isArray(notes) ? notes.filter((n): n is string => typeof n === "string") : [];
  } catch {
    return [];
  }
}

export interface Picture {
  blob: Blob;
  notes: string[];
}

/** The shared client reads JSON only, so a picture is asked for here: with the session's cookie and the CSRF token. */
async function picture(path: string, body: unknown, image: PictureType, signal?: AbortSignal): Promise<Picture> {
  const token = getCsrfToken();
  let response: Response;
  try {
    response = await fetch(`${API_BASE}${BASE}${path}?image=${image}`, {
      method: "POST",
      headers: { "Content-Type": "application/json", ...(token ? { [CSRF_HEADER]: token } : {}) },
      body: JSON.stringify(body),
      credentials: "same-origin",
      signal,
    });
    if (response.ok) return { blob: await response.blob(), notes: notesOf(response) };
  } catch (error) {
    if (error instanceof DOMException && error.name === "AbortError") throw error;
    throw new ApiError({ status: 0, code: "network_error", message: "Couldn’t reach the server. Check your connection and try again." });
  }
  throw apiErrorFromResponse(response.status, await response.json().catch(() => null), response.headers);
}

export const cardsApi = {
  options: () => api.get<CardOptions>(`${BASE}/cards/options`),
  preview: (card: CardAsk, design: DesignChoice, signal?: AbortSignal) => api.post<CardPreview>(`${BASE}/cards/preview`, { card, design }, { signal }),
  picture: (card: CardAsk, design: DesignChoice, image: PictureType, signal?: AbortSignal) => picture("/cards/picture", { card, design }, image, signal),
  list: async (cursor?: string | null) => {
    const page = await api.get<Paged<KeptCard>>(`${BASE}/cards`, { query: { cursor, limit: PAGE } });
    return { ...page, items: page.items.map(readCard) };
  },
  get: async (id: UUID) => readCard(await api.get<KeptCardDetail>(`${BASE}/cards/${id}`)),
  keep: async (card: CardAsk, design: DesignChoice, title?: string) => readCard(await api.post<KeptCardDetail>(`${BASE}/cards`, { card, design, ...(title ? { title } : {}) })),
  remove: (id: UUID) => api.delete<void>(`${BASE}/cards/${id}`),
  /** A kept card's file: an address for `<img>` and downloads, with the session's cookie. */
  file: (id: UUID, image: PictureType) => `${API_BASE}${BASE}/cards/${id}.${image}`,
  designs: () => api.get<{ items: CardDesignSummary[] }>(`${BASE}/cards/designs`),
  saveDesign: (name: string, design: CardDesign) => api.post<CardDesignSummary>(`${BASE}/cards/designs`, { name, design }),
  importDesign: (file: unknown, name?: string) => api.post<CardDesignSummary>(`${BASE}/cards/designs`, { file, ...(name ? { name } : {}) }),
  updateDesign: (id: UUID, changes: { name?: string; description?: string; design?: CardDesign }) => api.patch<CardDesignSummary>(`${BASE}/cards/designs/${id}`, changes),
  removeDesign: (id: UUID) => api.delete<void>(`${BASE}/cards/designs/${id}`),
  /** The usual design: one of Sonara's isn't an id, so null gives "Ink" back. */
  useByDefault: (id: UUID | null) => api.put<{ items: CardDesignSummary[] }>(`${BASE}/cards/designs/default`, { design_id: id }),
  designFile: (id: UUID) => api.get<CardDesignFile>(`${BASE}/cards/designs/${id}/file`),
};

export interface Recipients {
  user_ids?: UUID[];
  role?: string;
}

export const sharesApi = {
  preview: (ask: ShareAsk) => api.post<SharePreview>(`${BASE}/shares/preview`, ask),
  create: (body: ShareAsk & Recipients & { expires_at?: string | null; digest?: string }) => api.post<Share>(`${BASE}/shares`, body),
  list: (cursor?: string | null) => api.get<ShareList>(`${BASE}/shares`, { query: { cursor, limit: PAGE } }),
  /** Stops sharing; for one that has stopped, takes it off the list (null). */
  remove: (id: UUID) => api.delete<Share | null>(`${BASE}/shares/${id}`),
  withMe: (cursor?: string | null) => api.get<Paged<SharedWithMe>>(`${BASE}/shared-with-me`, { query: { cursor, limit: PAGE } }),
  opened: (id: UUID) => api.get<SharedWithMeDetail>(`${BASE}/shared-with-me/${id}`),
  cardFile: (id: UUID, image: PictureType) => `${API_BASE}${BASE}/shared-with-me/${id}/card.${image}`,
  use: (id: UUID, body: { name?: string; preview?: boolean }) => api.post<SetupUsed>(`${BASE}/shared-with-me/${id}/use`, body),
};

export const linksApi = {
  preview: (ask: LinkAsk) => api.post<LinkPreview>(`${BASE}/links/preview`, ask),
  /** The picture of a link's card before there is a link: with its delay and its name, so it's the one a visitor gets. */
  picture: (ask: LinkAsk, image: PictureType, signal?: AbortSignal) => picture("/links/picture", ask, image, signal),
  create: (body: LinkAsk & { label?: string; expires_at?: string | null; digest?: string }) => api.post<{ link: InsightsLink; token: string; url: string }>(`${BASE}/links`, body),
  list: (cursor?: string | null) => api.get<LinkList>(`${BASE}/links`, { query: { cursor, limit: PAGE } }),
  update: (id: UUID, changes: { label?: string; expires_at?: string | null }) => api.patch<InsightsLink>(`${BASE}/links/${id}`, changes),
  remove: (id: UUID) => api.delete<InsightsLink | null>(`${BASE}/links/${id}`),
};

export const profileApi = {
  get: async () => readProfile(await api.get<InsightsProfile>(`${BASE}/profile`)),
  save: async (visibility: Visibility, config: ProfileConfig) => readProfile(await api.put<InsightsProfile>(`${BASE}/profile`, { visibility, config })),
  preview: (config: ProfileConfig) => api.post<ProfilePreview>(`${BASE}/profile/preview`, config),
};

export const embedsApi = {
  list: async () => {
    const all = await api.get<{ items: Embed[]; limit: number }>(`${BASE}/embeds`);
    return { ...all, items: all.items.map(readEmbed) };
  },
  preview: (options: EmbedOptions) => api.post<EmbedPreview>(`${BASE}/embeds/preview`, options),
  create: async (body: EmbedInput) => readEmbed(await api.post<Embed>(`${BASE}/embeds`, body)),
  update: async (id: UUID, changes: Partial<EmbedInput>) => readEmbed(await api.patch<Embed>(`${BASE}/embeds/${id}`, changes)),
  remove: (id: UUID) => api.delete<Embed | null>(`${BASE}/embeds/${id}`),
};

/** What can be shared by its address (`?dashboard=`, `?report=`, `?run=`): only what the dialog needs of it. */
export const toShareApi = {
  dashboard: (id: UUID) => api.get<{ id: UUID; name: string }>(`${BASE}/dashboards/${id}`),
  report: (id: UUID) => api.get<{ id: UUID; name: string; last_good_run: { id: UUID } | null }>(`${BASE}/reports/${id}`),
  run: (id: UUID) => api.get<{ id: UUID; title: string; report_id: UUID | null }>(`${BASE}/reports/runs/${id}`),
};
