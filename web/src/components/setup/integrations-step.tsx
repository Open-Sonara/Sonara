"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Plug } from "lucide-react";
import { toast } from "sonner";
import { ListSkeleton, EmptyState, ErrorState } from "@/components/ui/states";
import { IntegrationList } from "@/components/settings/integration-list";
import { setupApi, systemApi } from "@/lib/api/endpoints";
import { errorMessage } from "@/lib/api/errors";
import { queryKeys } from "@/lib/api/query-keys";
import { StepFooter, StepHeader } from "./step-layout";

export function IntegrationsStep({ onNext, onBack }: { onNext: () => void; onBack: () => void }) {
  const queryClient = useQueryClient();
  const integrations = useQuery({ queryKey: queryKeys.integrations, queryFn: systemApi.integrations });
  const ack = useMutation({
    mutationFn: setupApi.acknowledgeIntegrations,
    onSuccess: async () => {
      await queryClient.invalidateQueries({ queryKey: queryKeys.setupStatus });
      onNext();
    },
    onError: (error) => toast.error(errorMessage(error, "Couldn’t save this step.")),
  });

  const items = integrations.data?.items ?? [];
  const noneAvailable = items.length > 0 && items.every((i) => i.status === "unavailable");

  return (
    <div className="grid gap-6">
      <StepHeader
        title="Integrations"
        description="Optional services Sonara can connect to. Sonara works fully without any of them: your local files are always the source of truth."
      />
      {integrations.isPending ? (
        <ListSkeleton rows={3} />
      ) : integrations.isError ? (
        <ErrorState error={integrations.error} title="Couldn’t load integrations" onRetry={() => void integrations.refetch()} />
      ) : items.length === 0 ? (
        <EmptyState icon={Plug} title="No integrations in this build" description="There is nothing to configure here yet." />
      ) : (
        <>
          <IntegrationList integrations={items} />
          {noneAvailable && (
            <p className="text-sm text-muted-foreground">
              None of these are part of this build yet, so there’s nothing to connect now. Each one becomes
              configurable in Settings when its phase ships.
            </p>
          )}
        </>
      )}
      <StepFooter
        onBack={onBack}
        primaryType="button"
        onPrimary={() => ack.mutate()}
        primaryLabel="Continue"
        busy={ack.isPending}
        primaryDisabled={integrations.isPending}
      />
    </div>
  );
}
