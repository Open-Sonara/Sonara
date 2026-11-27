import { Badge } from "@/components/ui/badge";
import type { Integration } from "@/lib/api/types";
import { cn } from "@/lib/utils";

const STATUS_TEXT: Record<Integration["status"], string> = {
  unavailable: "Not in this build",
  not_configured: "Not configured",
  configured: "Configured",
  error: "Error",
};

/** Read-only list of integrations and their status; no connect actions until they exist. */
export function IntegrationList({ integrations, compact = false }: { integrations: Integration[]; compact?: boolean }) {
  return (
    <ul className="grid gap-2">
      {integrations.map((integration) => {
        const unavailable = integration.status === "unavailable";
        return (
          <li
            key={integration.id}
            className={cn("flex flex-wrap items-start justify-between gap-x-4 gap-y-2 rounded-xl border bg-card", compact ? "px-3 py-2.5" : "p-4")}
          >
            <div className={cn("grid min-w-0 flex-1 gap-0.5", unavailable && "opacity-80")}>
              <span className="text-sm font-medium">{integration.name}</span>
              {!compact && <span className="text-sm text-muted-foreground">{integration.description}</span>}
            </div>
            <div className="flex flex-col items-end gap-1">
              {unavailable ? (
                <Badge variant="outline">{integration.available_in ? `Arrives in ${integration.available_in}` : "Not available yet"}</Badge>
              ) : (
                <Badge variant={integration.status === "error" ? "destructive" : integration.status === "configured" ? "default" : "secondary"}>
                  {STATUS_TEXT[integration.status]}
                </Badge>
              )}
            </div>
          </li>
        );
      })}
    </ul>
  );
}
