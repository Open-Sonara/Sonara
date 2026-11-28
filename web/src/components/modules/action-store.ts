"use client";

import { toast } from "sonner";
import { create } from "zustand";
import { modulesApi } from "@/lib/api/endpoints";
import { errorMessage, isApiError } from "@/lib/api/errors";
import type { ModuleTargetType, UiBlock } from "@/lib/api/types";

export interface ModuleActionRequest {
  moduleId: string;
  moduleName: string;
  action: string;
  title: string;
  confirm?: string | null;
  destructive?: boolean;
  target_type?: ModuleTargetType;
  target_ids?: string[];
  /** For import providers: the URL or text. */
  value?: string | null;
}

interface State {
  pending: ModuleActionRequest | null;
  running: boolean;
  result: { title: string; moduleId: string; moduleName: string; message: string; blocks: UiBlock[] } | null;
  close: () => void;
}

export const useModuleActionStore = create<State>()((set) => ({
  pending: null,
  running: false,
  result: null,
  close: () => set({ pending: null, result: null }),
}));

/** Runs a module action now; resolves to whether it worked. The message is a toast, blocks open a dialog. */
export async function runModuleAction(req: ModuleActionRequest): Promise<boolean> {
  useModuleActionStore.setState({ running: true });
  try {
    const result = await modulesApi.action(req.moduleId, req.action, { target_type: req.target_type, target_ids: req.target_ids, value: req.value ?? undefined });
    if (result.blocks.length > 0) useModuleActionStore.setState({ result: { title: req.title, moduleId: req.moduleId, moduleName: req.moduleName, message: result.message, blocks: result.blocks } });
    else toast.success(result.message || "Done.");
    return true;
  } catch (error) {
    toast.error(isApiError(error) && error.code === "module_unavailable" ? `${req.moduleName} is unavailable.` : errorMessage(error, `${req.title} didn’t work.`));
    return false;
  } finally {
    useModuleActionStore.setState({ running: false, pending: null });
  }
}

/** Asks first when the action says so (confirm text or destructive); otherwise runs it straight away. */
export function requestModuleAction(req: ModuleActionRequest): void {
  if (req.confirm || req.destructive) useModuleActionStore.setState({ pending: req });
  else void runModuleAction(req);
}
