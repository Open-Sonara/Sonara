import { api } from "./client";
import { clearCsrfToken } from "./csrf";
import type {
  AllSettings,
  AuditLogEntry,
  BrowseResponse,
  ChangePasswordRequest,
  CreateInviteRequest,
  CreateInviteResponse,
  CreateLibraryRootRequest,
  CreateUserRequest,
  Integration,
  Invite,
  InviteCheck,
  ItemList,
  LibraryRoot,
  LoginRequest,
  MeResponse,
  Paginated,
  Preferences,
  RegisterRequest,
  Role,
  SessionResponse,
  SettingsGroup,
  SetupAdminRequest,
  SetupStatus,
  SetupSummary,
  SystemInfo,
  SystemStatus,
  UpdateLibraryRootRequest,
  UpdateMeRequest,
  UpdateUserRequest,
  User,
  UserSession,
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
};

export const meApi = {
  update: (body: UpdateMeRequest) => api.patch<User>("/me", body),
  preferences: () => api.get<Preferences>("/me/preferences"),
  updatePreferences: (body: Preferences) => api.put<Preferences>("/me/preferences", body),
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
  get: <G extends SettingsGroup>(group: G) => api.get<AllSettings[G]>(`/settings/${group}`),
  put: <G extends SettingsGroup>(group: G, body: AllSettings[G]) =>
    api.put<AllSettings[G]>(`/settings/${group}`, body),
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
