"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useCallback, useState } from "react";
import { toast } from "sonner";
import { settingsApi } from "@/lib/api/endpoints";
import { errorMessage, isApiError } from "@/lib/api/errors";
import { queryKeys } from "@/lib/api/query-keys";
import type { AnySettingsGroup, SettingsGroups } from "@/lib/api/types";
import { hasErrors, type FieldErrors } from "@/lib/utils/validation";

export const SETTINGS_GROUP_LABELS: Record<AnySettingsGroup, string> = {
  audio: "Audio settings",
  library: "Library settings",
  background: "Background processing",
  accounts: "Account settings",
  acquisition: "Acquisition settings",
  matching: "Matching thresholds",
  integrations: "Integration settings",
  metadata: "Metadata precedence",
  analysis: "Analysis settings",
  lyrics: "Lyrics settings",
  recognition: "Recognition settings",
  duplicates: "Duplicate settings",
  inbox: "Inbox settings",
  videos: "Video settings",
  versions: "Version settings",
  compilations: "Compilation settings",
  discovery: "Discovery settings",
  subscriptions: "Subscription settings",
  notifications: "Notification settings",
  backups: "Backup settings",
  maintenance: "Maintenance settings",
  oidc: "Single sign-on settings",
  flow: "Flow settings",
  storage: "Storage settings",
  storage_cache: "Cache settings",
  storage_protection: "Usage protection settings",
  storage_background: "Background transfer settings",
  storage_streaming: "Streaming settings",
  subsonic: "Subsonic app settings",
  visualizer: "Visualizer settings",
};

/**
 * Loads one settings group, keeps an editable draft, validates client-side,
 * saves with PUT (full object) and maps `details.fields` onto the draft's
 * field keys.
 */
export function useSettingsGroup<G extends AnySettingsGroup>(
  group: G,
  validate: (value: SettingsGroups[G]) => FieldErrors = () => ({}),
) {
  const queryClient = useQueryClient();
  const query = useQuery({
    queryKey: queryKeys.settingsGroup(group),
    queryFn: () => settingsApi.get(group),
  });
  const [draft, setDraftState] = useState<SettingsGroups[G] | null>(null);
  const [errors, setErrors] = useState<FieldErrors>({});

  const value = draft ?? query.data ?? null;
  const dirty = draft !== null && JSON.stringify(draft) !== JSON.stringify(query.data);

  const setDraft = useCallback(
    (updater: (current: SettingsGroups[G]) => SettingsGroups[G]) => {
      setDraftState((current) => {
        const base = current ?? (queryClient.getQueryData(queryKeys.settingsGroup(group)) as SettingsGroups[G] | undefined);
        return base ? updater(base) : current;
      });
    },
    [group, queryClient],
  );

  const mutation = useMutation({
    mutationFn: (body: SettingsGroups[G]) => settingsApi.put(group, body),
    onSuccess: (saved) => {
      queryClient.setQueryData(queryKeys.settingsGroup(group), saved);
      void queryClient.invalidateQueries({ queryKey: queryKeys.settings, exact: true });
      void queryClient.invalidateQueries({ queryKey: queryKeys.setupSummary });
      setDraftState(null);
      setErrors({});
    },
  });

  /** Validates and saves. Resolves true on success; shows errors otherwise. */
  const save = useCallback(
    async ({ toastOnSuccess = true }: { toastOnSuccess?: boolean } = {}): Promise<boolean> => {
      if (!value) return false;
      const clientErrors = validate(value);
      setErrors(clientErrors);
      if (hasErrors(clientErrors)) {
        toast.error("Check the highlighted fields.");
        return false;
      }
      try {
        await mutation.mutateAsync(value);
        if (toastOnSuccess) toast.success(`${SETTINGS_GROUP_LABELS[group]} saved`);
        return true;
      } catch (error) {
        if (isApiError(error) && Object.keys(error.fields).length > 0) {
          setErrors(error.fieldErrors);
          toast.error(error.message || "Check the highlighted fields.");
        } else {
          toast.error(errorMessage(error, `Couldn’t save ${SETTINGS_GROUP_LABELS[group].toLowerCase()}.`));
        }
        return false;
      }
    },
    [group, mutation, validate, value],
  );

  const reset = useCallback(() => {
    setDraftState(null);
    setErrors({});
  }, []);

  return { query, value, setDraft, errors, setErrors, save, saving: mutation.isPending, dirty, reset };
}
