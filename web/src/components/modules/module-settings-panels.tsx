"use client";

import { Puzzle } from "lucide-react";
import Link from "next/link";
import { PageIntro, SettingsSection } from "@/components/settings/settings-section";
import { Skeleton } from "@/components/ui/skeleton";
import { EmptyState } from "@/components/ui/states";
import { ModuleSource } from "./blocks";
import { ModuleSettingsForm } from "./module-page";
import { useModuleExtensions, useModuleItems } from "./use-extensions";

/**
 * Settings → Module settings: the settings panels of enabled modules (`frontend.settings_panels`). A panel with a
 * `source` shows the module's own blocks for you (its inputs and buttons run the module's actions with your user
 * id); a panel without one is the module's settings form, which only administrators see.
 */
export function ModuleSettingsPanelsPage() {
  const extensions = useModuleExtensions();
  const panels = useModuleItems("settings_panels");
  return (
    <div className="grid min-w-0 gap-6" data-testid="module-settings-page">
      <PageIntro title="Module settings" description="Settings that modules add. Each module keeps what you choose here itself, except the server-wide settings administrators see." />
      {extensions.isPending ? (
        <Skeleton className="h-40" />
      ) : panels.length === 0 ? (
        <EmptyState icon={Puzzle} title="No module settings" description="None of the enabled modules has settings for you." />
      ) : (
        panels.map(({ module, item }) => (
          <SettingsSection
            key={`${module.id}:${item.id}`}
            title={item.title}
            description={
              <>
                {item.description ? `${item.description} ` : ""}
                <span className="inline-flex items-center gap-1">
                  <Puzzle className="size-3.5" aria-hidden /> From {module.name}
                </span>
                {!item.source && (
                  <>
                    {" "}
                    · server-wide, for administrators ·{" "}
                    <Link href={`/settings/modules/${encodeURIComponent(module.id)}`} className="text-brand-text underline-offset-4 hover:underline">
                      Module page
                    </Link>
                  </>
                )}
              </>
            }
          >
            <div data-testid="module-settings-panel" data-panel={`${module.id}:${item.id}`}>
              {item.source ? <ModuleSource moduleId={module.id} moduleName={module.name} source={item.source} headingLevel={3} /> : <ModuleSettingsForm moduleId={module.id} />}
            </div>
          </SettingsSection>
        ))
      )}
    </div>
  );
}
