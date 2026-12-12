/**
 * Sonara Vault (Phase 40), W2: one Vault job as the recovery pages follow it (`GET /vault/jobs/{id}`, `vault.use`:
 * one's own jobs; managers every job). The key sits under `vaultKeys.job(id)`, so `vault.job` events refresh it.
 * Not desktop-synced; no `next/*` imports.
 */
import { api } from "@/lib/api/client";
import type { UUID } from "@/lib/api/types";
import { vaultKeys } from "./realtime";

/** The fields of `VaultJobOut` the recovery pages show. */
export interface JobView {
  id: UUID;
  kind: string;
  status: string;
  step: string | null;
  waiting_for: string | null;
  progress: Record<string, unknown>;
  error: string | null;
  created_at: string;
  started_at: string | null;
  finished_at: string | null;
}

export const jobViewApi = {
  get: (id: UUID) => api.get<JobView>(`/vault/jobs/${encodeURIComponent(id)}`),
};

/** Under `vaultKeys.job(id)` (realtime refreshes it), with a suffix so another page's cache shape never mixes in. */
export const jobViewKey = (id: UUID) => [...vaultKeys.job(id), "view"] as const;

export const JOB_FINAL = new Set(["completed", "failed", "cancelled"]);

function num(value: unknown): number | null {
  return typeof value === "number" && Number.isFinite(value) ? value : null;
}

/** 0–100 from the job's `progress` (`done` of `total`), or null when it doesn't say. */
export function progressPercent(progress: Record<string, unknown> | null | undefined): number | null {
  if (!progress) return null;
  const done = num(progress.done);
  const total = num(progress.total);
  if (done === null || total === null || total <= 0) return null;
  return Math.max(0, Math.min(100, Math.round((done / total) * 100)));
}
