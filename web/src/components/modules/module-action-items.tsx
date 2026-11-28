"use client";

import { Puzzle } from "lucide-react";
import type { MenuKit } from "@/components/library/menu-kit";
import type { ModuleTargetType } from "@/lib/api/types";
import { requestModuleAction } from "./action-store";
import { useModuleItems } from "./use-extensions";

/** Context actions modules add to track, album, artist and playlist menus. */
export function ModuleActionItems({ kit, targetType, ids, separator = true }: { kit: MenuKit; targetType: ModuleTargetType; ids: string[]; separator?: boolean }) {
  const actions = useModuleItems("context_actions").filter(({ item }) => item.targets.includes(targetType));
  if (actions.length === 0 || ids.length === 0) return null;
  return (
    <>
      {separator && <kit.Separator />}
      {actions.map(({ module, item }) => (
        <kit.Item
          key={`${module.id}:${item.id}`}
          variant={item.destructive ? "destructive" : "default"}
          onSelect={() =>
            requestModuleAction({ moduleId: module.id, moduleName: module.name, action: item.action, title: item.title, confirm: item.confirm, destructive: item.destructive, target_type: targetType, target_ids: ids })
          }
        >
          <Puzzle aria-hidden /> <span className="min-w-0 truncate">{item.title}</span>
        </kit.Item>
      ))}
    </>
  );
}
