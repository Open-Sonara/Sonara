import { request, type FullConfig } from "@playwright/test";
import { ADMIN } from "./helpers";

/**
 * Every browser context that signs in registers itself as a Sonara Connect device. The returned teardown
 * removes the offline devices the run created, so the test account's device list stays as it was.
 */
export default async function globalSetup(config: FullConfig) {
  const baseURL = config.projects[0]?.use.baseURL;
  const startedAt = Date.now() - 5_000;
  return async () => {
    if (!baseURL) return;
    const api = await request.newContext({ baseURL });
    try {
      const login = await api.post("/api/v1/auth/login", { data: { username: ADMIN.username, password: ADMIN.password } });
      if (!login.ok()) return;
      const { csrf_token: token } = (await login.json()) as { csrf_token: string };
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
