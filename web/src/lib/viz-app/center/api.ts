/**
 * Sonara Visualizer (Phase 44), U2: the calls of the center's pages (docs/API.md "Visualizer"), and their query keys under
 * the roots of `../keys.ts`, so live updates from other devices reach them.
 * Not desktop-synced; no `next/*` imports.
 */
import { api, API_BASE, apiRequest } from "@/lib/api/client";
import type { UUID } from "@/lib/api/types";
import { presetPath, VIZ_API, vizApi } from "../api";
import { vizKeys } from "../keys";
import type { PresetRef, VizPreset } from "../types";
import type {
  CollectionChanges,
  CollectionConfig,
  CollectionPage,
  CollectionSaved,
  GalleryPreset,
  InstalledPackage,
  PackageCheck,
  PackageInstalled,
  PickAnswer,
  PickMoment,
  PresetCheck,
  PresetDetail,
  PresetImport,
  PresetUpdate,
  RuleFields,
  RuleIn,
  RuleTestItem,
  VizCollection,
  VizCollectionDetail,
  VizImage,
  VizRule,
} from "./types";

const enc = encodeURIComponent;
const collectionPath = (id: UUID) => `${VIZ_API}/collections/${enc(id)}`;
const rulePath = (id: UUID) => `${VIZ_API}/rules/${enc(id)}`;

export const centerKeys = {
  /** Every preset this person can see, all pages at once (the gallery sorts and filters them itself). */
  allPresets: [...vizKeys.presets, "all"] as const,
  collections: [...vizKeys.collections, "list"] as const,
  collection: (id: UUID) => [...vizKeys.collections, "one", id] as const,
  rules: [...vizKeys.rules, "list"] as const,
  ruleFields: [...vizKeys.rules, "fields"] as const,
  ruleTest: (moment: unknown) => [...vizKeys.rules, "test", moment] as const,
  packages: [...vizKeys.presets, "packages"] as const,
  updateCheck: (ref: PresetRef) => [...vizKeys.presets, "update", ref] as const,
};

/** Where a preset's file is downloaded (a link, not built in the page). `original`: the other program's file. */
export function exportHref(ref: PresetRef, original = false): string {
  return `${API_BASE}${presetPath(ref)}/export${original ? "?format=original" : ""}`;
}

export function collectionExportHref(id: UUID): string {
  return `${API_BASE}${collectionPath(id)}/export`;
}

/** How many pages the gallery reads at most: 100 a page is far more than anyone keeps (500 of one's own). */
const MAX_PAGES = 30;

export const centerApi = {
  /** Every preset, page after page (built-in ones first in the catalog's order, then the changed last). */
  async allPresets(signal?: AbortSignal): Promise<{ items: GalleryPreset[] }> {
    const items: GalleryPreset[] = [];
    let cursor: string | undefined;
    for (let page = 0; page < MAX_PAGES; page++) {
      const answer = await vizApi.presets({ limit: 100, ...(cursor ? { cursor } : {}) }, signal);
      items.push(...(answer.items as GalleryPreset[]));
      if (!answer.next_cursor) break;
      cursor = answer.next_cursor;
    }
    return { items };
  },
  preset: (ref: PresetRef) => api.get<PresetDetail>(presetPath(ref)),
  check: (document: unknown) => api.post<PresetCheck>(`${VIZ_API}/presets/check`, { document }),
  importPreset: (body: PresetImport) => api.post<{ preset: PresetDetail; notes: PresetCheck["notes"] }>(`${VIZ_API}/presets/import`, body),
  copy: (ref: PresetRef, name?: string) => api.post<{ preset: PresetDetail; notes: PresetCheck["notes"] }>(`${presetPath(ref)}/copy`, name ? { name } : {}),
  share: (preset: Pick<VizPreset, "ref" | "version">, visibility: "private" | "server") => api.patch<{ preset: PresetDetail }>(presetPath(preset.ref), { version: preset.version, visibility }),
  rename: (preset: Pick<VizPreset, "ref" | "version">, name: string) => api.patch<{ preset: PresetDetail }>(presetPath(preset.ref), { version: preset.version, name }),
  setPreview: (preset: Pick<VizPreset, "ref" | "version">, imageId: UUID | null) => api.patch<{ preset: PresetDetail }>(presetPath(preset.ref), { version: preset.version, preview_image_id: imageId }),
  remove: (ref: PresetRef) => api.delete<void>(presetPath(ref)),
  update: (ref: PresetRef, body: { version?: string; dry_run?: boolean } = {}) => api.post<PresetUpdate>(`${presetPath(ref)}/update`, body),
  reset: (preset: Pick<VizPreset, "ref" | "version">, paths?: string[]) => api.post<{ preset: PresetDetail }>(`${presetPath(preset.ref)}/reset`, { version: preset.version, ...(paths ? { paths } : {}) }),
  uploadImage: (file: Blob, kind: "texture" | "preview", name = "picture.png") => {
    const form = new FormData();
    form.append("file", file, name);
    form.append("kind", kind);
    return apiRequest<VizImage>(`${VIZ_API}/images`, { method: "POST", formData: form });
  },

  collections: (query: { q?: string; origin?: "mine" | "shared"; cursor?: string } = {}) => api.get<CollectionPage>(`${VIZ_API}/collections`, { query: { ...query, limit: 100 } }),
  collection: (id: UUID) => api.get<VizCollectionDetail>(collectionPath(id)),
  createCollection: (body: { name: string; description?: string; config?: Partial<CollectionConfig> & { items: CollectionConfig["items"] } }) => api.post<VizCollectionDetail>(`${VIZ_API}/collections`, body),
  updateCollection: (id: UUID, changes: CollectionChanges) => api.patch<VizCollectionDetail>(collectionPath(id), changes),
  deleteCollection: (id: UUID) => api.delete<void>(collectionPath(id)),
  copyCollection: (id: UUID, name?: string) => api.post<VizCollectionDetail>(`${collectionPath(id)}/copy`, name ? { name } : {}),
  importCollection: (collection: unknown, name?: string) => api.post<CollectionSaved>(`${VIZ_API}/collections/import`, { collection, ...(name ? { name } : {}) }),
  updateInstalledCollection: (id: UUID, body: { version?: string; dry_run?: boolean } = {}) =>
    api.post<{ collection: VizCollectionDetail; previous_version: string | null; version: string; changes: PresetUpdate["changes"]; lost: PresetUpdate["lost"]; dry_run: boolean }>(`${collectionPath(id)}/update`, body),
  resetCollection: (collection: Pick<VizCollection, "id" | "version">) => api.post<VizCollectionDetail>(`${collectionPath(collection.id)}/reset`, { version: collection.version }),

  rules: () => api.get<{ items: VizRule[] }>(`${VIZ_API}/rules`),
  ruleFields: () => api.get<RuleFields>(`${VIZ_API}/rules/fields`),
  createRule: (body: RuleIn) => api.post<VizRule>(`${VIZ_API}/rules`, body),
  updateRule: (id: UUID, body: Partial<Omit<RuleIn, "first">>) => api.patch<VizRule>(rulePath(id), body),
  deleteRule: (id: UUID) => api.delete<void>(rulePath(id)),
  orderRules: (ids: UUID[]) => api.put<{ items: VizRule[] }>(`${VIZ_API}/rules/order`, { ids }),
  testRules: (moment: PickMoment & { rule?: Pick<RuleIn, "conditions"> & { action?: RuleIn["action"] } }) => api.post<{ items: RuleTestItem[] }>(`${VIZ_API}/rules/test`, moment),
  pick: (moment: PickMoment) => api.post<PickAnswer>(`${VIZ_API}/pick`, moment),

  packages: () => api.get<{ items: InstalledPackage[] }>(`${VIZ_API}/packages`),
  checkPackage: (template: unknown) => api.post<PackageCheck>(`${VIZ_API}/packages/check`, { template }),
  installPackage: (template: unknown, name?: string) => api.post<PackageInstalled>(`${VIZ_API}/packages/install`, { template, ...(name ? { name } : {}) }),
  uninstallPackage: (id: string) => api.delete<void>(`${VIZ_API}/packages/${enc(id)}`),
};
