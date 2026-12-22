"use client";

/**
 * Sonara Visualizer (Phase 44), U2: everything one can do with a preset, from its card's menu. Only what works for this
 * person and this preset is offered: the editor once it's built, sharing for one's own, an update when the registry has
 * one, deleting for one's own.
 */
import {
  Copy,
  Download,
  Eye,
  EyeOff,
  FileDown,
  Info,
  MoreHorizontal,
  Pencil,
  Pin,
  PinOff,
  Play,
  RefreshCw,
  Repeat,
  RotateCcw,
  Share2,
  SlidersHorizontal,
  Star,
  Trash2,
  Users,
} from "lucide-react";
import Link from "next/link";
import { type ReactNode } from "react";
import { DEMO_REASON } from "@/lib/auth/demo";
import { useDemoRestriction } from "@/lib/auth/use-demo";
import { Button } from "@/components/ui/button";
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuSeparator, DropdownMenuTrigger } from "@/components/ui/dropdown-menu";
import { exportHref } from "@/lib/viz-app/center/api";
import { useCopyPreset, useDeletePreset, usePinPreset, useSharePreset, useStartPreset } from "@/lib/viz-app/center/hooks";
import type { GalleryPreset } from "@/lib/viz-app/center/types";
import { vizBuilt } from "@/lib/viz-app/nav";
import { useMarkPreset } from "@/lib/viz-app/use-visualizer";
import type { VizPreset } from "@/lib/viz-app/types";
import { useGalleryContext } from "./gallery-context";

/** The editor's address (U3), only once it's built. */
export function editHref(ref: string): string | null {
  return vizBuilt("editor") ? `/visualizer/edit/${encodeURIComponent(ref)}` : null;
}

function Item({ icon, children, ...props }: { icon: ReactNode } & React.ComponentProps<typeof DropdownMenuItem>) {
  return (
    <DropdownMenuItem {...props}>
      {icon}
      {children}
    </DropdownMenuItem>
  );
}

export function PresetMenu({ preset, previewing, onPreview, className }: { preset: GalleryPreset; previewing: boolean; onPreview: (on: boolean) => void; className?: string }) {
  const gallery = useGalleryContext();
  const mark = useMarkPreset();
  const copy = useCopyPreset();
  const share = useSharePreset();
  const remove = useDeletePreset();
  const startWith = useStartPreset();
  const pin = usePinPreset();
  const shareDemo = useDemoRestriction("public_sharing");
  const canEdit = gallery.capabilities?.can_edit ?? false;
  const isDefault = gallery.settings?.start_preset === preset.ref;
  const pinned = gallery.pinned.has(preset.ref);
  const edit = preset.mine && canEdit ? editHref(preset.ref) : null;
  const update = preset.mine && preset.package?.update && !preset.package.part_of_collection ? preset.package.update : null;
  const adjusted = Object.keys(preset.marks.controls).length > 0;
  const { favorite, skip_rotation: skipped } = preset.marks;
  const asMarked = preset as unknown as VizPreset;
  return (
    <DropdownMenu modal={false}>
      <DropdownMenuTrigger asChild>
        <Button variant="ghost" size="icon-sm" className={className} aria-label={`More for ${preset.name}`} data-testid="viz-preset-menu">
          <MoreHorizontal aria-hidden />
        </Button>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="end" className="w-60">
        {gallery.canStart && (
          <Item icon={<Play aria-hidden />} onSelect={() => gallery.start(preset)}>
            Start
          </Item>
        )}
        <Item icon={previewing ? <EyeOff aria-hidden /> : <Eye aria-hidden />} onSelect={() => onPreview(!previewing)} data-testid="viz-menu-preview">
          {previewing ? "Stop the preview" : "Preview"}
        </Item>
        <Item icon={<Star aria-hidden />} onSelect={() => mark.mutate({ preset: asMarked, changes: { favorite: !favorite } })}>
          {favorite ? "Remove from favorites" : "Add to favorites"}
        </Item>
        <Item icon={<SlidersHorizontal aria-hidden />} onSelect={() => gallery.open(preset, "adjust")} data-testid="viz-menu-adjust">
          Adjust…
        </Item>
        <Item icon={<Info aria-hidden />} onSelect={() => gallery.open(preset, "details")} data-testid="viz-menu-details">
          Details…
        </Item>
        <DropdownMenuSeparator />
        <Item icon={<Play aria-hidden />} onSelect={() => startWith.mutate(isDefault ? null : preset.ref)} data-testid="viz-menu-default">
          {isDefault ? "Stop using as default" : "Use as default"}
        </Item>
        <Item icon={<Repeat aria-hidden />} onSelect={() => mark.mutate({ preset: asMarked, changes: { skip_rotation: !skipped } })} data-testid="viz-menu-rotation">
          {skipped ? "Use it in rotations again" : "Leave it out of rotations"}
        </Item>
        <Item icon={pinned ? <PinOff aria-hidden /> : <Pin aria-hidden />} onSelect={() => pin.mutate({ preset, pin: !pinned })}>
          {pinned ? "Unpin from the sidebar" : "Pin to the sidebar"}
        </Item>
        {adjusted && (
          <Item icon={<RotateCcw aria-hidden />} onSelect={() => mark.mutate({ preset: asMarked, changes: { controls: null } })}>
            Restore its settings
          </Item>
        )}
        {(edit || canEdit) && <DropdownMenuSeparator />}
        {edit && (
          <DropdownMenuItem asChild>
            <Link href={edit}>
              <Pencil aria-hidden />
              Edit
            </Link>
          </DropdownMenuItem>
        )}
        {canEdit && (
          <Item icon={<Copy aria-hidden />} onSelect={() => copy.mutate({ preset })} data-testid="viz-menu-copy">
            Duplicate
          </Item>
        )}
        {preset.mine && canEdit && preset.origin !== "module" && (
          <Item
            icon={preset.visibility === "server" ? <Users aria-hidden /> : <Share2 aria-hidden />}
            disabled={preset.visibility === "private" && Boolean(shareDemo)}
            title={preset.visibility === "private" && shareDemo ? DEMO_REASON : undefined}
            onSelect={() => share.mutate({ preset, share: preset.visibility !== "server" })}
            data-testid="viz-menu-share"
          >
            {preset.visibility === "server" ? "Stop sharing" : "Share on this server"}
          </Item>
        )}
        <DropdownMenuItem asChild>
          <a href={exportHref(preset.ref)} download data-testid="viz-menu-export">
            <Download aria-hidden />
            Export as a file
          </a>
        </DropdownMenuItem>
        {preset.source_format && (
          <DropdownMenuItem asChild>
            <a href={exportHref(preset.ref, true)} download>
              <FileDown aria-hidden />
              Export the original file
            </a>
          </DropdownMenuItem>
        )}
        {update && (
          <Item icon={<RefreshCw aria-hidden />} onSelect={() => gallery.open(preset, "details")}>
            Update to {update}…
          </Item>
        )}
        {preset.mine && canEdit && preset.origin !== "module" && (
          <>
            <DropdownMenuSeparator />
            <Item icon={<Trash2 aria-hidden />} variant="destructive" onSelect={() => remove.mutate(preset)} data-testid="viz-menu-delete">
              Delete
            </Item>
          </>
        )}
      </DropdownMenuContent>
    </DropdownMenu>
  );
}
