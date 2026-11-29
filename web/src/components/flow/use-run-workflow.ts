"use client";

import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useRouter } from "next/navigation";
import { toast } from "sonner";
import { errorMessage } from "@/lib/api/errors";
import type { UUID } from "@/lib/api/types";
import { flowApi, flowKeys, type FlowRunRequest } from "@/lib/flow/api";
import { executionStateLabel, reasonLabel } from "@/lib/flow/run-states";
import { noteFlowError, noteFlowWorking } from "./flow-status";

/** Starts a workflow by hand and says so with a link to the execution. */
export function useRunWorkflow() {
  const router = useRouter();
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: ({ id, body }: { id: UUID; name: string; body?: FlowRunRequest }) => flowApi.run(id, body),
    onSuccess: (execution, { name }) => {
      void queryClient.invalidateQueries({ queryKey: ["flow", "executions"] });
      void queryClient.invalidateQueries({ queryKey: flowKeys.lists });
      const skipped = execution.state === "skipped";
      if (!skipped) noteFlowWorking();
      const message = skipped ? `“${name}” didn’t start` : `“${name}” started`;
      const open = { label: "Open", onClick: () => router.push(`/flow/runs/${execution.id}`) };
      if (skipped) toast.warning(message, { description: reasonLabel(execution.reason) ?? executionStateLabel(execution.state), action: open });
      else toast.success(message, { action: open });
    },
    onError: (error, { name }) => {
      noteFlowError(error);
      toast.error(errorMessage(error, `Couldn’t run “${name}”.`));
    },
  });
}
