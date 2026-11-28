"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useCallback, useRef } from "react";
import { toast } from "sonner";
import { workspaceApi } from "@/lib/api/endpoints";
import { errorMessage } from "@/lib/api/errors";
import type { LibraryFilter, LibrarySort, Workspace, WorkspaceLayout, WorkspacePanels } from "@/lib/api/types";
import { useAuth } from "@/lib/auth/auth-provider";
import { DEFAULT_LAYOUT, mergeLayout } from "./workspace";

export const WORKSPACE_KEY = ["workspace"] as const;
export const LIBRARY_KEY = ["me", "library"] as const;

type DeepPartial<T> = { [K in keyof T]?: T[K] extends object ? DeepPartial<T[K]> : T[K] };

export function useWorkspace() {
  const { user } = useAuth();
  return useQuery({ queryKey: WORKSPACE_KEY, queryFn: workspaceApi.workspace, enabled: Boolean(user), staleTime: 5 * 60_000 });
}

/** The live layout, changed optimistically and saved (debounced, deep-merged) on the server. */
export function useLayout() {
  const queryClient = useQueryClient();
  const workspace = useWorkspace();
  const pending = useRef<DeepPartial<WorkspaceLayout>>({});
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const layout = workspace.data?.layout ?? DEFAULT_LAYOUT;

  const flush = useCallback(async () => {
    const patch = pending.current;
    pending.current = {};
    try {
      await workspaceApi.patchLayout(patch);
    } catch (error) {
      toast.error(errorMessage(error, "Couldn’t save the layout."));
    } finally {
      void queryClient.invalidateQueries({ queryKey: WORKSPACE_KEY });
    }
  }, [queryClient]);

  const update = useCallback(
    (patch: DeepPartial<WorkspaceLayout>, { delay = 400 }: { delay?: number } = {}) => {
      queryClient.setQueryData<Workspace>(WORKSPACE_KEY, (w) => (w ? { ...w, layout: mergeLayout(w.layout, patch) } : w));
      const p = pending.current;
      pending.current = {
        ...p,
        ...patch,
        ...(p.left || patch.left ? { left: { ...p.left, ...patch.left } } : {}),
        ...(p.right || patch.right ? { right: { ...p.right, ...patch.right } } : {}),
      };
      if (timer.current) clearTimeout(timer.current);
      timer.current = setTimeout(() => void flush(), delay);
    },
    [queryClient, flush],
  );
  return { layout, update, workspace };
}

export function usePanels(): WorkspacePanels {
  return useWorkspace().data?.panels ?? {};
}

type PanelChange = { [P in keyof WorkspacePanels]-?: { panel: P; body: NonNullable<WorkspacePanels[P]> } }[keyof WorkspacePanels];

export function useSavePanel() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: ({ panel, body }: PanelChange) => workspaceApi.setPanel(panel, body as never),
    onMutate: ({ panel, body }: PanelChange) => {
      queryClient.setQueryData<Workspace>(WORKSPACE_KEY, (w) => (w ? { ...w, panels: { ...w.panels, [panel]: { ...((w.panels[panel] as object | undefined) ?? {}), ...(body as object) } } } : w));
    },
    onError: (error) => toast.error(errorMessage(error, "Couldn’t save that preference.")),
    onSettled: () => void queryClient.invalidateQueries({ queryKey: WORKSPACE_KEY }),
  });
}

export function useLibraryEntries(filter: LibraryFilter, sort: LibrarySort, q: string) {
  const { user } = useAuth();
  // Downloads are filtered on this device; the server returns what can be kept offline.
  return useQuery({
    queryKey: [...LIBRARY_KEY, filter, sort, q],
    queryFn: () => workspaceApi.library({ filter, sort, q: q || undefined }),
    enabled: Boolean(user),
    placeholderData: (prev) => prev,
  });
}
