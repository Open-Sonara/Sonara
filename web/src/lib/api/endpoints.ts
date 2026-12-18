import { api, apiRequest } from "./client";
import { clearCsrfToken } from "./csrf";
import type {
  DemoInfo,
  MarkerSet,
  ModuleSlotContext,
  RegistryThemeInstall,
  RegistryThemePreview,
  Backup,
  UpdateStatus,
  AdminOverview,
  LinkedIdentity,
  OidcStatus,
  TwoFactorSetup,
  TwoFactorStatus,
  Webhook,
  WebhookCreateRequest,
  WebhookTestResult,
  ActivitySummary,
  AlbumStat,
  ArtistStat,
  Discovery,
  GenreStats,
  HistoryBucket,
  StatsHistory,
  StatsOverview,
  StatsPeriodQuery,
  TrackStat,
  MemberRequest,
  NotificationSettings,
  NotificationsPage,
  PlaylistActivity,
  PlaylistMembers,
  PlaylistPerson,
  ConnectStatus,
  Device,
  DeviceCreateRequest,
  DeviceUpdateRequest,
  Lyrics,
  LyricsCandidates,
  LyricsChoice,
  LyricsContribution,
  StreamInfo,
  HiddenEntityType,
  HiddenItem,
  HomeRecommendations,
  Mix,
  RelatedArtist,
  SearchExtras,
  SearchSuggestion,
  CreateSmartPlaylistBody,
  SmartConfig,
  SmartFieldCatalog,
  SmartPlaylist,
  SmartPreview,
  SmartTemplate,
  Tag,
  BulkResolveResult,
  DuplicateBackup,
  DuplicateBackupsPage,
  DuplicateGroup,
  DuplicatesPage,
  DuplicateTier,
  FingerprintCounts,
  ApiKey,
  ArtistVersions,
  CompositionDetail,
  CompositionRef,
  CompositionStat,
  Relationship,
  TrackVersions,
  VersionCompare,
  VersionEvidence,
  VersionPreferences,
  VersionType,
  Destination,
  LibraryEntry,
  LibraryFilter,
  LibrarySort,
  Workspace,
  WorkspaceLayout,
  WorkspacePanels,
  HistoryImportStatus,
  LinkPreview,
  MusicProvider,
  NowPlaying,
  PublicProfile,
  PublicProfileUpdate,
  ServiceTrack,
  TrackIdentifiers,
  VideoLink,
  VideoPreferences,
  VideosSummary,
  Video,
  VideoCaption,
  VideoHardware,
  Widget,
  WidgetOptions,
  InboxItem,
  QuizAnswerResult,
  QuizDifficulty,
  QuizQuestion,
  QuizFinishResult,
  RewindAchievements,
  RewindArchiveItem,
  RewindChallenge,
  RewindPeriods,
  RewindPlaylists,
  RewindQuiz,
  RewindReport,
  InboxFolder,
  InboxFolderBody,
  InboxRetryBody,
  InboxReviewBody,
  InboxRunTarget,
  InboxRun,
  InboxStatus,
  RecognitionFilter,
  RecognitionJob,
  RecognitionListening,
  RecognitionSummary,
  ListenResult,
  ResolveDuplicateBody,
  ResolveDuplicateResult,
  AnalysisOverview,
  Enrichment,
  EnrichmentOverview,
  LanguageCount,
  MbCandidate,
  Mood,
  MoodsResponse,
  ReviewCounts,
  ReviewEnrichmentItem,
  ReviewMoodItem,
  ReviewPage,
  TrackAnalysis,
  AlbumEditBody,
  ArtistEditBody,
  BulkEditBody,
  ChangeSet,
  ChangeSetDetail,
  EntityMetadata,
  Era,
  Genre,
  GenresResponse,
  TrackEditBody,
  TrackMetadata,
  UndoResult,
  SpotifyPlaylist,
  SpotifyStatus,
  TidalPlaylist,
  TidalStatus,
  RegistryCatalog,
  TemplateApplyResult,
  TemplateDetail,
  Theme,
  ThemeCheckResult,
  ThemesResponse,
  Waveform,
  CreateSubscriptionRequest,
  Subscription,
  SubscriptionAcquisitionMode,
  SubscriptionEntry,
  SubscriptionEntryStatus,
  SubscriptionSchedule,
  SyncRun,
  UpdateSubscriptionRequest,
  AcquireResult,
  AcquisitionStatus,
  AnySettingsGroup,
  AuthorizedSource,
  CreateSourceRequest,
  Download,
  DownloadState,
  DownloadsResponse,
  ImportDecisionAction,
  ImportEntry,
  ImportAfterMatch,
  ImportEntryStatus,
  PlaylistImport,
  SettingsGroups,
  AddTracksRequest,
  AddTracksResponse,
  PublicArtworkLink,
  Album,
  AlbumDetail,
  AlbumSort,
  AllSettings,
  ApiTrack,
  Artist,
  ArtistDetail,
  AuditLogEntry,
  BrowseResponse,
  ChangePasswordRequest,
  CreateInviteRequest,
  CreateInviteResponse,
  CreateLibraryRootRequest,
  CreatePlaylistRequest,
  CreateUserRequest,
  ExportFormat,
  FavoriteTrackItem,
  FavoriteType,
  FolderFields,
  HistoryItem,
  Integration,
  Invite,
  InviteCheck,
  ItemList,
  LibraryRoot,
  LibraryStats,
  LoginRequest,
  MeResponse,
  Paginated,
  PatchQueueRequest,
  PlaybackEventRequest,
  PlaybackDiagnosticsRequest,
  PlaybackEventBatchRequest,
  PlaybackEventBatchResponse,
  PlaybackEventResponse,
  PlaybackQueue,
  Playlist,
  PlaylistEntry,
  PlaylistEntrySort,
  PlaylistFolder,
  PlaylistsResponse,
  Preferences,
  EqChain,
  EqPreset,
  TrackEq,
  TrackEqMode,
  TrackEqPage,
  PutQueueRequest,
  RegisterRequest,
  ReorderRequest,
  Role,
  Scan,
  ScanKind,
  SearchResults,
  ServiceKeys,
  SessionResponse,
  SettingsLimits,
  SetupAdminRequest,
  SetupStatus,
  SetupSummary,
  SystemInfo,
  SystemStatus,
  TrackSort,
  UpdateLibraryRootRequest,
  UpdateMeRequest,
  UpdatePlaylistRequest,
  UpdateUserRequest,
  User,
  UserSession,
  ModuleSummary,
  ModuleDetail,
  ManifestReport,
  RegistryModulePreview,
  ManifestSource,
  ModuleExtensions,
  UiPage,
  ModuleActionResult,
  ModuleAnalysisResult,
  ModuleFieldValue,
  ModuleLogEntry,
  HookDelivery,
  ModuleConnection,
  EventWebhook,
  EventTypeInfo,
  ModuleTargetType,
  CompilationImport,
  CompilationResult,
  CompilationChapterIn,
  CompilationProcessBody,
  CompilationOptions,
  CompilationDetectMethod,
  TracklistTimes,
  LibraryMove,
  ExternalDiscover,
  DiscoveryFeedback,
  DiscoveryFeedbackAction,
  ExternalDiscoveryPreferences,
  WishlistEntry,
  FollowedArtist,
  OriginalInfo,
  MissingOriginalsPage,
  MissingOriginalAction,
  MissingOriginalActionResult,
  DiscoveryCandidate,
  ExternalRecording,
  AcquisitionRule,
  AcquisitionRuleKind,
  DiscoverySources,
  RecordingVideos,
  ModuleRegistry,
  MeSubsonic,
  SubsonicAdminCredential,
  SubsonicCredentialCreated,
  SubsonicCredentialKind,
} from "./types";

const enc = encodeURIComponent;

export const systemApi = {
  info: () => api.get<SystemInfo>("/system/info"),
  status: () => api.get<SystemStatus>("/system/status"),
  integrations: () => api.get<ItemList<Integration>>("/integrations"),
};

export const setupApi = {
  status: () => api.get<SetupStatus>("/setup/status"),
  createAdmin: (body: SetupAdminRequest) => api.post<SessionResponse>("/setup/admin", body),
  summary: () => api.get<SetupSummary>("/setup/summary"),
  acknowledgeIntegrations: () => api.post<void>("/setup/integrations/ack"),
  complete: () => api.post<SetupSummary>("/setup/complete"),
};

export const authApi = {
  me: () => api.get<MeResponse>("/auth/me"),
  login: (body: LoginRequest) => api.post<SessionResponse>("/auth/login", body),
  logout: async () => {
    try {
      await api.post<void>("/auth/logout", undefined, { skipAuthRedirect: true });
    } finally {
      clearCsrfToken();
    }
  },
  refresh: () => api.post<SessionResponse>("/auth/refresh"),
  register: (body: RegisterRequest) => api.post<SessionResponse>("/auth/register", body),
  checkInvite: (token: string) => api.get<InviteCheck>(`/auth/invites/${enc(token)}`),
  sessions: () => api.get<ItemList<UserSession>>("/auth/sessions"),
  revokeSession: (id: string) => api.delete<void>(`/auth/sessions/${enc(id)}`),
  changePassword: (body: ChangePasswordRequest) => api.post<void>("/auth/password", body),
  /** The second sign-in step, after `two_factor_required`. */
  login2fa: (body: { challenge: string; code: string }) => api.post<SessionResponse>("/auth/login/2fa", body),
  twoFactor: () => api.get<TwoFactorStatus>("/auth/2fa"),
  twoFactorSetup: (password: string) => api.post<TwoFactorSetup>("/auth/2fa/setup", { password }),
  twoFactorEnable: (code: string) => api.post<{ recovery_codes: string[] }>("/auth/2fa/enable", { code }),
  twoFactorDisable: (password: string, code: string) => api.post<void>("/auth/2fa/disable", { password, code }),
  recoveryCodes: (password: string) => api.post<{ recovery_codes: string[] }>("/auth/2fa/recovery-codes", { password }),
  oidc: () => api.get<OidcStatus>("/auth/oidc"),
  oidcLink: () => api.post<{ url: string }>("/auth/oidc/link"),
  identities: () => api.get<ItemList<LinkedIdentity>>("/me/identities"),
  removeIdentity: (id: string) => api.delete<void>(`/me/identities/${enc(id)}`),
  /** Phase 26: demo mode (public). */
  demo: () => api.get<DemoInfo>("/auth/demo", { skipAuthRedirect: true }),
  /** Starts a temporary guest account → a session response like login. */
  startDemo: () => api.post<SessionResponse>("/auth/demo", undefined, { skipAuthRedirect: true }),
};

/** A plain link target (not a form post: the CSP's form-action applies to redirects). */
export function oidcStartUrl(next: string): string {
  return `/api/v1/auth/oidc/start?next=${encodeURIComponent(next)}`;
}

export const webhooksApi = {
  list: () => api.get<ItemList<Webhook>>("/me/webhooks"),
  create: (body: WebhookCreateRequest) => api.post<Webhook & { secret?: string | null }>("/me/webhooks", body),
  update: (id: string, body: Partial<Pick<WebhookCreateRequest, "name" | "url" | "categories">> & { enabled?: boolean }) =>
    api.patch<Webhook>(`/me/webhooks/${enc(id)}`, body),
  remove: (id: string) => api.delete<void>(`/me/webhooks/${enc(id)}`),
  test: (id: string) => api.post<WebhookTestResult>(`/me/webhooks/${enc(id)}/test`),
  newSecret: (id: string) => api.post<{ secret: string }>(`/me/webhooks/${enc(id)}/secret`),
};

export const adminApi = {
  overview: () => api.get<AdminOverview>("/admin/overview"),
  configExportUrl: "/api/v1/admin/config/export",
  backups: () => api.get<ItemList<Backup>>("/admin/backups"),
  backupNow: () => api.post<Backup>("/admin/backups"),
  backupDownloadUrl: (id: string) => `/api/v1/admin/backups/${enc(id)}/download`,
  deleteBackup: (id: string) => api.delete<void>(`/admin/backups/${enc(id)}`),
  update: () => api.get<UpdateStatus>("/admin/update"),
  checkUpdate: () => api.post<UpdateStatus>("/admin/update/check"),
};

export const meApi = {
  update: (body: UpdateMeRequest) => api.patch<User>("/me", body),
  preferences: () => api.get<Preferences>("/me/preferences"),
  updatePreferences: (body: Preferences) => api.put<Preferences>("/me/preferences", body),
  activity: () => api.get<ActivitySummary>("/me/activity"),
};

/** Phase 32: saved equalizer presets and songs' own EQs (the default EQ is in preferences.playback.eq). */
export const eqApi = {
  presets: () => api.get<ItemList<EqPreset>>("/me/eq-presets"),
  createPreset: (body: EqChain & { name: string }) => api.post<EqPreset>("/me/eq-presets", body),
  updatePreset: (id: string, body: Partial<EqChain> & { name?: string }) => api.patch<EqPreset>(`/me/eq-presets/${enc(id)}`, body),
  removePreset: (id: string) => api.delete<void>(`/me/eq-presets/${enc(id)}`),
  trackEqs: (params: { limit?: number; cursor?: string | null } = {}) =>
    api.get<TrackEqPage>("/me/track-eq", { query: { limit: params.limit, cursor: params.cursor } }),
  lookupTrackEqs: (ids: string[], signal?: AbortSignal) => api.get<ItemList<TrackEq>>("/me/track-eq/lookup", { query: { ids }, signal }),
  putTrackEq: (trackId: string, body: EqChain & { mode: TrackEqMode }) => api.put<TrackEq>(`/me/track-eq/${enc(trackId)}`, body),
  removeTrackEq: (trackId: string) => api.delete<void>(`/me/track-eq/${enc(trackId)}`),
};

export interface UsersQuery {
  q?: string;
  limit?: number;
  cursor?: string | null;
}

export const usersApi = {
  list: ({ q, limit, cursor }: UsersQuery = {}) =>
    api.get<Paginated<User>>("/users", { query: { q, limit, cursor } }),
  get: (id: string) => api.get<User>(`/users/${enc(id)}`),
  create: (body: CreateUserRequest) => api.post<User>("/users", body),
  update: (id: string, body: UpdateUserRequest) => api.patch<User>(`/users/${enc(id)}`, body),
  remove: (id: string) => api.delete<void>(`/users/${enc(id)}`),
  revokeSessions: (id: string) => api.post<void>(`/users/${enc(id)}/revoke-sessions`),
  disableTwoFactor: (id: string) => api.delete<void>(`/users/${enc(id)}/2fa`),
};

export const rolesApi = {
  list: () => api.get<ItemList<Role>>("/roles"),
};

export const invitesApi = {
  list: () => api.get<ItemList<Invite>>("/invites"),
  create: (body: CreateInviteRequest) => api.post<CreateInviteResponse>("/invites", body),
  revoke: (id: string) => api.delete<void>(`/invites/${enc(id)}`),
};

export const settingsApi = {
  all: () => api.get<AllSettings>("/settings"),
  get: <G extends AnySettingsGroup>(group: G) => api.get<SettingsGroups[G]>(`/settings/${group}`),
  put: <G extends AnySettingsGroup>(group: G, body: SettingsGroups[G]) =>
    api.put<SettingsGroups[G]>(`/settings/${group}`, body),
};

/** API keys of other services (system.manage). `save` changes only the names it lists; null or "" removes a saved key. */
export const serviceKeysApi = {
  get: () => api.get<ServiceKeys>("/settings/service-keys"),
  save: (values: Record<string, string | null>) => api.put<ServiceKeys>("/settings/service-keys", { values }),
};

export const libraryApi = {
  roots: () => api.get<ItemList<LibraryRoot>>("/library/roots"),
  createRoot: (body: CreateLibraryRootRequest) => api.post<LibraryRoot>("/library/roots", body),
  updateRoot: (id: string, body: UpdateLibraryRootRequest) =>
    api.patch<LibraryRoot>(`/library/roots/${enc(id)}`, body),
  deleteRoot: (id: string) => api.delete<void>(`/library/roots/${enc(id)}`),
  browse: (path?: string | null) => api.get<BrowseResponse>("/library/browse", { query: { path } }),
};

export interface AuditQuery {
  limit?: number;
  cursor?: string | null;
  action?: string;
}

export const auditApi = {
  list: ({ limit, cursor, action }: AuditQuery = {}) =>
    api.get<Paginated<AuditLogEntry>>("/admin/audit-logs", { query: { limit, cursor, action } }),
};

// ---------------------------------------------------------------------------
// Phase 2: scanning and browsing


export const limitsApi = {
  get: () => api.get<SettingsLimits>("/settings/limits"),
};

export const scansApi = {
  start: (body: { root_id: string | null; kind: ScanKind }) => api.post<Scan>("/library/scan", body),
  list: (limit = 20) => api.get<ItemList<Scan>>("/library/scans", { query: { limit } }),
  get: (id: string) => api.get<Scan>(`/library/scans/${enc(id)}`),
  cancel: (id: string) => api.post<Scan>(`/library/scans/${enc(id)}/cancel`),
  stats: () => api.get<LibraryStats>("/library/stats"),
};

export interface PageQuery {
  limit?: number;
  cursor?: string | null;
}

/** Browsing filters shared by /tracks and /albums (Phase 6a). */
export interface CatalogFilter {
  genre_id?: string;
  uncategorized?: boolean;
  era?: string;
  /** Phase 6c: a mood or activity id (tracks only). */
  mood_id?: string;
  /** Phase 6c: a BCP 47 code (tracks only). */
  language?: string;
  /** Phase 7a: a custom tag (tracks only). */
  tag_id?: string;
}

function artworkForm(file: File): FormData {
  const form = new FormData();
  form.append("file", file, file.name);
  return form;
}

export const tracksApi = {
  list: (q: PageQuery & CatalogFilter & { sort?: TrackSort; album_id?: string; artist_id?: string } = {}) =>
    api.get<Paginated<ApiTrack>>("/tracks", { query: { ...q } }),
  get: (id: string) => api.get<ApiTrack>(`/tracks/${enc(id)}`),
  /** Exactly these tracks, in this order (up to 200; unknown or hidden ids are left out). */
  byIds: (ids: string[]) => api.get<Paginated<ApiTrack>>("/tracks", { query: { ids } }),
  /** Phase 22: playlists that hold a track (with `editable`, only those you can add to). */
  playlists: (id: string, editable = false) => api.get<ItemList<Playlist>>(`/tracks/${enc(id)}/playlists`, { query: { editable } }),
  metadata: (id: string) => api.get<TrackMetadata>(`/tracks/${enc(id)}/metadata`),
  update: (id: string, body: TrackEditBody) => api.patch<TrackMetadata>(`/tracks/${enc(id)}`, body),
  bulkEdit: (body: BulkEditBody) => api.post<ChangeSet>("/tracks/bulk-edit", body),
  enrichment: (id: string) => api.get<Enrichment>(`/tracks/${enc(id)}/enrichment`),
  refreshEnrichment: (id: string) => api.post<Enrichment>(`/tracks/${enc(id)}/enrichment/refresh`),
  searchEnrichment: (id: string, q: { title?: string; artist?: string }, signal?: AbortSignal) =>
    api.get<ItemList<MbCandidate>>(`/tracks/${enc(id)}/enrichment/search`, { query: { ...q }, signal }),
  applyEnrichment: (id: string, body: { recording_id: string; release_id?: string | null }) =>
    api.post<Enrichment>(`/tracks/${enc(id)}/enrichment`, body),
  rejectEnrichment: (id: string) => api.delete<Enrichment>(`/tracks/${enc(id)}/enrichment`),
  analysis: (id: string) => api.get<TrackAnalysis>(`/tracks/${enc(id)}/analysis`),
  /** Phase 25: loudness bars for the waveform seek bar (404 until analyzed). */
  waveform: (id: string, signal?: AbortSignal) => api.get<Waveform>(`/tracks/${enc(id)}/waveform`, { signal }),
  /** `metered` (Phase 36): the connection is metered or saves data ("automatic" playback mode then uses data saver). */
  streamInfo: (id: string, q: { formats?: string; quality?: string; bitrate?: number; device_id?: string; metered?: boolean }, signal?: AbortSignal) =>
    api.get<StreamInfo>(`/tracks/${enc(id)}/stream-info`, { query: { ...q }, signal }),
  lyrics: (id: string) => api.get<Lyrics>(`/tracks/${enc(id)}/lyrics`),
  fetchLyrics: (id: string, force = false) => api.post<Lyrics>(`/tracks/${enc(id)}/lyrics/fetch`, undefined, { query: { force: force || undefined } }),
  saveLyrics: (id: string, body: { lrc?: string | null; plain?: string | null; instrumental?: boolean; language?: string | null }) =>
    api.put<Lyrics>(`/tracks/${enc(id)}/lyrics`, body),
  resetLyrics: (id: string) => api.delete<Lyrics>(`/tracks/${enc(id)}/lyrics`),
  lyricsOffset: (id: string, offsetMs: number) => api.put<Lyrics>(`/tracks/${enc(id)}/lyrics/offset`, { offset_ms: offsetMs }),
  /** Phase 32a: the lyrics the track could use (stored, the file's, LRCLIB's); nothing is saved. */
  lyricsCandidates: (id: string, refresh = false, signal?: AbortSignal) =>
    api.get<LyricsCandidates>(`/tracks/${enc(id)}/lyrics/candidates`, { query: { refresh: refresh || undefined }, signal }),
  /** Phase 32a: make a candidate (possibly retimed) the track's lyrics, with a timing offset. */
  chooseLyrics: (id: string, body: LyricsChoice) => api.post<Lyrics>(`/tracks/${enc(id)}/lyrics/choose`, body),
  /** Phase 28c: publish the lyrics to LRCLIB (public, permanent; sent in the background). */
  shareLyrics: (id: string) => api.post<LyricsContribution>(`/tracks/${enc(id)}/lyrics/share`),
  reportLyrics: (id: string, reason: string | null) => api.post<LyricsContribution>(`/tracks/${enc(id)}/lyrics/report`, { reason }),
  lyricsContributions: (id: string) => api.get<{ items: LyricsContribution[] }>(`/tracks/${enc(id)}/lyrics/contributions`),
  analyze: (id: string) => api.post<TrackAnalysis>(`/tracks/${enc(id)}/analysis`),
  acceptMood: (id: string, moodId: string) => api.post<void>(`/tracks/${enc(id)}/moods/${enc(moodId)}/accept`),
  dismissMood: (id: string, moodId: string) => api.post<void>(`/tracks/${enc(id)}/moods/${enc(moodId)}/dismiss`),
  clearMoodDecision: (id: string, moodId: string) => api.delete<void>(`/tracks/${enc(id)}/moods/${enc(moodId)}/decision`),
};

export const artworkApi = {
  /** A signed link to a cover that works without signing in, for places that load pictures themselves (a Discord status). */
  publicLink: (id: string) => api.get<PublicArtworkLink>(`/artwork/${enc(id)}/public-link`),
};

export const albumsApi = {
  list: (q: PageQuery & Omit<CatalogFilter, "uncategorized" | "mood_id" | "language" | "tag_id"> & { sort?: AlbumSort; artist_id?: string } = {}) =>
    api.get<Paginated<Album>>("/albums", { query: { ...q } }),
  /** Exactly these albums (up to 50), in this order; unknown ids are left out. */
  byIds: (ids: string[]) => api.get<Paginated<Album>>("/albums", { query: { ids } }),
  get: (id: string) => api.get<AlbumDetail>(`/albums/${enc(id)}`),
  metadata: (id: string) => api.get<EntityMetadata>(`/albums/${enc(id)}/metadata`),
  update: (id: string, body: AlbumEditBody) => api.patch<EntityMetadata>(`/albums/${enc(id)}`, body),
  setArtwork: (id: string, file: File) =>
    apiRequest<EntityMetadata>(`/albums/${enc(id)}/artwork`, { method: "PUT", formData: artworkForm(file) }),
  resetArtwork: (id: string) => api.delete<EntityMetadata>(`/albums/${enc(id)}/artwork`),
  merge: (targetId: string, sourceIds: string[]) => api.post<ChangeSet>(`/albums/${enc(targetId)}/merge`, { source_ids: sourceIds }),
};

export const artistsApi = {
  list: (q: PageQuery = {}) => api.get<Paginated<Artist>>("/artists", { query: { ...q } }),
  /** Exactly these artists (up to 50), in this order. */
  byIds: (ids: string[]) => api.get<Paginated<Artist>>("/artists", { query: { ids } }),
  get: (id: string) => api.get<ArtistDetail>(`/artists/${enc(id)}`),
  related: (id: string, limit = 12) => api.get<ItemList<RelatedArtist>>(`/artists/${enc(id)}/related`, { query: { limit } }),
  metadata: (id: string) => api.get<EntityMetadata>(`/artists/${enc(id)}/metadata`),
  update: (id: string, body: ArtistEditBody) => api.patch<EntityMetadata>(`/artists/${enc(id)}`, body),
  setArtwork: (id: string, file: File) =>
    apiRequest<EntityMetadata>(`/artists/${enc(id)}/artwork`, { method: "PUT", formData: artworkForm(file) }),
  resetArtwork: (id: string) => api.delete<EntityMetadata>(`/artists/${enc(id)}/artwork`),
  merge: (targetId: string, sourceIds: string[]) => api.post<ChangeSet>(`/artists/${enc(targetId)}/merge`, { source_ids: sourceIds }),
};

export const genresApi = {
  list: () => api.get<GenresResponse>("/genres"),
  get: (id: string) => api.get<Genre>(`/genres/${enc(id)}`),
  create: (body: { name: string; parent_id?: string | null; description?: string | null }) => api.post<Genre>("/genres", body),
  update: (id: string, body: { name?: string; parent_id?: string | null; description?: string | null; needs_review?: boolean }) =>
    api.patch<Genre>(`/genres/${enc(id)}`, body),
  remove: (id: string) => api.delete<{ ignored: string[] }>(`/genres/${enc(id)}`),
  merge: (targetId: string, sourceIds: string[]) => api.post<Genre>(`/genres/${enc(targetId)}/merge`, { source_ids: sourceIds }),
  addAlias: (id: string, alias: string) => api.post<Genre>(`/genres/${enc(id)}/aliases`, { alias }),
  ignore: (alias: string) => api.post<void>("/genres/ignored", { alias }),
  removeAlias: (alias: string) => api.delete<void>(`/genres/aliases/${enc(alias)}`),
};

export const duplicatesApi = {
  /** Tiers 1–3 without `tier`; `tier: 4` lists related versions. */
  list: (q: { status: "open" | "resolved"; tier?: DuplicateTier; limit?: number; offset?: number }) =>
    api.get<DuplicatesPage>("/library/duplicates", { query: { ...q } }),
  get: (id: string) => api.get<DuplicateGroup>(`/library/duplicates/${enc(id)}`),
  scan: () => api.post<void>("/library/duplicates/scan"),
  resolve: (id: string, body: ResolveDuplicateBody) => api.post<ResolveDuplicateResult>(`/library/duplicates/${enc(id)}/resolve`, body),
  /** Several groups at once: each keeps its suggested copy, or every track is kept. */
  resolveMany: (body: { group_ids: string[]; action: "keep_suggested" | "keep_both"; remove_files?: boolean }) =>
    api.post<BulkResolveResult>("/library/duplicates/resolve", body),
  /** Copies merges moved to the backup folder, and the folder in use. */
  backups: (q: { status?: "backed_up" | "restored"; limit?: number; offset?: number }) =>
    api.get<DuplicateBackupsPage>("/library/duplicates/backups", { query: { ...q } }),
  restore: (id: string) => api.post<DuplicateBackup>(`/library/duplicates/backups/${enc(id)}/restore`),
};

/** Phase 11: recognizing unidentified music (`metadata.edit`; fingerprints need `system.manage`). */
export const recognitionApi = {
  summary: () => api.get<RecognitionSummary>("/recognition/summary"),
  list: (q: { status?: RecognitionFilter; limit?: number; offset?: number }) =>
    api.get<ReviewPage<RecognitionJob>>("/recognition", { query: { ...q } }),
  queue: (body: { track_ids?: string[]; all_unidentified?: boolean }) => api.post<{ queued: number }>("/recognition/queue", body),
  get: (id: string) => api.get<RecognitionJob>(`/recognition/${enc(id)}`),
  apply: (id: string, candidate?: string) => api.post<RecognitionJob>(`/recognition/${enc(id)}/apply`, candidate ? { candidate } : {}),
  reject: (id: string) => api.post<RecognitionJob>(`/recognition/${enc(id)}/reject`),
  approve: (ids: string[]) => api.post<{ applied: number; skipped: number; skipped_ids: string[] }>("/recognition/approve", { ids }),
  /** Forget a job; it comes back only while the track is still unidentified, or when queued again. */
  remove: (id: string) => api.delete<void>(`/recognition/${enc(id)}`),
  fingerprints: () => api.get<FingerprintCounts>("/recognition/fingerprints/summary"),
  deleteFingerprints: (scope: "orphaned" | "all") => api.delete<{ deleted: number }>("/recognition/fingerprints", { query: { scope } }),
  /** Phase 23 (`library.view`): whether what the microphone hears can be identified here. */
  listening: () => api.get<RecognitionListening>("/recognition/listen"),
  /** Identify a few seconds recorded with the microphone; nothing is stored. */
  listen: (audio: Blob, filename: string, signal?: AbortSignal) => {
    const form = new FormData();
    form.append("audio", audio, filename);
    return apiRequest<ListenResult>("/recognition/listen", { method: "POST", formData: form, signal });
  },
};

/** Phase 12: the Sonara Inbox (`library.manage`). */
export const inboxApi = {
  status: () => api.get<InboxStatus>("/inbox/status"),
  run: (folder: InboxRunTarget = "all") => api.post<{ run_id: string }>("/inbox/run", { folder }),
  preview: (folder: InboxRunTarget = "all") => api.post<{ run_id: string }>("/inbox/preview", { folder }),
  runs: (q: { limit?: number; offset?: number } = {}) => api.get<ReviewPage<InboxRun>>("/inbox/runs", { query: { ...q } }),
  getRun: (id: string) => api.get<InboxRun>(`/inbox/runs/${enc(id)}`),
  items: (q: { run_id?: string; folder_id?: string; status?: string; reason?: string; limit?: number; offset?: number }) =>
    api.get<ReviewPage<InboxItem>>("/inbox/items", { query: { ...q } }),
  rollback: (id: string) => api.post<{ rolled_back: number; kept: number }>(`/inbox/runs/${enc(id)}/rollback`),
  /** Previews only (they also expire after 30 days). */
  deleteRun: (id: string) => api.delete<void>(`/inbox/runs/${enc(id)}`),
  retry: (id: string, body: InboxRetryBody) => api.post<InboxItem>(`/inbox/items/${enc(id)}/retry`, body),
  /** Import a quarantined file as one of its recognition candidates. */
  review: (id: string, body: InboxReviewBody) => api.post<InboxItem>(`/inbox/items/${enc(id)}/review`, body),
  restore: (id: string) => api.post<InboxItem>(`/inbox/items/${enc(id)}/restore`),
  deleteFile: (id: string) => api.delete<InboxItem>(`/inbox/items/${enc(id)}/file`),
  previewTemplate: (template: string, signal?: AbortSignal) =>
    api.post<{ examples: { track_id: string; title: string; path: string }[] }>("/inbox/templates/preview", { template }, { signal }),
  reasons: () => api.get<{ reasons: string[]; quarantine_reasons: string[] }>("/inbox/reasons"),
  folders: () => api.get<ItemList<InboxFolder>>("/inbox/folders"),
  createFolder: (body: InboxFolderBody & { name: string; path: string }) => api.post<InboxFolder>("/inbox/folders", body),
  updateFolder: (id: string, body: InboxFolderBody) => api.patch<InboxFolder>(`/inbox/folders/${enc(id)}`, body),
  /** Stops watching; files and the journal are kept. */
  deleteFolder: (id: string) => api.delete<void>(`/inbox/folders/${enc(id)}`),
};

/** Phase 13: Sonara Rewind (`library.stream`). Period keys are path-encoded (custom ranges contain “..”). */
export const rewindApi = {
  periods: (tz?: string) => api.get<RewindPeriods>("/rewind/periods", { query: { tz } }),
  archive: () => api.get<ItemList<RewindArchiveItem>>("/rewind/archive"),
  /** Phase 43: the stored Rewinds of one artist or genre. */
  scopedArchive: () => api.get<ItemList<RewindArchiveItem>>("/rewind/archive", { query: { scoped: true } }),
  /** `scope` (Phase 43): `artist:<id>` or `genre:<id>`; all listening without it. */
  report: (period: string, scope?: string) => api.get<RewindReport>(`/rewind/${enc(period)}`, { query: { scope } }),
  regenerate: (period: string, scope?: string) => api.post<RewindReport>(`/rewind/${enc(period)}/regenerate`, undefined, { query: { scope } }),
  playlists: (period: string) => api.get<RewindPlaylists>(`/rewind/${enc(period)}/playlists`),
  savePlaylist: (period: string, key: string, name?: string) =>
    api.post<{ playlist_id: string; name: string }>(`/rewind/${enc(period)}/playlists/${enc(key)}`, name ? { name } : {}),
  startQuiz: (body: { period?: string; difficulty: QuizDifficulty; count: number; time_bonus: boolean }) => api.post<RewindQuiz>("/rewind/quizzes", body),
  quiz: (id: string) => api.get<RewindQuiz>(`/rewind/quizzes/${enc(id)}`),
  /** Phase 27: one question; the next one's clock starts on the server the first time it is fetched. */
  question: (id: string, index: number) => api.get<QuizQuestion>(`/rewind/quizzes/${enc(id)}/questions/${index}`),
  answer: (id: string, body: { question: number; choice: number }) => api.post<QuizAnswerResult>(`/rewind/quizzes/${enc(id)}/answers`, body),
  finish: (id: string, leaderboard = false) => api.post<QuizFinishResult>(`/rewind/quizzes/${enc(id)}/finish`, { leaderboard }),
  achievements: () => api.get<RewindAchievements>("/rewind/achievements"),
  createChallenge: (body: { name: string; difficulty: QuizDifficulty; count: number; days: number }) => api.post<RewindChallenge>("/rewind/challenges", body),
  challenge: (code: string) => api.get<RewindChallenge>(`/rewind/challenges/${enc(code)}`),
  takeChallenge: (code: string) => api.post<RewindQuiz>(`/rewind/challenges/${enc(code)}/quiz`),
  leaderboard: (code: string) =>
    api.get<ItemList<{ rank: number; name: string; score: number; correct: number; questions: number }>>(`/rewind/challenges/${enc(code)}/leaderboard`),
};

/** Phase 14: Now Playing, public profile, API keys and widgets (signed-in sessions). */
export const developerApi = {
  nowPlaying: () => api.get<NowPlaying>("/me/now-playing"),
  recentlyPlayed: (limit = 20) => api.get<{ items: { played_at: string; track: ApiTrack | null }[] }>("/me/recently-played", { query: { limit } }),
  publicProfile: () => api.get<PublicProfile>("/me/public-profile"),
  savePublicProfile: (body: PublicProfileUpdate) => api.put<PublicProfile>("/me/public-profile", body),
  apiKeys: () => api.get<{ items: ApiKey[]; scopes: string[] }>("/me/api-keys"),
  createKey: (body: { name: string; scopes: string[]; expires_in_days?: number }) => api.post<ApiKey & { token: string }>("/me/api-keys", body),
  revokeKey: (id: string) => api.delete<ApiKey>(`/me/api-keys/${enc(id)}`),
  widgets: () => api.get<{ items: Widget[]; defaults: WidgetOptions; fonts: string[] }>("/me/widgets"),
  createWidget: (body: { name: string; options: WidgetOptions; allowed_domains: string[] }) => api.post<Widget>("/me/widgets", body),
  updateWidget: (id: string, body: Partial<{ name: string; options: WidgetOptions; allowed_domains: string[] }>) => api.patch<Widget>(`/me/widgets/${enc(id)}`, body),
  revokeWidget: (id: string) => api.delete<Widget>(`/me/widgets/${enc(id)}`),
  previewWidget: (options: WidgetOptions, signal?: AbortSignal) => api.post<{ svg: string; data: unknown }>("/me/widgets/preview", { options }, { signal }),
};

/** Phase 15: music services through one provider interface. */
export const servicesApi = {
  providers: () => api.get<ItemList<MusicProvider>>("/integrations/providers"),
  setEnabled: (id: string, enabled: boolean) => api.put<MusicProvider>(`/integrations/providers/${enc(id)}`, { enabled }),
  check: (id: string) => api.post<{ ok: boolean; error?: string | null; health: MusicProvider["health"] }>(`/integrations/providers/${enc(id)}/check`),
  search: (id: string, q: string, kind: "track" | "album" | "artist" = "track", signal?: AbortSignal) =>
    api.get<ItemList<ServiceTrack & Record<string, unknown>>>(`/integrations/providers/${enc(id)}/search`, { query: { q, kind, limit: 20 }, signal }),
  resolve: (url: string) => api.post<LinkPreview>("/integrations/resolve", { url }),
  importLink: (url: string, name?: string, afterMatch: ImportAfterMatch = "match") =>
    api.post<{ batch_id: string; name: string; source_type: string; total: number }>("/integrations/import", { url, ...(name ? { name } : {}), after_match: afterMatch }),
  identifiers: (trackId: string) => api.get<TrackIdentifiers>(`/tracks/${enc(trackId)}/identifiers`),
  importHistory: (username: string) => api.post<void>("/me/history/import", { provider: "listenbrainz", username }),
  historyStatus: () => api.get<{ status: HistoryImportStatus | null }>("/me/history/import"),
};

/** Phase 16: music videos. Uploads go through {@link uploadVideo} (with progress). */
export const videosApi = {
  forTrack: (trackId: string, includeRejected = false) => api.get<{ items: VideoLink[]; kinds: string[] }>(`/tracks/${enc(trackId)}/videos`, { query: { include_rejected: includeRejected || undefined } }),
  addLink: (trackId: string, body: { url: string; kind?: string; title?: string }) => api.post<{ items: VideoLink[] }>(`/tracks/${enc(trackId)}/videos`, body),
  match: (trackId: string) => api.post<void>(`/tracks/${enc(trackId)}/videos/match`),
  update: (trackId: string, videoId: string, body: Partial<{ status: string; sync_offset_ms: number; same_recording: boolean; is_default: boolean; kind: string }>) =>
    api.patch<{ items: VideoLink[] }>(`/tracks/${enc(trackId)}/videos/${enc(videoId)}`, body),
  unlink: (trackId: string, videoId: string) => api.delete<void>(`/tracks/${enc(trackId)}/videos/${enc(videoId)}`),
  review: () => api.get<{ items: { track_id: string; title: string; videos: VideoLink[] }[] }>("/videos/review"),
  get: (id: string) => api.get<Video>(`/videos/${enc(id)}`),
  /** Phase 43: the video was watched for its `counts_after_ms`. Not counted with the history off or in a private session. */
  played: (id: string) => api.post<{ counted: boolean }>(`/videos/${enc(id)}/plays`),
  download: (id: string) => api.post<{ job_id: string; state: string; created: boolean }>(`/videos/${enc(id)}/download`),
  scan: () => api.post<void>("/videos/scan"),
  summary: () => api.get<VideosSummary>("/videos"),
  preferences: () => api.get<VideoPreferences>("/me/video-preferences"),
  savePreferences: (body: Partial<VideoPreferences>) => api.put<VideoPreferences>("/me/video-preferences", body),
  /** Phase 23 (`library.manage`): FFmpeg's hardware encoders, the chosen one and the last fallback. */
  hardware: () => api.get<VideoHardware>("/videos/hardware"),
  captions: (id: string) => api.get<ItemList<VideoCaption>>(`/videos/${enc(id)}/captions`),
  /** WebVTT or SubRip (at most 2 MB) for a local or uploaded video (`metadata.edit`). */
  uploadCaption: (id: string, file: File, body: { language?: string; label?: string } = {}) => {
    const form = new FormData();
    form.append("file", file, file.name);
    if (body.language) form.append("language", body.language);
    if (body.label) form.append("label", body.label);
    return apiRequest<VideoCaption>(`/videos/${enc(id)}/captions`, { method: "POST", formData: form });
  },
  /** Uploaded captions only; sidecar and embedded ones follow their files (409). */
  deleteCaption: (id: string, captionId: string) => api.delete<void>(`/videos/${enc(id)}/captions/${enc(captionId)}`),
};

type DeepPartial<T> = { [K in keyof T]?: T[K] extends object ? DeepPartial<T[K]> : T[K] };

/** Phase 17: Your Library and the workspace (layouts, panels). Keys go in the query string. */
export const workspaceApi = {
  library: (q: { filter?: LibraryFilter; sort?: LibrarySort; q?: string; include_hidden?: boolean } = {}) =>
    api.get<{ filter: LibraryFilter; sort: LibrarySort; items: LibraryEntry[] }>("/me/library", { query: { ...q } }),
  move: (body: LibraryMove) => api.post<void>("/me/library/move", body),
  /** Add tracks, or an album's tracks, to Liked Songs (dropping them on Liked Songs). */
  like: (body: { track_ids: string[] } | { album_id: string }) => api.post<{ added: number }>("/me/library/liked", body),
  pin: (key: string) => api.put<void>("/me/library/pins", undefined, { query: { key } }),
  unpin: (key: string) => api.delete<void>("/me/library/pins", { query: { key } }),
  addItem: (key: string) => api.put<void>("/me/library/items", undefined, { query: { key } }),
  removeItem: (key: string) => api.delete<void>("/me/library/items", { query: { key } }),
  /** A divider line at the top level: next to an entry, or above the first unpinned one. */
  addDivider: (place: { before?: string; after?: string } = {}) => api.post<LibraryEntry>("/me/library/dividers", place),
  recent: (limit = 12) => api.get<ItemList<LibraryEntry>>("/me/library/recent", { query: { limit } }),
  destinations: () => api.get<ItemList<Destination>>("/me/library/destinations"),
  workspace: () => api.get<Workspace>("/me/workspace"),
  patchLayout: (patch: DeepPartial<WorkspaceLayout>) => api.patch<Workspace>("/me/workspace/layout", patch),
  applyPreset: (id: string) => api.post<Workspace>(`/me/workspace/presets/${enc(id)}/apply`),
  /** Returns the saved layout (not the Workspace). */
  createLayout: (body: { name: string; preset?: string; config?: WorkspaceLayout; activate?: boolean }) => api.post<Workspace["layouts"][number]>("/me/workspace/layouts", body),
  updateLayout: (id: string, body: { name?: string; config?: WorkspaceLayout }) => api.patch<Workspace>(`/me/workspace/layouts/${enc(id)}`, body),
  activateLayout: (id: string) => api.post<Workspace>(`/me/workspace/layouts/${enc(id)}/activate`),
  deleteLayout: (id: string) => api.delete<Workspace>(`/me/workspace/layouts/${enc(id)}`),
  setPanel: <P extends keyof WorkspacePanels>(panel: P, body: WorkspacePanels[P]) => api.put<Workspace>(`/me/workspace/panels/${panel}`, body),
};

/** Phase 18: recording versions, relationships and compositions. */
export const versionsApi = {
  types: () => api.get<ItemList<VersionType>>("/version-types"),
  createType: (body: { name: string; slug?: string; description?: string; category: string; same_performance: boolean; keywords?: string[] }) => api.post<VersionType>("/version-types", body),
  updateType: (slug: string, body: Partial<{ name: string; description: string; browsable: boolean; category: string; same_performance: boolean; keywords: string[] }>) =>
    api.patch<VersionType>(`/version-types/${enc(slug)}`, body),
  deleteType: (slug: string) => api.delete<void>(`/version-types/${enc(slug)}`),
  typeTracks: (slug: string, q: { limit?: number; cursor?: string | null } = {}) => api.get<Paginated<ApiTrack>>(`/version-types/${enc(slug)}/tracks`, { query: { ...q } }),
  forTrack: (id: string) => api.get<TrackVersions>(`/tracks/${enc(id)}/versions`),
  detect: (id: string) => api.post<unknown>(`/tracks/${enc(id)}/versions/detect`),
  setTypes: (id: string, types: string[]) => api.put<unknown>(`/tracks/${enc(id)}/version-types`, { types }),
  setCredits: (id: string, credits: { name: string; role: string; artist_id?: string | null }[]) => api.put<unknown>(`/tracks/${enc(id)}/credits`, { credits }),
  /** Phase 33: what was measured between two recordings, and the links between them. */
  compare: (id: string, other: string) => api.get<VersionCompare>(`/tracks/${enc(id)}/versions/compare`, { query: { other } }),
  setSource: (id: string, body: { source_title?: string | null; source_description?: string | null }) => api.put<TrackVersions>(`/tracks/${enc(id)}/source`, body),
  decideGenre: (id: string, genreId: string, status: "accepted" | "dismissed") => api.post<TrackVersions>(`/tracks/${enc(id)}/genre-suggestions/${enc(genreId)}`, { status }),
  unlockCredits: (id: string) => api.delete<void>(`/tracks/${enc(id)}/credits/lock`),
  link: (id: string, body: { kind: "recording_of" | "derived_from"; composition_id?: string; related_track_id?: string; new_composition?: { title: string; original_artist?: string } }) =>
    api.post<Relationship>(`/tracks/${enc(id)}/relationships`, body),
  setRelationship: (id: string, status: "confirmed" | "rejected") => api.patch<Relationship>(`/relationships/${enc(id)}`, { status }),
  removeRelationship: (id: string) => api.delete<void>(`/relationships/${enc(id)}`),
  review: (q: { limit?: number; offset?: number } = {}) =>
    api.get<{ relationships: Relationship[]; total: number; types: { track: ApiTrack; type: { slug: string; name?: string; confidence?: number | null; evidence?: unknown; sources?: VersionEvidence[] } }[] }>("/versions/review", { query: { ...q } }),
  reviewBulk: (relationship_ids: string[], status: "confirmed" | "rejected") => api.post<unknown>("/versions/review", { relationship_ids, status }),
  reviewType: (track_id: string, slug: string, status: "confirmed" | "rejected") => api.post<unknown>("/versions/review/types", { track_id, slug, status }),
  compositions: (q: { q?: string; genre_id?: string; limit?: number; cursor?: string | null } = {}) => api.get<Paginated<CompositionRef>>("/compositions", { query: { ...q } }),
  composition: (id: string) => api.get<CompositionDetail>(`/compositions/${enc(id)}`),
  createComposition: (body: { title: string; original_artist?: string; musicbrainz_work_id?: string; genre_ids?: string[]; original_track_id?: string }) =>
    api.post<CompositionDetail>("/compositions", body),
  updateComposition: (id: string, body: Record<string, unknown>) => api.patch<CompositionDetail>(`/compositions/${enc(id)}`, body),
  /** The body is the bare list of genre ids. */
  setCompositionGenres: (id: string, genre_ids: string[]) => api.put<CompositionDetail>(`/compositions/${enc(id)}/genres`, genre_ids),
  mergeComposition: (id: string, into: string) => api.post<unknown>(`/compositions/${enc(id)}/merge`, undefined, { query: { into } }),
  deleteComposition: (id: string) => api.delete<void>(`/compositions/${enc(id)}`),
  artist: (id: string) => api.get<ArtistVersions>(`/artists/${enc(id)}/versions`),
  preferences: () => api.get<VersionPreferences>("/me/version-preferences"),
  savePreferences: (body: VersionPreferences) => api.put<VersionPreferences>("/me/version-preferences", body),
  compositionStats: (query: Record<string, string | number | undefined>) => api.get<ItemList<CompositionStat>>("/statistics/compositions", { query }),
};

export const smartPlaylistsApi = {
  fields: () => api.get<SmartFieldCatalog>("/smart-playlists/fields"),
  templates: () => api.get<ItemList<SmartTemplate>>("/smart-playlists/templates"),
  preview: (body: SmartConfig, signal?: AbortSignal) => api.post<SmartPreview>("/smart-playlists/preview", body, { signal }),
  create: (body: CreateSmartPlaylistBody) => api.post<SmartPlaylist>("/smart-playlists", body),
  get: (id: string) => api.get<SmartPlaylist>(`/smart-playlists/${enc(id)}`),
  update: (id: string, body: SmartConfig) => api.put<SmartPlaylist>(`/smart-playlists/${enc(id)}`, body),
  refresh: (id: string) => api.post<SmartPlaylist>(`/smart-playlists/${enc(id)}/refresh`),
  reshuffle: (id: string) => api.post<SmartPlaylist>(`/smart-playlists/${enc(id)}/reshuffle`),
};

export const tagsApi = {
  list: () => api.get<ItemList<Tag>>("/tags"),
  create: (name: string) => api.post<Tag>("/tags", { name }),
  rename: (id: string, name: string) => api.patch<Tag>(`/tags/${enc(id)}`, { name }),
  remove: (id: string) => api.delete<void>(`/tags/${enc(id)}`),
  setTrackTags: (trackId: string, tagIds: string[]) => api.put<ItemList<Tag>>(`/tracks/${enc(trackId)}/tags`, { tag_ids: tagIds }),
  bulk: (body: { track_ids: string[]; add_tag_ids: string[]; remove_tag_ids: string[] }) => api.post<{ updated: number }>("/tracks/bulk-tags", body),
};

export const ratingsApi = {
  set: (trackId: string, rating: number) => api.put<void>(`/me/ratings/track/${enc(trackId)}`, { rating }),
  clear: (trackId: string) => api.delete<void>(`/me/ratings/track/${enc(trackId)}`),
};

export const moodsApi = {
  list: () => api.get<MoodsResponse>("/moods"),
  get: (id: string) => api.get<Mood>(`/moods/${enc(id)}`),
};

export const languagesApi = {
  list: () => api.get<ItemList<LanguageCount>>("/languages"),
};

export const erasApi = {
  list: () => api.get<ItemList<Era>>("/eras"),
};

export const metadataApi = {
  changes: (q: PageQuery & { entity_type?: "track" | "album" | "artist"; entity_id?: string } = {}) =>
    api.get<Paginated<ChangeSet>>("/metadata/changes", { query: { ...q } }),
  change: (id: string) => api.get<ChangeSetDetail>(`/metadata/changes/${enc(id)}`),
  undo: (id: string) => api.post<UndoResult>(`/metadata/changes/${enc(id)}/undo`),
  review: () => api.get<ReviewCounts>("/metadata/review"),
  reviewEnrichment: (q: { limit?: number; offset?: number } = {}) =>
    api.get<ReviewPage<ReviewEnrichmentItem>>("/metadata/review/enrichment", { query: { ...q } }),
  reviewMoods: (q: { limit?: number; offset?: number } = {}) => api.get<ReviewPage<ReviewMoodItem>>("/metadata/review/moods", { query: { ...q } }),
  enrichmentOverview: () => api.get<EnrichmentOverview>("/metadata/enrichment"),
  runEnrichment: () => api.post<void>("/metadata/enrichment/run"),
  queueEnrichment: (trackIds: string[]) => api.post<{ queued: number }>("/metadata/enrichment/refresh", { track_ids: trackIds }),
  analysisOverview: () => api.get<AnalysisOverview>("/metadata/analysis"),
  runAnalysis: () => api.post<void>("/metadata/analysis/run"),
};

export const searchApi = {
  search: (q: string, limit = 10, signal?: AbortSignal) =>
    api.get<SearchResults>("/search", { query: { q, limit }, signal }),
  extras: (q: string, limit = 50, signal?: AbortSignal) => api.get<SearchExtras>("/search/extras", { query: { q, limit }, signal }),
  suggest: (q: string, limit = 8, signal?: AbortSignal) => api.get<ItemList<SearchSuggestion>>("/search/suggest", { query: { q, limit }, signal }),
  recent: () => api.get<ItemList<string>>("/search/recent"),
  addRecent: (query: string) => api.post<ItemList<string>>("/search/recent", { query }),
  clearRecent: () => api.delete<void>("/search/recent"),
};

export const recommendationsApi = {
  home: (tzOffset: number, refresh = false) => api.get<HomeRecommendations>("/recommendations/home", { query: { tz_offset: tzOffset, refresh: refresh || undefined } }),
  mix: (id: string, tzOffset: number) => api.get<Mix>(`/mixes/${enc(id)}`, { query: { tz_offset: tzOffset } }),
  saveMix: (id: string, name?: string) => api.post<Playlist>(`/mixes/${enc(id)}/save`, name ? { name } : {}),
  refreshMixes: () => api.post<void>("/mixes/refresh"),
  hidden: () => api.get<ItemList<HiddenItem>>("/recommendations/hidden"),
  hide: (entityType: HiddenEntityType, entityId: string) => api.post<void>("/recommendations/hidden", { entity_type: entityType, entity_id: entityId }),
  unhide: (entityType: HiddenEntityType, entityId: string) => api.delete<void>(`/recommendations/hidden/${entityType}/${enc(entityId)}`),
};

export const radioApi = {
  /** `purpose` (Phase 43): `autoplay` goes on after a queue, `related` is a list to look at; Insights tells them apart. */
  track: (id: string, exclude: string[] = [], limit = 50, purpose?: "autoplay" | "related") => api.get<{ tracks: ApiTrack[] }>(`/radio/track/${enc(id)}`, { query: { limit, exclude, purpose } }),
  artist: (id: string, exclude: string[] = [], limit = 50) => api.get<{ tracks: ApiTrack[] }>(`/radio/artist/${enc(id)}`, { query: { limit, exclude } }),
};

// ---------------------------------------------------------------------------
// Phase 3: playlists, favorites, queue, history

export const playlistsApi = {
  list: () => api.get<PlaylistsResponse>("/playlists"),
  create: (body: CreatePlaylistRequest) => api.post<Playlist>("/playlists", body),
  get: (id: string) => api.get<Playlist>(`/playlists/${enc(id)}`),
  update: (id: string, body: UpdatePlaylistRequest) => api.patch<Playlist>(`/playlists/${enc(id)}`, body),
  remove: (id: string) => api.delete<void>(`/playlists/${enc(id)}`),
  entries: (
    id: string,
    q: PageQuery & { sort?: PlaylistEntrySort; direction?: "asc" | "desc"; q?: string; genre_id?: string; available?: boolean } = {},
  ) => api.get<Paginated<PlaylistEntry>>(`/playlists/${enc(id)}/entries`, { query: { ...q } }),
  addTracks: (id: string, body: AddTracksRequest) => api.post<AddTracksResponse>(`/playlists/${enc(id)}/tracks`, body),
  removeEntries: (id: string, entry_ids: string[], expected_version?: number) =>
    api.post<Playlist>(`/playlists/${enc(id)}/entries/remove`, { entry_ids, expected_version }),
  reorder: (id: string, body: ReorderRequest) => api.patch<Playlist>(`/playlists/${enc(id)}/order`, body),
  duplicate: (id: string, name?: string) => api.post<Playlist>(`/playlists/${enc(id)}/duplicate`, name ? { name } : {}),
  exportUrl: (id: string, format: ExportFormat) =>
    `/api/v1/playlists/${enc(id)}/export?format=${format}`,
  setCover: (id: string, file: File) => apiRequest<Playlist>(`/playlists/${enc(id)}/artwork`, { method: "PUT", formData: artworkForm(file) }),
  resetCover: (id: string) => api.delete<Playlist>(`/playlists/${enc(id)}/artwork`),
  merge: (id: string, body: { playlist_ids: string[]; skip_duplicates?: boolean; delete_sources?: boolean; expected_version?: number }) =>
    api.post<{ added: number; skipped_duplicates: number; deleted: string[]; playlist: Playlist }>(`/playlists/${enc(id)}/merge`, body),
  // Sharing and activity
  people: (q: string, signal?: AbortSignal) => api.get<ItemList<PlaylistPerson>>("/people", { query: { q, limit: 20 }, signal }),
  members: (id: string) => api.get<PlaylistMembers>(`/playlists/${enc(id)}/members`),
  setMember: (id: string, userId: string, body: MemberRequest) => api.put<PlaylistMembers>(`/playlists/${enc(id)}/members/${enc(userId)}`, body),
  removeMember: (id: string, userId: string) => api.delete<void>(`/playlists/${enc(id)}/members/${enc(userId)}`),
  activity: (id: string, cursor?: string | null) =>
    api.get<Paginated<PlaylistActivity>>(`/playlists/${enc(id)}/activity`, { query: { limit: 50, cursor: cursor ?? undefined } }),
};

export const notificationsApi = {
  list: (q: { unread?: boolean; category?: string; limit?: number; cursor?: string | null } = {}) =>
    api.get<NotificationsPage>("/notifications", { query: { unread: q.unread || undefined, category: q.category, limit: q.limit ?? 30, cursor: q.cursor ?? undefined } }),
  unreadCount: () => api.get<{ unread_count: number }>("/notifications/unread-count"),
  mark: (body: { ids?: string[]; all?: boolean; read?: boolean }) => api.post<{ unread_count: number }>("/notifications/read", body),
  remove: (id: string) => api.delete<void>(`/notifications/${enc(id)}`),
  clear: (readOnly: boolean) => api.delete<{ unread_count: number }>("/notifications", { query: { read_only: readOnly || undefined } }),
  settings: () => api.get<NotificationSettings>("/me/notification-settings"),
  saveSettings: (muted: string[]) => api.put<NotificationSettings>("/me/notification-settings", { muted }),
};

export const foldersApi = {
  create: (body: { name: string; parent_id?: string | null }) => api.post<PlaylistFolder>("/playlist-folders", body),
  rename: (id: string, name: string) => api.patch<PlaylistFolder>(`/playlist-folders/${enc(id)}`, { name }),
  remove: (id: string) => api.delete<void>(`/playlist-folders/${enc(id)}`),
};

export const favoritesApi = {
  like: (type: FavoriteType, id: string) => api.put<void>(`/me/favorites/${type}/${enc(id)}`),
  unlike: (type: FavoriteType, id: string) => api.delete<void>(`/me/favorites/${type}/${enc(id)}`),
  tracks: (q: PageQuery = {}) => api.get<Paginated<FavoriteTrackItem>>("/me/favorites/tracks", { query: { ...q } }),
  ids: (type: FavoriteType, ids: string[]) => {
    const params = new URLSearchParams();
    for (const id of ids) params.append("ids", id);
    return api.get<ItemList<string>>(`/me/favorites/${type}/ids?${params.toString()}`);
  },
};

export const playbackApi = {
  queue: () => api.get<PlaybackQueue>("/playback/queue"),
  putQueue: (body: PutQueueRequest, options?: { keepalive?: boolean }) =>
    api.put<PlaybackQueue>("/playback/queue", body, { ...options, skipAuthRedirect: options?.keepalive }),
  patchQueue: (body: PatchQueueRequest, options?: { keepalive?: boolean }) =>
    api.patch<PlaybackQueue>("/playback/queue", body, { ...options, skipAuthRedirect: options?.keepalive }),
  /** Listening reports are best-effort: a 401 here never redirects. */
  event: (body: PlaybackEventRequest, options?: { keepalive?: boolean }) =>
    api.post<PlaybackEventResponse>("/playback/events", body, { ...options, skipAuthRedirect: true }),
  /** Plays that waited on this device (Phase 43). */
  events: (body: PlaybackEventBatchRequest) =>
    api.post<PlaybackEventBatchResponse>("/playback/events/batch", body, { skipAuthRedirect: true }),
  diagnostics: (body: PlaybackDiagnosticsRequest, options?: { keepalive?: boolean }) =>
    api.post<{ recorded: boolean }>("/playback/diagnostics", body, { ...options, skipAuthRedirect: true }),
};

/** Devices and Sonara Connect (the live socket is in lib/connect). */
export const devicesApi = {
  list: () => api.get<ItemList<Device>>("/devices"),
  /** Phase 43: with the ones past the 50 listed (`hidden`). */
  listAll: () => api.get<ItemList<Device>>("/devices", { query: { include_hidden: true } }),
  create: (body: DeviceCreateRequest) => api.post<Device>("/devices", body),
  update: (id: string, body: DeviceUpdateRequest) => api.patch<Device>(`/devices/${enc(id)}`, body),
  remove: (id: string) => api.delete<void>(`/devices/${enc(id)}`),
  connect: () => api.get<ConnectStatus>("/playback/connect"),
  transfer: (deviceId: string, play = true) => api.post<ConnectStatus>("/playback/transfer", { device_id: deviceId, play }),
};

export const historyApi = {
  list: (q: PageQuery = {}) => api.get<Paginated<HistoryItem>>("/me/history", { query: { ...q } }),
  /** Everything, or only plays that started at or after `since`. */
  clear: (since?: Date) => api.delete<void>("/me/history", { query: { since: since?.toISOString() } }),
  exportUrl: "/api/v1/me/export",
};

const period = (p: StatsPeriodQuery) => ({ range: p.range, year: p.year, month: p.month, tz: p.tz });

export const statisticsApi = {
  overview: (p: StatsPeriodQuery) => api.get<StatsOverview>("/statistics/overview", { query: period(p) }),
  tracks: (p: StatsPeriodQuery, order: "plays" | "time" | "skips" = "plays", limit = 50) =>
    api.get<ItemList<TrackStat>>("/statistics/tracks", { query: { ...period(p), order, limit } }),
  artists: (p: StatsPeriodQuery, limit = 50) => api.get<ItemList<ArtistStat>>("/statistics/artists", { query: { ...period(p), limit } }),
  albums: (p: StatsPeriodQuery, limit = 50) => api.get<ItemList<AlbumStat>>("/statistics/albums", { query: { ...period(p), limit } }),
  genres: (p: StatsPeriodQuery, limit = 50) => api.get<GenreStats>("/statistics/genres", { query: { ...period(p), limit } }),
  history: (p: StatsPeriodQuery, bucket: HistoryBucket) => api.get<StatsHistory>("/statistics/history", { query: { ...period(p), bucket } }),
  discoveries: (p: StatsPeriodQuery, limit = 50) => api.get<ItemList<Discovery>>("/statistics/discoveries", { query: { ...period(p), limit } }),
};

// ---------------------------------------------------------------------------
// Phase 4: imports and acquisition

export const importsApi = {
  list: () => api.get<ItemList<PlaylistImport>>("/imports"),
  get: (id: string) => api.get<PlaylistImport>(`/imports/${enc(id)}`),
  entries: (id: string, q: PageQuery & { status?: ImportEntryStatus | null } = {}) =>
    api.get<Paginated<ImportEntry>>(`/imports/${enc(id)}/entries`, { query: { ...q } }),
  uploadFile: (file: File, name?: string, afterMatch: ImportAfterMatch = "match") => {
    const form = new FormData();
    form.append("file", file, file.name);
    if (name) form.append("name", name);
    form.append("after_match", afterMatch);
    return apiRequest<ItemList<PlaylistImport>>("/imports/file", { method: "POST", formData: form });
  },
  text: (body: { name: string; text: string; after_match?: ImportAfterMatch }) => api.post<PlaylistImport>("/imports/text", body),
  youtube: (body: { url: string; name?: string; limit?: number; after_match?: ImportAfterMatch }) => api.post<PlaylistImport>("/imports/youtube", body),
  /** Import a Spotify playlist by link through the user’s Spotify connection. */
  spotify: (body: { url: string; name?: string; after_match?: ImportAfterMatch } & FolderFields) => api.post<PlaylistImport>("/imports/spotify", body),
  decide: (id: string, entryId: string, body: { action: ImportDecisionAction; track_id?: string }) =>
    api.post<ImportEntry>(`/imports/${enc(id)}/entries/${enc(entryId)}/decision`, body),
  approve: (id: string, minScore?: number) =>
    api.post<PlaylistImport>(`/imports/${enc(id)}/approve`, minScore === undefined ? {} : { min_score: minScore }),
  /** Creates the playlist. Folder fields, when given, replace the folder chosen at import (`folder_id: null` = top level). */
  apply: (id: string, name?: string, folder?: FolderFields) =>
    api.post<{ import: PlaylistImport; playlist: Playlist }>(`/imports/${enc(id)}/apply`, { ...(name ? { name } : {}), ...folder }),
  retry: (id: string) => api.post<PlaylistImport>(`/imports/${enc(id)}/retry`),
  cancel: (id: string) => api.post<PlaylistImport>(`/imports/${enc(id)}/cancel`),
  /** Deletes the import and its entries; a playlist created from it is kept. */
  remove: (id: string) => api.delete<void>(`/imports/${enc(id)}`),
  acquire: (id: string, body: { entry_ids?: string[]; all_unmatched?: boolean }) =>
    api.post<AcquireResult>(`/imports/${enc(id)}/acquire`, body),
  /** Search YouTube for entries not in the library (optionally downloading confident matches). */
  find: (id: string, body: { entry_ids?: string[]; all_unmatched?: boolean; download?: boolean }) =>
    api.post<{ searching: number; import: PlaylistImport }>(`/imports/${enc(id)}/find`, body),
  acquireEntry: (id: string, entryId: string, url: string) =>
    api.post<Download>(`/imports/${enc(id)}/entries/${enc(entryId)}/acquire`, { url }),
};

export const acquisitionApi = {
  status: () => api.get<AcquisitionStatus>("/acquisition/status"),
  sources: () => api.get<ItemList<AuthorizedSource>>("/acquisition/sources"),
  createSource: (body: CreateSourceRequest) => api.post<AuthorizedSource>("/acquisition/sources", body),
  revokeSource: (id: string) => api.delete<void>(`/acquisition/sources/${enc(id)}`),
};

export const downloadsApi = {
  list: (states?: readonly DownloadState[]) =>
    api.get<DownloadsResponse>("/downloads", { query: { state: states ? [...states] : undefined, limit: 500 } }),
  get: (id: string) => api.get<Download>(`/downloads/${enc(id)}`),
  create: (body: { url: string; playlist_id?: string | null; priority?: number }) => api.post<Download>("/downloads", body),
  approve: (id: string) => api.post<Download>(`/downloads/${enc(id)}/approve`),
  cancel: (id: string) => api.post<Download>(`/downloads/${enc(id)}/cancel`),
  retry: (id: string) => api.post<Download>(`/downloads/${enc(id)}/retry`),
  priority: (id: string, priority: number) => api.patch<Download>(`/downloads/${enc(id)}/priority`, { priority }),
  retryFailed: () => api.post<unknown>("/downloads/retry-failed"),
  clear: () => api.post<unknown>("/downloads/clear"),
  clearAll: () => api.post<unknown>("/downloads/clear-all"),
  bulk: (body: { action: "cancel" | "retry" | "remove" | "approve"; ids?: string[]; states?: DownloadState[] }) =>
    api.post<{ affected: number }>("/downloads/bulk", body),
  pause: () => api.post<unknown>("/downloads/pause"),
  resume: () => api.post<unknown>("/downloads/resume"),
};

// ---------------------------------------------------------------------------
// Phase 5: subscriptions

export const subscriptionsApi = {
  list: () => api.get<ItemList<Subscription>>("/subscriptions"),
  get: (id: string) => api.get<Subscription>(`/subscriptions/${enc(id)}`),
  create: (body: CreateSubscriptionRequest) => api.post<Subscription>("/subscriptions", body),
  update: (id: string, body: UpdateSubscriptionRequest) => api.patch<Subscription>(`/subscriptions/${enc(id)}`, body),
  remove: (id: string, keepPlaylist: boolean) =>
    api.delete<void>(`/subscriptions/${enc(id)}`, { query: { keep_playlist: keepPlaylist } }),
  sync: (id: string) => api.post<SyncRun>(`/subscriptions/${enc(id)}/sync`),
  /** Check every one of your subscriptions now. */
  syncAll: () => api.post<{ queued: number; running: number }>("/subscriptions/sync-all"),
  /** The schedule new subscriptions start with. */
  /** `behaviours` / `acquisition_mode`: what the person's monitoring profile does with a new playlist (Phase 37). */
  defaults: () =>
    api.get<{
      schedule: SubscriptionSchedule;
      cron: string | null;
      behaviours?: ("notify" | "discovery_playlist" | "wishlist" | "acquire")[];
      acquisition_mode?: SubscriptionAcquisitionMode | null;
    }>("/subscriptions/defaults"),
  /** Administrators: give every subscription on the server this schedule. */
  applySchedule: (body: { schedule: SubscriptionSchedule; cron?: string | null }) => api.post<{ updated: number }>("/subscriptions/apply-schedule", body),
  history: (id: string) => api.get<ItemList<SyncRun>>(`/subscriptions/${enc(id)}/history`),
  entries: (id: string, status?: SubscriptionEntryStatus | null) =>
    api.get<ItemList<SubscriptionEntry>>(`/subscriptions/${enc(id)}/entries`, { query: { status } }),
  /** Download a chosen candidate (e.g. one of found_candidates) for an item. */
  acquireEntry: (id: string, entryId: string, url: string) =>
    api.post<SubscriptionEntry>(`/subscriptions/${enc(id)}/entries/${enc(entryId)}/acquire`, { url }),
};

// ---------------------------------------------------------------------------
// Spotify integration

export const spotifyApi = {
  status: () => api.get<SpotifyStatus>("/integrations/spotify"),
  authorize: () => api.post<{ authorize_url: string }>("/integrations/spotify/authorize"),
  /** Paste fallback: the full redirect address from the browser. */
  complete: (url: string) => api.post<SpotifyStatus>("/integrations/spotify/complete", { url }),
  disconnect: () => api.delete<void>("/integrations/spotify"),
  playlists: () => api.get<ItemList<SpotifyPlaylist>>("/integrations/spotify/playlists"),
};

/** Phase 24: a person's own TIDAL account (OAuth with PKCE; metadata only). Import playlists with servicesApi.importLink. */
export const tidalApi = {
  status: () => api.get<TidalStatus>("/integrations/tidal"),
  authorize: () => api.post<{ authorize_url: string }>("/integrations/tidal/authorize"),
  /** Paste fallback: the full address the browser ended on. */
  complete: (url: string) => api.post<TidalStatus>("/integrations/tidal/complete", { url }),
  disconnect: () => api.delete<void>("/integrations/tidal"),
  playlists: () => api.get<ItemList<TidalPlaylist>>("/integrations/tidal/playlists"),
};

/** Phase 19: modules (administration needs system.manage; extensions are for everyone). */
export const modulesApi = {
  list: () => api.get<ItemList<ModuleSummary>>("/modules"),
  validate: (body: ManifestSource) => api.post<ManifestReport>("/modules/validate", body),
  /** `secret`: the one the module was started with (SONARA_MODULE_SECRET), when it has its own (Phase 27). */
  register: (body: ManifestSource, secret?: string) => api.post<ModuleDetail>("/modules", secret ? { ...body, secret } : body),
  /** Phase 27: use the secret the module was started with; an enabled module is activated again. */
  setSecret: (id: string, secret: string) => api.put<{ warning: string | null }>(`/modules/${enc(id)}/secret`, { secret }),
  /** Phase 27: analysis results modules stored for a track, next to Sonara's own. */
  analysisResults: (trackId: string) => api.get<ItemList<ModuleAnalysisResult>>(`/tracks/${enc(trackId)}/analysis/modules`),
  get: (id: string) => api.get<ModuleDetail>(`/modules/${enc(id)}`),
  decide: (id: string, body: { grant: string[]; deny: string[] }) => api.post<ModuleDetail>(`/modules/${enc(id)}/permissions`, body),
  enable: (id: string) => api.post<{ module: ModuleDetail; warning: string | null }>(`/modules/${enc(id)}/enable`),
  disable: (id: string) => api.post<ModuleDetail>(`/modules/${enc(id)}/disable`),
  configure: (id: string, values: Record<string, unknown>) => api.put<{ config: Record<string, unknown>; warning: string | null }>(`/modules/${enc(id)}/config`, values),
  reload: (id: string) => api.post<{ health: string; warning: string | null; update_available: string | null }>(`/modules/${enc(id)}/reload`),
  update: (id: string, body: ManifestSource) => api.post<ModuleDetail>(`/modules/${enc(id)}/update`, body),
  health: (id: string) => api.post<{ health: string; detail: string | null }>(`/modules/${enc(id)}/health`),
  connection: (id: string) => api.get<ModuleConnection>(`/modules/${enc(id)}/connection`),
  logs: (id: string, limit = 100) => api.get<ItemList<ModuleLogEntry>>(`/modules/${enc(id)}/logs`, { query: { limit } }),
  deliveries: (id: string, limit = 50) => api.get<ItemList<HookDelivery>>(`/modules/${enc(id)}/deliveries`, { query: { limit } }),
  remove: (id: string, removeData: boolean) => api.delete<void>(`/modules/${enc(id)}`, { query: { remove_data: removeData } }),
  extensions: () => api.get<ItemList<ModuleExtensions>>("/modules/extensions"),
  /** `source` starts with "/" (as declared in the manifest). */
  ui: (id: string, source: string, signal?: AbortSignal) =>
    api.get<UiPage>(`/modules/${enc(id)}/ui/${source.replace(/^\/+/, "").split("/").map(enc).join("/")}`, { signal }),
  /** Phase 26: a slot item's blocks for its context (exactly the slot's own context parameter, or none). */
  slot: (id: string, item: string, context: Partial<Record<ModuleSlotContext, string>>, signal?: AbortSignal) =>
    api.get<UiPage>(`/modules/${enc(id)}/slots/${enc(item)}`, { query: context, signal }),
  /** Phase 26: marks and ranges on the seek bar for the track being played. */
  markers: (id: string, item: string, trackId: string, signal?: AbortSignal) =>
    api.get<MarkerSet>(`/modules/${enc(id)}/markers/${enc(item)}`, { query: { track_id: trackId }, signal }),
  action: (id: string, action: string, body: { target_type?: ModuleTargetType; target_ids?: string[]; value?: string | null }) =>
    api.post<ModuleActionResult>(`/modules/${enc(id)}/actions/${enc(action)}`, body),
  fields: (entityType: "track" | "album" | "artist", id: string) => api.get<ItemList<ModuleFieldValue>>(`/modules/fields/${entityType}/${enc(id)}`),
  setField: (moduleId: string, field: string, entityType: "track" | "album" | "artist", id: string, value: string | null) =>
    api.put<void>(`/modules/${enc(moduleId)}/fields/${enc(field)}/${entityType}/${enc(id)}`, { value }),
  /** Phase 22: the module directories (official and community). Nothing is ever installed by itself. */
  registry: () => api.get<ModuleRegistry>("/modules/registry"),
  refreshRegistry: () => api.post<ModuleRegistry>("/modules/registry/refresh"),
  /** What a release asks for before installing it (downloaded and checked; nothing is registered). */
  previewFromRegistry: (id: string, q: { version?: string; directory?: "registry" | "official" | "community" } = {}) =>
    api.get<RegistryModulePreview>(`/modules/registry/${enc(id)}/preview`, { query: q }),
  /** Without `directory`, the first directory listing the module (the Sonara registry first). */
  installFromRegistry: (id: string, body: { version?: string; directory?: "registry" | "official" | "community" }) =>
    api.post<{ action: "installed" | "updated"; module: ModuleDetail }>(`/modules/registry/${enc(id)}/install`, body),
  sharing: () => api.get<{ share_activity: boolean }>("/me/module-sharing"),
  setSharing: (share_activity: boolean) => api.put<{ share_activity: boolean }>("/me/module-sharing", { share_activity }),
};

/** Phase 19: your own event webhooks. */
export const eventWebhooksApi = {
  events: () => api.get<ItemList<EventTypeInfo>>("/me/event-webhooks/events"),
  list: () => api.get<ItemList<EventWebhook>>("/me/event-webhooks"),
  create: (body: { name: string; url: string; event_types: string[] }) => api.post<EventWebhook>("/me/event-webhooks", body),
  update: (id: string, body: { name?: string; url?: string; event_types?: string[]; enabled?: boolean }) => api.patch<EventWebhook>(`/me/event-webhooks/${enc(id)}`, body),
  remove: (id: string) => api.delete<void>(`/me/event-webhooks/${enc(id)}`),
  test: (id: string) => api.post<{ ok: boolean; status: number | null; error: string | null }>(`/me/event-webhooks/${enc(id)}/test`),
  deliveries: (id: string, limit = 50) => api.get<ItemList<HookDelivery>>(`/me/event-webhooks/${enc(id)}/deliveries`, { query: { limit } }),
};

/** Phase 20: the compilation importer (imports.create). */
export const compilationsApi = {
  list: () => api.get<ItemList<CompilationImport>>("/compilations"),
  create: (body: { track_id: string } | { url: string }, name?: string) => api.post<CompilationImport>("/compilations", { ...body, ...(name ? { name } : {}) }),
  get: (id: string) => api.get<CompilationImport>(`/compilations/${enc(id)}`),
  options: () => api.get<CompilationOptions>("/compilations/options"),
  update: (id: string, body: { name?: string; album?: string | null; album_artist?: string | null; same_artist?: boolean }) => api.patch<CompilationImport>(`/compilations/${enc(id)}`, body),
  saveChapters: (id: string, chapters: CompilationChapterIn[]) => api.put<CompilationResult>(`/compilations/${enc(id)}/chapters`, { chapters }),
  parse: (id: string, text: string, format: "auto" | "timestamps" | "cue" | "json", times: TracklistTimes = "auto") => api.post<CompilationResult>(`/compilations/${enc(id)}/parse`, { text, format, times }),
  fromProvider: (id: string, provider: string) => api.post<CompilationResult>(`/compilations/${enc(id)}/from-provider`, { provider }),
  fromSource: (id: string, kind: "chapters" | "cue" | "description") => api.post<CompilationResult>(`/compilations/${enc(id)}/from-source`, { kind }),
  detect: (id: string, body: { method: CompilationDetectMethod; album_id?: string; durations_ms?: number[]; noise_db?: number; min_silence_ms?: number; min_length_s?: number }) =>
    api.post<CompilationResult>(`/compilations/${enc(id)}/detect`, body),
  process: (id: string, body: CompilationProcessBody) => api.post<CompilationImport>(`/compilations/${enc(id)}/process`, body),
  materialize: (id: string, root_id?: string | null) => api.post<CompilationImport>(`/compilations/${enc(id)}/materialize`, { root_id: root_id ?? null }),
  cancel: (id: string) => api.post<CompilationImport>(`/compilations/${enc(id)}/cancel`),
  remove: (id: string, removeVirtualTracks: boolean) => api.delete<void>(`/compilations/${enc(id)}`, { query: { remove_virtual_tracks: removeVirtualTracks } }),
};

/** Phase 21: external discovery, the wishlist, following, original recordings and acquisition rules. */
export const discoveryApi = {
  external: () => api.get<ExternalDiscover>("/discover/external"),
  refresh: () => api.post<{ queued: boolean }>("/discover/external/refresh"),
  feedback: (body: { subject: "recording" | "artist" | "genre"; key: string; action: DiscoveryFeedbackAction; label?: string | null }) => api.post<void>("/discover/external/feedback", body),
  listFeedback: () => api.get<ItemList<DiscoveryFeedback>>("/discover/external/feedback"),
  undoFeedback: (id: string) => api.delete<void>(`/discover/external/feedback/${enc(id)}`),
  preferences: () => api.get<ExternalDiscoveryPreferences>("/me/discovery-preferences"),
  savePreferences: (body: ExternalDiscoveryPreferences) => api.put<ExternalDiscoveryPreferences>("/me/discovery-preferences", body),
  wishlist: (status?: string) => api.get<ItemList<WishlistEntry>>("/me/wishlist", { query: { status } }),
  addWishlist: (body: { recording_id: string; note?: string | null } | { title: string; artists: string[]; album?: string | null; note?: string | null }) => api.post<WishlistEntry>("/me/wishlist", body),
  updateWishlist: (id: string, body: { note?: string | null; status?: "interested" | "dismissed" }) => api.patch<WishlistEntry>(`/me/wishlist/${enc(id)}`, body),
  removeWishlist: (id: string) => api.delete<void>(`/me/wishlist/${enc(id)}`),
  findSource: (id: string) => api.post<WishlistEntry>(`/me/wishlist/${enc(id)}/find-source`),
  acquire: (id: string, url?: string | null) => api.post<WishlistEntry>(`/me/wishlist/${enc(id)}/acquire`, { url: url ?? null }),
  following: () => api.get<ItemList<FollowedArtist>>("/me/following"),
  follow: (body: { artist_id: string } | { name: string; provider?: string | null; external_id?: string | null; artwork_url?: string | null }) => api.post<FollowedArtist>("/me/following", body),
  unfollow: (id: string) => api.delete<void>(`/me/following/${enc(id)}`),
  original: (trackId: string) => api.get<OriginalInfo>(`/tracks/${enc(trackId)}/original`),
  searchOriginal: (trackId: string) => api.post<OriginalInfo>(`/tracks/${enc(trackId)}/original/search`),
  originalAction: (trackId: string, action: "wishlist" | "acquire" | "dismiss" | "always" | "confirm" | "reject" | "ignore" | "unignore", candidateId?: string) =>
    api.post<OriginalInfo>(`/tracks/${enc(trackId)}/original/action`, { action, candidate_id: candidateId ?? null }),
  /** Search the enabled services with your own words to choose the original by hand (`metadata.edit`; unfiltered). */
  lookupOriginal: (trackId: string, q: string) => api.post<ItemList<ExternalRecording>>(`/tracks/${enc(trackId)}/original/lookup`, { q }),
  /** Choose the original by hand: a library track, a recording from a lookup, or a link to a track on a service. */
  chooseOriginal: (trackId: string, choice: { track_id: string } | { recording_id: string } | { url: string }) =>
    api.post<OriginalInfo>(`/tracks/${enc(trackId)}/original/choose`, choice),
  externalVersions: (trackId: string) => api.get<ItemList<DiscoveryCandidate>>(`/tracks/${enc(trackId)}/versions/external`),
  /** Phase 33: search the services now for other versions of a track's song (for you). */
  searchVersions: (trackId: string, body: { version_types?: string[]; limit?: number } = {}) =>
    api.post<ItemList<DiscoveryCandidate>>(`/tracks/${enc(trackId)}/versions/search`, body),
  /** Phase 33: versions whose original isn't in the library (§48.12). */
  missingOriginals: (query: { status?: string; version_type?: string; q?: string; limit?: number; offset?: number } = {}) =>
    api.get<MissingOriginalsPage>("/library/missing-originals", { query }),
  missingOriginalsAction: (trackIds: string[], action: MissingOriginalAction) =>
    api.post<ItemList<MissingOriginalActionResult>>("/library/missing-originals/actions", { track_ids: trackIds, action }),
  /** Phase 27: which services can feed Discover, and which signals (languages, eras…) an enabled one supplies. */
  sources: () => api.get<DiscoverySources>("/discover/external/sources"),
  recordingVideos: (recordingId: string) => api.get<RecordingVideos>(`/discover/external/recordings/${enc(recordingId)}/videos`),
  addExternalEntry: (playlistId: string, recordingId: string) =>
    api.post<{ entry_id: string; in_library: boolean; playlist_id: string }>(`/playlists/${enc(playlistId)}/external-entries`, { recording_id: recordingId }),
  rules: () => api.get<ItemList<AcquisitionRule>>("/discover/acquisition-rules"),
  createRule: (body: { name: string; kind: AcquisitionRuleKind; config: { limit_per_week: number; genres?: string[]; min_score?: number; catalogs?: string[] }; enabled: boolean }) =>
    api.post<AcquisitionRule>("/discover/acquisition-rules", body),
  updateRule: (id: string, body: { name?: string; config?: Record<string, unknown>; enabled?: boolean }) => api.patch<AcquisitionRule>(`/discover/acquisition-rules/${enc(id)}`, body),
  deleteRule: (id: string) => api.delete<void>(`/discover/acquisition-rules/${enc(id)}`),
  runRule: (id: string) => api.post<Record<string, number>>(`/discover/acquisition-rules/${enc(id)}/run`),
};

/** Phase 25: installed themes (everyone chooses; administrators install, switch off and remove). */
export const themesApi = {
  list: () => api.get<ThemesResponse>("/themes"),
  get: (id: string) => api.get<Theme>(`/themes/${enc(id)}`),
  check: (theme: unknown) => api.post<ThemeCheckResult>("/themes/check", { theme }),
  install: (theme: unknown) => api.post<{ action: "installed" | "updated"; theme: Theme }>("/themes", { theme }),
  setEnabled: (id: string, enabled: boolean) => api.patch<Theme>(`/themes/${enc(id)}`, { enabled }),
  remove: (id: string) => api.delete<void>(`/themes/${enc(id)}`),
};

/**
 * Phase 39: Subsonic apps. App passwords and Subsonic API keys for apps that speak the OpenSubsonic API (/rest);
 * signed-in sessions only (refused to Sonara API keys and demo guests). A secret is in `create`'s answer only.
 */
export const subsonicApi = {
  mine: () => api.get<MeSubsonic>("/me/subsonic"),
  create: (body: { name: string; kind: SubsonicCredentialKind }) => api.post<SubsonicCredentialCreated>("/me/subsonic/credentials", body),
  /** Revokes a live credential; deletes one already revoked. */
  revoke: (id: string) => api.delete<void>(`/me/subsonic/credentials/${enc(id)}`),
  /** Everyone's (users.manage), newest first, revoked ones included. */
  everyone: (params: { userId?: string; limit?: number; cursor?: string | null } = {}) =>
    api.get<Paginated<SubsonicAdminCredential>>("/subsonic/credentials", { query: { user_id: params.userId, limit: params.limit, cursor: params.cursor } }),
  /** Revokes anyone's credential (users.manage); deletes one already revoked. */
  revokeAny: (id: string) => api.delete<void>(`/subsonic/credentials/${enc(id)}`),
};

/** Phase 25: themes and templates from the Sonara registry. */
export const registryApi = {
  catalog: () => api.get<RegistryCatalog>("/registry"),
  /** Phase 26: the release's parts, contrast and required modules, downloaded and checked (not installed). */
  previewTheme: (id: string, version?: string) => api.get<RegistryThemePreview>(`/registry/themes/${enc(id)}/preview`, { query: { version } }),
  installTheme: (id: string, body: { version?: string; with_requirements?: boolean } = {}) =>
    api.post<RegistryThemeInstall>(`/registry/themes/${enc(id)}/install`, body),
  template: (id: string, version?: string) => api.get<TemplateDetail>(`/registry/templates/${enc(id)}`, { query: { version } }),
  applyTemplate: (id: string, body: { version?: string; name?: string } = {}) => api.post<TemplateApplyResult>(`/registry/templates/${enc(id)}/apply`, body),
};
