"use client";

import { useMutation } from "@tanstack/react-query";
import { toast } from "sonner";
import { meApi } from "@/lib/api/endpoints";
import { errorMessage } from "@/lib/api/errors";
import type { Preferences } from "@/lib/api/types";
import { useAuth } from "@/lib/auth/auth-provider";

/** Saves a patch of the user's preferences with PUT (full object) and updates the cache. */
export function useSavePreferences() {
  const { preferences, applyPreferences } = useAuth();
  const mutation = useMutation({
    mutationFn: (patch: Partial<Preferences>) => {
      if (!preferences) throw new Error("Preferences are not loaded yet.");
      // The server keeps theme_id when it isn't sent. Sending it only when it changes means a theme an administrator
      // switched off since doesn't make every other preference refuse to save.
      const body: Preferences = { ...preferences, ...patch };
      if (!("theme_id" in patch)) delete body.theme_id;
      return meApi.updatePreferences(body);
    },
    onSuccess: (saved) => applyPreferences(saved),
  });
  return {
    preferences,
    save: async (patch: Partial<Preferences>, { successMessage }: { successMessage?: string } = {}) => {
      try {
        await mutation.mutateAsync(patch);
        if (successMessage) toast.success(successMessage);
        return true;
      } catch (error) {
        toast.error(errorMessage(error, "Couldn’t save your preferences."));
        return false;
      }
    },
    mutation,
  };
}
