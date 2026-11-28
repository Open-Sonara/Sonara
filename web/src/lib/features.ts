import {
  Album,
  ChartColumn,
  ClipboardCheck,
  Clock3,
  Compass,
  Download,
  Heart,
  Home,
  Import,
  Library,
  ListMusic,
  type LucideIcon,
  Mic2,
  Rewind,
  Search,
  Settings,
  Sparkles,
  Tags,
} from "lucide-react";
import type { Permission } from "@/lib/api/types";

export type FeatureKey =
  | "home"
  | "search"
  | "discover"
  | "library"
  | "recent"
  | "stats"
  | "rewind"
  | "liked"
  | "albums"
  | "artists"
  | "genres"
  | "playlists"
  | "smart-playlists"
  | "imports"
  | "downloads"
  | "review"
  | "settings";

export interface Feature {
  key: FeatureKey;
  label: string;
  href: string;
  icon: LucideIcon;
  /** Phase that delivers the feature; null when available now. */
  phase: number | null;
  /** One-line description used on the "not available yet" page. */
  description: string;
  /** Hidden from users without this permission. */
  permission?: Permission;
}

export const FEATURES: Record<FeatureKey, Feature> = {
  home: { key: "home", label: "Home", href: "/", icon: Home, phase: null, description: "Your starting point." },
  search: {
    key: "search",
    label: "Search",
    href: "/search",
    icon: Search,
    phase: null,
    description: "Typo-tolerant search across tracks, albums and artists, with filters such as genre, decade and format.",
  },
  discover: {
    key: "discover",
    label: "Discover",
    href: "/discover",
    icon: Compass,
    phase: null,
    description: "Recommendations, mixes and radio generated from your own library and listening.",
  },
  library: {
    key: "library",
    label: "Your Library",
    href: "/library",
    icon: Library,
    phase: null,
    description: "Browse everything Sonara finds in your library folders once scanning is available.",
  },
  recent: {
    key: "recent",
    label: "Recently Played",
    href: "/recent",
    icon: Clock3,
    phase: null,
    description: "A history of what you listened to, if you keep history collection on.",
  },
  stats: {
    key: "stats",
    label: "Statistics",
    href: "/stats",
    icon: ChartColumn,
    phase: null,
    permission: "library.stream",
    description: "Your listening time, top tracks, artists and genres.",
  },
  rewind: {
    key: "rewind",
    label: "Rewind",
    href: "/rewind",
    icon: Rewind,
    phase: null,
    permission: "library.stream",
    description: "Your listening told as a story, with quizzes, challenges and share cards.",
  },
  liked: {
    key: "liked",
    label: "Liked Songs",
    href: "/liked",
    icon: Heart,
    phase: null,
    description: "Every track you mark as a favourite, in one place.",
  },
  albums: {
    key: "albums",
    label: "Albums",
    href: "/albums",
    icon: Album,
    phase: null,
    description: "Album grid with artwork, release details and track listings.",
  },
  artists: {
    key: "artists",
    label: "Artists",
    href: "/artists",
    icon: Mic2,
    phase: null,
    description: "Artist pages with discographies drawn from your library.",
  },
  genres: {
    key: "genres",
    label: "Genres",
    href: "/genres",
    icon: Tags,
    phase: null,
    description: "Browse by genre and era. Genres come from your files’ tags and your own edits.",
  },
  playlists: {
    key: "playlists",
    label: "Playlists",
    href: "/playlists",
    icon: ListMusic,
    phase: null,
    description: "Create, order, share and export your own playlists.",
  },
  "smart-playlists": {
    key: "smart-playlists",
    label: "Smart Playlists",
    href: "/smart-playlists",
    icon: Sparkles,
    phase: null,
    description: "Playlists that update themselves from rules you define.",
  },
  imports: {
    key: "imports",
    label: "Imports",
    href: "/imports",
    icon: Import,
    phase: null,
    permission: "imports.create",
    description: "Import playlists from Spotify exports, CSV, M3U, pasted lists or YouTube and match them to your library.",
  },
  downloads: {
    key: "downloads",
    label: "Downloads",
    href: "/downloads",
    icon: Download,
    phase: null,
    permission: "acquisition.request",
    description: "Acquisition jobs from sources an administrator has authorized, with progress and retries.",
  },
  review: {
    key: "review",
    label: "Review",
    href: "/review",
    icon: ClipboardCheck,
    phase: null,
    permission: "metadata.edit",
    description: "MusicBrainz matches, new genres, mood suggestions and duplicates that need a person to decide.",
  },
  settings: {
    key: "settings",
    label: "Settings",
    href: "/settings",
    icon: Settings,
    phase: null,
    description: "Your profile, appearance, playback and server administration.",
  },
};

export const SIDEBAR_PRIMARY: FeatureKey[] = ["home", "search", "discover"];
export const SIDEBAR_LIBRARY: FeatureKey[] = [
  "library",
  "recent",
  "stats",
  "rewind",
  "liked",
  "albums",
  "artists",
  "genres",
  "playlists",
  "smart-playlists",
];
export const SIDEBAR_MANAGE: FeatureKey[] = ["imports", "downloads", "review", "settings"];

export function isAvailable(feature: Feature): boolean {
  return feature.phase === null;
}

export function phaseLabel(phase: number): string {
  return `Arrives in Phase ${phase}`;
}
