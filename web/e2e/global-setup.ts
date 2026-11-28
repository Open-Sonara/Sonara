import { request, type FullConfig } from "@playwright/test";
import { ADMIN } from "./helpers";

/**
 * Every browser context that signs in registers itself as a Sonara Connect device. The returned teardown
 * removes the offline devices the run created, so the test account's device list stays as it was.
 */
interface WorkspaceSnapshot {
  layout: unknown;
  active_layout_id?: string | null;
  layouts: { id: string }[];
  panels: Record<string, unknown>;
}

async function workspaceSnapshot(baseURL: string | undefined): Promise<WorkspaceSnapshot | null> {
  if (!baseURL) return null;
  const api = await request.newContext({ baseURL });
  try {
    const login = await api.post("/api/v1/auth/login", { data: { username: ADMIN.username, password: ADMIN.password } });
    if (!login.ok()) return null;
    const response = await api.get("/api/v1/me/workspace");
    return response.ok() ? ((await response.json()) as WorkspaceSnapshot) : null;
  } catch {
    return null;
  } finally {
    await api.dispose();
  }
}

export default async function globalSetup(config: FullConfig) {
  const baseURL = config.projects[0]?.use.baseURL;
  const startedAt = Date.now() - 5_000;
  // Phase 17: layouts and panel preferences as they were, so the run leaves the workspace unchanged.
  const before = await workspaceSnapshot(baseURL);
  return async () => {
    if (!baseURL) return;
    const api = await request.newContext({ baseURL });
    try {
      const login = await api.post("/api/v1/auth/login", { data: { username: ADMIN.username, password: ADMIN.password } });
      if (!login.ok()) return;
      const { csrf_token: token } = (await login.json()) as { csrf_token: string };
      if (before) {
        const now = (await (await api.get("/api/v1/me/workspace")).json()) as WorkspaceSnapshot;
        for (const l of now.layouts) if (!before.layouts.some((b) => b.id === l.id)) await api.delete(`/api/v1/me/workspace/layouts/${l.id}`, { headers: { "X-CSRF-Token": token } });
        // The live layout is separate from saved layouts: put the saved one that was in use back, then the live layout itself.
        if (before.active_layout_id && now.active_layout_id !== before.active_layout_id && now.layouts.some((l) => l.id === before.active_layout_id)) {
          await api.post(`/api/v1/me/workspace/layouts/${before.active_layout_id}/activate`, { headers: { "X-CSRF-Token": token } });
        }
        await api.patch("/api/v1/me/workspace/layout", { data: before.layout, headers: { "X-CSRF-Token": token } });
        for (const [panel, value] of Object.entries(before.panels ?? {})) await api.put(`/api/v1/me/workspace/panels/${panel}`, { data: value, headers: { "X-CSRF-Token": token } });
      }
      // Closed browsers drop off within a moment; give the last ones a few seconds.
      for (let attempt = 0; attempt < 4; attempt++) {
        const response = await api.get("/api/v1/devices");
        if (!response.ok()) break;
        const { items } = (await response.json()) as { items: { id: string; created_at: string; online: boolean; client_name: string | null }[] };
        const created = items.filter((d) => d.client_name === "Sonara Web" && Date.parse(d.created_at) >= startedAt);
        for (const device of created.filter((d) => !d.online)) {
          await api.delete(`/api/v1/devices/${device.id}`, { headers: { "X-CSRF-Token": token } });
        }
        if (created.every((d) => !d.online)) break;
        await new Promise((resolve) => setTimeout(resolve, 2_000));
      }
      await api.post("/api/v1/auth/logout", { headers: { "X-CSRF-Token": token } });
    } finally {
      await api.dispose();
    }
  };
}
