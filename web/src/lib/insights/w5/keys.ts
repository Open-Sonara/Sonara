/** Sonara Insights (Phase 43), W5: the query keys, all under `insightsKeys.sharing`. Not desktop-synced. */
import { insightsKeys } from "../keys";

const root = insightsKeys.sharing;

export const sharingKeys = {
  all: root,
  cardOptions: [...root, "card-options"] as const,
  cards: [...root, "cards"] as const,
  card: (id: string) => [...root, "cards", id] as const,
  cardPreview: (ask: unknown, design: unknown) => [...root, "card-preview", ask, design] as const,
  cardPicture: (ask: unknown, design: unknown) => [...root, "card-picture", ask, design] as const,
  shares: [...root, "shares"] as const,
  sharePreview: (ask: unknown) => [...root, "share-preview", ask] as const,
  withMe: [...root, "with-me"] as const,
  opened: (id: string) => [...root, "with-me", id] as const,
  links: [...root, "links"] as const,
  linkPreview: (ask: unknown) => [...root, "link-preview", ask] as const,
  profile: [...root, "profile"] as const,
  profilePreview: (config: unknown) => [...root, "profile-preview", config] as const,
  toShare: (kind: string, id: string) => [...root, "to-share", kind, id] as const,
  embeds: [...root, "embeds"] as const,
  embedPreview: (options: unknown) => [...root, "embed-preview", options] as const,
};
